"""Interactive chat commands shared by the terminal views."""
import io
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import recipes
from .assistant import printable
from .config import default_translation_language
from .storage import read

COMMANDS = {
    "/help": "List commands and shortcuts",
    "/status": "Show session settings",
    "/review": "Preview a saved plan with /review PATH",
    "/clear": "Clear the conversation",
    "/quit": "Exit Mealie Coordinator",
}
CHAT_ERRORS = (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError)


@dataclass(frozen=True)
class CommandResult:
    text: str = ""
    clear: bool = False
    exit: bool = False


def library_host(session):
    return urlsplit(session.api.base).hostname or "Mealie"


def command(session, line):
    try:
        name, *args = line.split(maxsplit=1)
        argument = args[0].rstrip() if args else ""
        if name in ("/quit", "/exit") and not argument:
            return CommandResult(exit=True)
        if name == "/help" and not argument:
            listing = "\n".join(f"{key:8}  {value}" for key, value in COMMANDS.items())
            return CommandResult(listing)
        if name == "/clear" and not argument:
            session.history.clear()
            return CommandResult("Conversation cleared.", clear=True)
        if name == "/status" and not argument:
            return CommandResult(
                f"Library  {library_host(session)}\n"
                f"Access   Read-only chat\n"
                f"Default translation  {default_translation_language() or 'Unset'}\n"
                f"OpenAI key  {'Configured' if os.getenv('OPENAI_API_KEY') else 'Missing'}"
            )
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
            question = input("Mealie > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not question:
            continue
        if question.startswith("/"):
            result = command(session, question)
            if result.exit:
                return
            print(printable(result.text))
            continue
        try:
            print(printable(session.ask(question)))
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
