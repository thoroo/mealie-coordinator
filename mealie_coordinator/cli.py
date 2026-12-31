"""Command-line entry point for Mealie Coordinator."""
import argparse
import os
import sys
from pathlib import Path

from . import assistant, recipe_ai, recipes, terminal
from .client import Mealie
from .config import load_env
from .storage import PlanDirectoryBusy, lock_applies, read

def nonempty_argument(text):
    if not text.strip():
        raise argparse.ArgumentTypeError("must contain text")
    return text.strip()


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="mealie-coordinator", description="Ask about your Mealie library or plan recipe changes.")
    parser.add_argument("--env-file", type=Path, help="Load settings from this file instead of .env")
    parser.add_argument("--debug", action="store_true", help="Show recipe save diagnostics during chat")
    commands = parser.add_subparsers(dest="command")
    chat = commands.add_parser("chat", help="Start a conversation about the connected recipe library")
    chat.add_argument("--plain", action="store_true", help="Use a line-by-line prompt")
    ask = commands.add_parser("ask", help="Ask one question about your recipe library")
    ask.add_argument("question", nargs="+", help="Question to answer using Mealie")

    def plan_command(name, help_text):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--workdir", type=Path, default=recipes.PLAN_DIR, help="Directory for plan files")
        return command

    listing = commands.add_parser("list", help="List recipe slugs, names, and IDs")
    listing.add_argument("--search", default="", help="Find a name, slug, or ID containing this text")

    translate = plan_command("translate", "Plan translation for one or more recipes")
    translate.add_argument("recipes", nargs="*", metavar="RECIPE", help="Recipe slugs or UUIDs")
    translate.add_argument("--all", action="store_true", help="Select every visible recipe")
    translate.add_argument("--search", type=nonempty_argument, help="Filter by recipe search text")
    translate.add_argument("--tag", type=nonempty_argument, help="Filter by exact tag name or slug")
    translate.add_argument("--category", type=nonempty_argument, help="Filter by exact category name or slug")
    translate.add_argument("--target-language", "--language", type=nonempty_argument,
                           help="Output language (falls back to the prompt or configuration)")
    translate.add_argument("--source-language", type=nonempty_argument,
                           help="Input language, or 'auto' to detect it")
    translate.add_argument("--prompt", type=nonempty_argument,
                           help="Optional language request, such as 'Translate from English into French'")

    description = plan_command("description", "Plan a description update")
    description.add_argument("recipes", nargs="+", metavar="RECIPE", help="Recipe slugs or UUIDs")
    mode = description.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text", help="Set the description directly")
    mode.add_argument("--rewrite", action="store_true", help="Draft a Swedish description with OpenAI")

    ingredients = plan_command("ingredients", "List ingredient rows or plan ingredient edits")
    ingredients.add_argument("recipe", help="Recipe slug or UUID")
    ingredients.add_argument("--set", dest="set_text", action="append", type=recipes.row_value,
                             default=[], metavar="ROW=TEXT", help="Replace a free-text row")
    ingredients.add_argument("--note", action="append", type=recipes.row_value, default=[],
                             metavar="ROW=TEXT", help="Set a row's note")
    ingredients.add_argument("--quantity", action="append", type=recipes.row_value, default=[],
                             metavar="ROW=NUMBER", help="Set a structured row's quantity")
    ingredients.add_argument("--append", action="append", default=[], metavar="TEXT",
                             help="Append a free-text ingredient")

    add = plan_command("add", "Plan a new recipe from a URL or text brief")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="Import a recipe webpage through Mealie")
    source.add_argument("--prompt", help="Draft a recipe with OpenAI")
    add.add_argument("--language", help="Language for a recipe drafted from a prompt")

    review = commands.add_parser("show", help="Show a saved plan without connecting to Mealie")
    review.add_argument("plan", type=Path)
    write = commands.add_parser("apply", help="Check a plan against Mealie")
    write.add_argument("plan", type=Path)
    write.add_argument("--execute", action="store_true", help="Write the reviewed plan to Mealie")

    args = parser.parse_args(argv)
    if args.command == "translate":
        filtered = any((args.search, args.tag, args.category))
        if sum((bool(args.recipes), args.all, filtered)) != 1:
            translate.error("provide recipe slugs or UUIDs, --all, or filters (--search, --tag, --category)")
    if args.command == "add" and args.language is not None and args.prompt is None:
        add.error("--language is for --prompt")
    return args


def main(argv=None):
    args = parse_args(argv)
    if os.name == "posix":
        os.umask(0o077)
    try:
        load_env(args.env_file)
        if args.command == "show":
            recipes.show(read(args.plan))
            return 0
        languages = None
        if args.command == "translate":
            languages = recipe_ai.translation_languages(args.source_language, args.target_language, args.prompt)
        api = Mealie()
        if args.command in (None, "chat"):
            terminal.interactive(assistant.Session(api, debug=args.debug), plain=getattr(args, "plain", False))
        elif args.command == "ask":
            answer = assistant.Session(api).ask(" ".join(args.question))
            print(assistant.printable(answer))
        elif args.command == "list":
            for item in api.items("recipes"):
                columns = [item["slug"], item["name"], item["id"]]
                if any(args.search.casefold() in column.casefold() for column in columns):
                    print("\t".join(columns))
        elif args.command == "apply":
            path = args.plan.resolve()
            with lock_applies(path.parent):
                recipes.apply(api, path, read(path), args.execute)
        else:
            if args.command == "ingredients":
                args.recipes = [args.recipe]
                if not (args.set_text or args.note or args.quantity or args.append):
                    recipe = recipes.get_recipe(api, recipes.select_recipes(api, args.recipes)[0])
                    for index, row in enumerate(recipe.get("recipeIngredient") or [], 1):
                        label = row.get("display") or row.get("originalText") or row.get("note")
                        print(f"{index}\t{label or row.get('title') or '(blank)'}")
                    return 0
            path, plan = recipes.make_plan(api, args, languages)
            recipes.show(plan)
            print(f"Plan saved to {path}")
        return 0
    except recipe_ai.MissingTargetLanguage as exc:
        print(f"WARNING: {exc}", file=sys.stderr)
        return 1
    except PlanDirectoryBusy:
        print("ERROR: Another process is applying a plan in this directory", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
