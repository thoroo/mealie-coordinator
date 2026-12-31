"""Interactive chat commands shared by the terminal views."""
import argparse
import io
import json
import os
import shlex
import sys
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import client, pasted_recipe, recipes
from .assistant import Library, PAGE_SIZE, SEARCH_PROPERTIES, printable
from .config import default_translation_language
from .storage import read

SEARCH_USAGE = "/search [QUERY] [--tag TAG] [--category CATEGORY] [--max-cook-time MINUTES]"
COMMANDS = {
    "/help": "List commands and shortcuts",
    "/status": "Show session settings",
    "/search": f"Find recipes with {SEARCH_USAGE}",
    "/more": "Show the next page of the latest search",
    "/open": "Open a search result with /open NUMBER",
    **pasted_recipe.COMMANDS,
    "/review": "Preview a saved plan with /review PATH",
    "/clear": "Clear the conversation",
    "/quit": "Exit Mealie Coordinator",
}
CHAT_ERRORS = (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError)
CHAT_COLORS = {
    "user-input": "#a7ceff",
    "reply": "#69d8c0 bold",
    "section": "#79dcc7 bold",
    "instruction": "#e9c981",
    "warning": "#ffcf7e bold",
    "error": "#ff9b9b",
    "recipe-link": "#55c8b7 underline",
}


def line_style(line):
    if line in {"Ingredients", "Steps"} or line.startswith(("Title:", "Servings or yield:")):
        return "class:section"
    if line.startswith(("Review notes", "  - ")):
        return "class:warning"
    if line.startswith(("Use /", "Enter /", "Paste the ", "Continue pasting.", "Reading pasted recipe", "Usage:")):
        return "class:instruction"
    if line.startswith("Error:"):
        return "class:error"
    return ""


@dataclass(frozen=True)
class RecipeLink:
    row: int
    title_start: int
    url: str


@dataclass(frozen=True)
class CommandResult:
    text: str = ""
    clear: bool = False
    exit: bool = False
    links: tuple[RecipeLink, ...] = ()

    def plain_text(self, *, hyperlinks):
        lines = printable(self.text).split("\n")
        for link in self.links:
            line = lines[link.row]
            prefix, title = line[:link.title_start], line[link.title_start:]
            if hyperlinks and link.url.isprintable():
                lines[link.row] = f"{prefix}\x1b]8;;{link.url}\x1b\\{title}\x1b]8;;\x1b\\"
            elif title != link.url:
                label = title.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
                lines[link.row] = f"{prefix}[{label}]({printable(link.url)})"
        return "\n".join(lines)


def library_host(session):
    return urlsplit(session.api.base).hostname or "Mealie"


def search_recipes(session, argument):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    parser.add_argument("--tag")
    parser.add_argument("--category")
    parser.add_argument("--max-cook-time", type=int)
    parser.add_argument("query", nargs="*")
    tokens = shlex.shlex(argument, posix=True)
    tokens.whitespace_split = True
    tokens.commenters = ""
    tokens.quotes = '"'
    tokens.escape = ""
    try:
        options, unknown = parser.parse_known_intermixed_args(list(tokens))
    except (ValueError, argparse.ArgumentError) as exc:
        return CommandResult(f"Error: {exc}\nUsage: {SEARCH_USAGE}")
    query = " ".join(options.query).strip()
    tag = options.tag.strip() if options.tag is not None else None
    category = options.category.strip() if options.category is not None else None
    limit = options.max_cook_time
    if (unknown or tag == "" or category == "" or (limit is not None and limit < 0)
            or not (query or tag or category or limit is not None)):
        return CommandResult(f"Usage: {SEARCH_USAGE}")
    return start_search(session, Library(session.api), query, tag=tag, category=category, max_cook_time=limit)


def start_search(session, library, query, **filters):
    session.search_matches = library.matches(query, **filters)
    session.search_results.clear()
    if not session.search_matches:
        return CommandResult("No matching recipes.")
    return more_recipes(session)


def more_recipes(session):
    matches = session.search_matches
    if matches is None:
        return CommandResult("Use /search QUERY to find recipes first.")
    start = len(session.search_results)
    page = matches[start:start + PAGE_SIZE]
    if not page:
        return CommandResult("No more matching recipes.")
    try:
        group = client.recipe_group_slug(session.api)
    except (OSError, RuntimeError):
        group = None
    results = [
        {**item, "url": client.recipe_url(session.api.base, group, item["slug"])}
        for item in page
    ]
    lines = []
    links = []
    for number, item in enumerate(results, start + 1):
        name = " ".join(item["name"].splitlines())
        prefix = f"{number}. "
        if item["url"]:
            links.append(RecipeLink(len(lines), len(prefix), item["url"]))
            lines.append(prefix + name)
        else:
            lines.append(f"{prefix}{name} ({item['slug']})")
    session.search_results.extend(results)
    stop = len(session.search_results)
    if stop < len(matches):
        lines.append(f"Showing {start + 1}–{stop} of {len(matches)} matches. Use /more for the next page.")
    elif start:
        lines.append(f"Showing {start + 1}–{stop} of {len(matches)} matches. No more matching recipes.")
    lines.append("Use /open NUMBER to open a recipe.")
    return CommandResult("\n".join(lines), links=tuple(links))


def open_recipe(session, argument):
    if not argument.isascii() or not argument.isdecimal():
        return CommandResult("Usage: /open NUMBER")
    if not session.search_results:
        return CommandResult("Use /search QUERY to find recipes first.")
    number = int(argument)
    if not 1 <= number <= len(session.search_results):
        return CommandResult(f"Choose a result from 1 to {len(session.search_results)}.")
    item = session.search_results[number - 1]
    url = item["url"]
    if not url:
        group = client.recipe_group_slug(session.api)
        url = client.recipe_url(session.api.base, group, item["slug"])
    if not url:
        return CommandResult("Could not build the Mealie recipe link.")
    return CommandResult(open_recipe_link(url, item["name"]))


def open_recipe_link(url, title=None):
    try:
        if webbrowser.open(url):
            return f"Opened {title} in your browser." if title else ""
    except (OSError, webbrowser.Error):
        pass
    return f"Could not open your browser. Open this URL: {url}"


def chat_reply(session, question, *, progress=None):
    result = None

    def run_action(name, arguments, library):
        nonlocal result
        values = json.loads(arguments)
        if not isinstance(values, dict):
            raise ValueError("Expected a JSON object for the chat action.")
        if name == "browse_recipes" and "query" in values and values.keys() <= SEARCH_PROPERTIES.keys():
            page = start_search(session, library, **values)
            if not session.search_matches:
                return None
            result = page
        elif name == "browse_more" and not values:
            result = more_recipes(session)
        elif name == "open_result" and values.keys() == {"number"}:
            number = values["number"]
            if type(number) is not int or number < 1:
                raise ValueError("Use a positive whole result number.")
            result = open_recipe(session, str(number))
        else:
            raise ValueError(f"Invalid arguments for {name}.")
        return result.text

    answer = session.ask(question, progress=progress, run_action=run_action)
    return result if result is not None else CommandResult(answer)


def command(session, line):
    try:
        if session.paste.capture:
            return CommandResult(session.paste.collect(line))
        name, *args = line.split(maxsplit=1)
        argument = args[0].rstrip() if args else ""
        if name in pasted_recipe.COMMANDS:
            result = session.paste.command(session.api, name, line if name == "/add" else argument, debug=session.debug)
            if isinstance(result, pasted_recipe.SavedRecipe):
                links = (RecipeLink(0, 0, result.url),) if result.url else ()
                return CommandResult(result.text, links=links)
            return CommandResult(result)
        if name in ("/quit", "/exit") and not argument:
            return CommandResult(exit=True)
        if name == "/help" and not argument:
            listing = "\n".join(f"{key:8}  {value}" for key, value in COMMANDS.items())
            return CommandResult(listing)
        if name == "/clear" and not argument:
            session.history.clear()
            session.search_results.clear()
            session.search_matches = None
            return CommandResult("Conversation cleared.", clear=True)
        if name == "/status" and not argument:
            return CommandResult(
                f"Library  {library_host(session)}\n"
                f"Access   Recipe imports require /save\n"
                f"Default translation  {default_translation_language() or 'Unset'}\n"
                f"OpenAI key  {'Configured' if os.getenv('OPENAI_API_KEY') else 'Missing'}"
            )
        if name == "/search":
            return search_recipes(session, argument)
        if name == "/more" and not argument:
            return more_recipes(session)
        if name == "/open":
            return open_recipe(session, argument)
        if name == "/review":
            if len(argument) >= 2 and argument[0] in ("'", '"') and argument[0] == argument[-1]:
                argument = argument[1:-1]
            if not argument:
                return CommandResult("Usage: /review PATH")
            output = io.StringIO()
            recipes.show(read(Path(argument).expanduser()), stream=output)
            return CommandResult(output.getvalue().rstrip() or "This plan has no changes to show.")
        return CommandResult("Unknown command or arguments. Use /help to see commands.")
    except CHAT_ERRORS as exc:
        return CommandResult(f"Error: {exc}")


def plain_chat(session):
    # Enable line editing and history on supported terminals.
    try:
        import readline  # noqa: F401
    except ImportError:
        pass
    print("Mealie Coordinator · Ask about your recipes. /help for commands.")
    while True:
        try:
            line = input("Paste > " if session.paste.capture else "Mealie > ")
        except (EOFError, KeyboardInterrupt):
            print()
            return
        question = line.strip()
        if not question and not session.paste.capture:
            continue
        try:
            if session.paste.capture or question.startswith("/"):
                if session.paste.starts_parse(line):
                    print("Reading pasted recipe with OpenAI…", flush=True)
                result = command(session, line if session.paste.capture else question)
                if result.exit:
                    return
                if result.text:
                    print(result.plain_text(hyperlinks=sys.stdout.isatty()))
            else:
                result = chat_reply(session, question)
                print(result.plain_text(hyperlinks=sys.stdout.isatty()))
        except CHAT_ERRORS as exc:
            print(f"Error: {printable(str(exc))}")
        except KeyboardInterrupt:
            print("\nRequest cancelled.")


def interactive(session, *, plain=False):
    if plain or not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv("TERM") == "dumb":
        return plain_chat(session)

    try:
        from .screen import run_screen
    except ModuleNotFoundError as exc:
        if exc.name != "prompt_toolkit":
            raise
        print(
            "Full-screen mode needs prompt-toolkit. Activate the project's virtual environment "
            "or install the project with this Python interpreter. Starting plain chat.",
            file=sys.stderr,
        )
        return plain_chat(session)
    return run_screen(session)
