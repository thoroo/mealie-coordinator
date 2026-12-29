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
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from .assistant import printable
from .terminal import CHAT_ERRORS, COMMANDS, command, library_host, open_recipe_link

WELCOME = """Ask about recipes in your Mealie library.

/search QUERY    Find recipes by keyword
/open NUMBER     Open a search result in your browser

/status          Show the library and session settings
/review PATH     Preview a saved recipe plan
/help            See all commands"""


def bar(text, style):
    return Window(FormattedTextControl(text), height=1, style=f"class:{style}")


class TranscriptLexer(Lexer):
    def __init__(self, links):
        self.links = links

    def lex_document(self, document):
        def line_tokens(row):
            line = document.lines[row]
            link = self.links.get(row)
            if link:
                start = link.title_start
                return [("", line[:start]), ("class:recipe-link", line[start:])]
            return [("", line)]

        return line_tokens


def build_screen(session, *, input=None, output=None):
    """Build the application without taking over the terminal yet."""
    transcript_links = {}
    transcript = TextArea(text=WELCOME, read_only=True, scrollbar=True, focus_on_click=True,
                          lexer=TranscriptLexer(transcript_links))
    default_mouse_handler = transcript.control.mouse_handler
    composer = TextArea(
        prompt=[("class:accent", "  > ")],
        height=Dimension(min=1, preferred=3, max=6),
        style="class:composer",
        history=InMemoryHistory(),
        completer=WordCompleter(list(COMMANDS), sentence=True),
        complete_while_typing=False,
    )
    keys = KeyBindings()
    activity = None

    def append(label, text, links=()):
        current = transcript.text
        heading = f"{current}\n\n{printable(label)}\n"
        row_offset = heading.count("\n")
        transcript_links.update({row_offset + link.row: link for link in links})
        updated = heading + printable(text)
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

    def finish(label, text, links=()):
        append(label, text, links)
        set_activity(None)

    def set_activity(message):
        nonlocal activity
        activity = message
        app.invalidate()

    def run_request(question, loop, url):
        def post(callback, *args):
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                # The terminal may have closed while the read was in flight.
                pass

        try:
            if url is not None:
                post(finish, "Browser", open_recipe_link(url, question))
                return
            if question.startswith("/"):
                result = command(session, question)
                post(finish, question, result.text, result.links)
                return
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
        if question.split(maxsplit=1)[0] in {"/search", "/open"}:
            start_request(question, "Reading your Mealie library…")
            return
        if question.startswith("/"):
            result = command(session, question)
            if result.exit:
                event.app.exit()
            elif result.clear:
                transcript_links.clear()
                transcript.buffer.set_document(Document(result.text), bypass_readonly=True)
            else:
                append(question, result.text)
            return
        append("You", question)
        start_request(question, "Waiting for OpenAI…")

    def start_request(question, message, *, url=None):
        set_activity(message)
        Thread(target=run_request, args=(question, asyncio.get_running_loop(), url), daemon=True).start()

    def click_recipe_link(event):
        link = transcript_links.get(event.position.y)
        if (link and not activity and event.button == MouseButton.LEFT
                and event.event_type == MouseEventType.MOUSE_UP):
            line = transcript.buffer.document.lines[event.position.y]
            if link.title_start <= event.position.x < len(line):
                start_request(line[link.title_start:], "Opening recipe…", url=link.url)
                return None
        return default_mouse_handler(event)

    transcript.control.mouse_handler = click_recipe_link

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
            "recipe-link": "#55c8b7 underline",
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
