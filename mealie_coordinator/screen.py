"""Full-screen terminal interface for the recipe library."""
import asyncio
from threading import Thread

from prompt_toolkit.application import Application
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.layout import Dimension, Float, FloatContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from .assistant import printable
from .terminal import CHAT_ERRORS, COMMANDS, command, library_host

WELCOME = """Ask about recipes in your Mealie library.

Try asking  “What soups are in my collection?”

/status          Show the library and session settings
/review PATH     Preview a saved recipe plan
/help            See all commands"""


def bar(text, style):
    return Window(FormattedTextControl(text), height=1, style=f"class:{style}")


def build_screen(session, *, input=None, output=None):
    """Build the application without taking over the terminal yet."""
    transcript = TextArea(text=WELCOME, read_only=True, scrollbar=True, focus_on_click=True)
    composer = TextArea(
        prompt=[("class:accent", "  You › ")],
        height=Dimension(min=1, preferred=3, max=6),
        style="class:composer",
        history=InMemoryHistory(),
        completer=WordCompleter(list(COMMANDS), sentence=True),
        complete_while_typing=False,
    )
    keys = KeyBindings()
    activity = None

    def append(label, text):
        current = transcript.text
        updated = f"{current}\n\n{printable(label)}\n{printable(text)}"
        transcript.buffer.set_document(Document(updated, len(updated)), bypass_readonly=True)

    def footer():
        if activity:
            return f"  {activity}"
        return "  Enter send  ·  Alt+Enter newline  ·  Tab commands  ·  PgUp/PgDn scroll  ·  Ctrl+D exit"

    def header():
        return [
            ("class:title", "  Mealie Coordinator  "),
            ("class:header", f"  {printable(library_host(session))}  ·  Read-only"),
        ]

    def finish(label, text):
        append(label, text)
        set_activity(None)

    def set_activity(message):
        nonlocal activity
        activity = message
        app.invalidate()

    def ask(question, loop):
        def post(callback, *args):
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                # The terminal may have closed while the read was in flight.
                pass

        try:
            answer = session.ask(question, progress=lambda message: post(set_activity, message))
            post(finish, "Mealie", answer)
        except CHAT_ERRORS as exc:
            post(finish, "Error", str(exc))

    @keys.add("enter")
    def submit(event):
        if event.app.layout.has_focus(transcript):
            event.app.layout.focus(composer)
            return
        question = composer.text.strip()
        if question in {"/quit", "/exit"}:
            event.app.exit()
            return
        if not question or activity:
            return
        composer.buffer.append_to_history()
        composer.buffer.reset()
        if question.startswith("/"):
            result = command(session, question)
            if result.exit:
                event.app.exit()
            elif result.clear:
                transcript.buffer.set_document(Document(result.text), bypass_readonly=True)
            else:
                append(question, result.text)
            return
        start_question(question)

    def start_question(question):
        set_activity("Waiting for OpenAI…")
        append("You", question)
        Thread(target=ask, args=(question, asyncio.get_running_loop()), daemon=True).start()

    @keys.add("tab")
    def complete_command(event):
        if not event.app.layout.has_focus(composer):
            return
        buffer = composer.buffer
        prefix = composer.text
        if buffer.complete_state:
            buffer.complete_next()
            return
        matches = [name for name in COMMANDS if name.startswith(prefix)]
        if len(matches) == 1:
            name = matches[0]
            buffer.set_document(Document(name, len(name)))
        elif matches:
            buffer.start_completion(select_first=False)

    @keys.add("escape", "enter")
    def newline(event):
        event.app.layout.focus(composer)
        composer.buffer.insert_text("\n")

    @keys.add("pageup")
    def previous_page(event):
        event.app.layout.focus(transcript)
        scroll_page_up(event)
        event.app.layout.focus(composer)

    @keys.add("pagedown")
    def next_page(event):
        event.app.layout.focus(transcript)
        scroll_page_down(event)
        event.app.layout.focus(composer)

    @keys.add("c-c")
    def reset_composer(event):
        composer.buffer.reset()
        event.app.layout.focus(composer)

    @keys.add("c-d")
    def leave(event):
        event.app.exit()

    body = HSplit([
        bar(header, "header"),
        Window(height=1),
        transcript,
        bar("  Recipe question", "header"),
        composer,
        bar(footer, "footer"),
    ])
    root = FloatContainer(content=body, floats=[Float(xcursor=True, ycursor=True, content=CompletionsMenu())])
    app = Application(
        layout=Layout(root, focused_element=composer),
        key_bindings=keys,
        style=Style.from_dict({
            "header": "bg:#193d3b #d5efeb",
            "title": "bg:#5bd7c4 #132c2c bold",
            "accent": "#55c8b7 bold",
            "composer": "bg:#182726 #e3f1ef",
            "footer": "#a8bbb8",
        }),
        full_screen=True,
        mouse_support=True,
        input=input,
        output=output,
    )
    return app


def run_screen(session):
    build_screen(session).run()
