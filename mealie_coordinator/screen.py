"""Full-screen terminal interface for the recipe library."""
import asyncio
from threading import Thread

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    Dimension, Float, FloatContainer, HSplit, Layout, Window,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from .assistant import printable
from .pasted_recipe import QUOTE_ENDINGS
from .terminal import CHAT_COLORS, CHAT_ERRORS, COMMANDS, command, library_host, line_style, open_recipe_link

WELCOME = """Ask about recipes in your Mealie library.

/search QUERY    Find recipes by keyword
/open NUMBER     Open a search result in your browser
/add [LANGUAGE]  Paste a recipe and review it before saving

/status          Show the library and session settings
/review PATH     Preview a saved recipe plan
/help            See all commands"""


def bar(text, style):
    return Window(FormattedTextControl(text), height=1, style=f"class:{style}")


class TranscriptLexer(Lexer):
    def __init__(self, links, styles):
        self.links = links
        self.styles = styles

    def lex_document(self, document):
        def line_tokens(row):
            line = document.lines[row]
            link = self.links.get(row)
            if link:
                start = link.title_start
                return [("", line[:start]), ("class:recipe-link", line[start:])]
            return [(self.styles.get(row, ""), line)]

        return line_tokens


def build_screen(session, *, input=None, output=None):
    """Build the application without taking over the terminal yet."""
    transcript_links = {}
    transcript_styles = {}
    transcript = TextArea(text=WELCOME, read_only=True, scrollbar=True, focus_on_click=True,
                          lexer=TranscriptLexer(transcript_links, transcript_styles))
    default_mouse_handler = transcript.control.mouse_handler
    composer = TextArea(
        prompt=[("class:accent", "  > ")],
        height=Dimension(min=1, max=6),
        dont_extend_height=True,
        focus_on_click=True,
        style="class:composer",
        history=InMemoryHistory(),
        completer=WordCompleter(list(COMMANDS), sentence=True),
        complete_while_typing=False,
    )
    keys = KeyBindings()
    activity = None
    saving = "Saving recipe to Mealie…"
    reading_recipe = "Reading pasted recipe with OpenAI…"

    def append(label, text, links=()):
        previous = transcript.text + "\n\n" if transcript.text else ""
        heading = printable(label)
        body = printable(text)
        heading_row = previous.count("\n")
        row_offset = heading_row + 1
        if label == "/save" and links:
            body = f"\n{body}\n"
            row_offset += 1
        transcript_links.update({row_offset + link.row: link for link in links})
        user_input = label in {"You", "Pasted recipe text", "Pasted edits"}
        transcript_styles[heading_row] = "class:user-input" if user_input or label.startswith("/") else "class:reply"
        for row, line in enumerate(body.split("\n"), heading_row + 1):
            style = "class:user-input" if user_input else "class:error" if label == "Error" else line_style(line)
            if style:
                transcript_styles[row] = style
        updated = f"{previous}{heading}\n{body}"
        transcript.buffer.set_document(Document(updated, len(updated)), bypass_readonly=True)

    def footer():
        if activity:
            return f"  {activity}"
        if session.paste.capture:
            count = len("\n".join(session.paste.lines).strip().splitlines())
            collected = f"{count} {'line' if count == 1 else 'lines'} collected" if count else "Enter collect"
            review = "Close quote or /done" if session.paste.closing_quotes else "/done review"
            return f"  {collected}  ·  {review}  ·  /cancel discard"
        shortcuts = "  PgUp/PgDn scroll  ·  Ctrl+D exit"
        if get_app().output.get_size().columns >= 90:
            shortcuts = "  Enter send  ·  Alt+Enter newline  ·  Tab commands  ·" + shortcuts
        return shortcuts

    def finish(app, label, text, links=()):
        if text:
            append(label, text, links)
        set_activity(app, None)

    def set_activity(app, message):
        nonlocal activity
        activity = message
        app.invalidate()

    def run_request(app, question, loop, url):
        def post(callback, *args):
            try:
                loop.call_soon_threadsafe(callback, app, *args)
            except RuntimeError:
                # The terminal may have closed while the read was in flight.
                pass

        try:
            if url is not None:
                post(finish, "Browser", open_recipe_link(url))
                return
            if session.paste.capture or question.startswith("/"):
                label = "Recipe draft" if session.paste.starts_parse(question) else question
                result = command(session, question)
                post(finish, label, result.text, result.links)
                return
            answer = session.ask(question, progress=lambda message: post(set_activity, message))
            post(finish, "Mealie", answer)
        except CHAT_ERRORS as exc:
            post(finish, "Error", str(exc))

    @keys.add("enter", filter=Condition(lambda: get_app().layout.has_focus(composer)
                                         or get_app().layout.has_focus(transcript)))
    def submit(event):
        if event.app.layout.has_focus(transcript):
            event.app.layout.focus(composer)
            return
        line = composer.text
        question = line.strip()
        capturing = session.paste.capture
        if not capturing and question in {"/quit", "/exit"}:
            event.app.exit()
            return
        if activity or (not question and not capturing):
            return
        parsing_recipe = session.paste.starts_parse(line)
        composer.buffer.reset(append_to_history=not capturing and not parsing_recipe)
        if parsing_recipe:
            start_request(line if capturing else question, reading_recipe)
            return
        if capturing:
            if result := command(session, line).text:
                append("Recipe draft", result)
            elif question:
                append("Pasted recipe text" if capturing == "recipe" else "Pasted edits", line)
            return
        name = question.split(maxsplit=1)[0]
        if name == "/save":
            start_request(question, saving)
            return
        if name in {"/search", "/open"}:
            start_request(question, "Reading your Mealie library…")
            return
        if question.startswith("/"):
            result = command(session, question)
            if result.exit:
                event.app.exit()
            elif result.clear:
                transcript_links.clear()
                transcript_styles.clear()
                transcript.buffer.set_document(Document(result.text), bypass_readonly=True)
            else:
                append("Recipe draft" if name == "/add" else question, result.text)
                if name == "/add" and session.paste.closing_quotes and session.paste.lines[-1].strip():
                    append("Pasted recipe text", session.paste.lines[-1])
            return
        append("You", question)
        start_request(question, "Waiting for OpenAI…")

    def start_request(question, message, *, url=None):
        app = get_app()
        set_activity(app, message)
        Thread(target=run_request, args=(app, question, asyncio.get_running_loop(), url), daemon=True).start()

    collecting = Condition(lambda: not activity and bool(session.paste.capture))
    waiting_for_quote = collecting & Condition(lambda: not composer.text and bool(session.paste.closing_quotes))

    def close_quote(event):
        event.app.layout.focus(composer)
        start_request(event.data.strip(), reading_recipe)

    for quote in dict.fromkeys(quote for endings in QUOTE_ENDINGS.values() for quote in endings):
        matches_quote = Condition(lambda quote=quote: quote in session.paste.closing_quotes)
        keys.add(quote, filter=waiting_for_quote & matches_quote)(close_quote)

    @keys.add(Keys.BracketedPaste, filter=collecting)
    def paste_into_composer(event):
        if not composer.text and event.data.strip() in session.paste.closing_quotes:
            close_quote(event)
        else:
            event.app.layout.focus(composer)
            composer.buffer.insert_text(event.data.replace("\r\n", "\n").replace("\r", "\n"))

    def click_recipe_link(event):
        link = transcript_links.get(event.position.y)
        if (link and not activity and event.button == MouseButton.LEFT
                and event.event_type == MouseEventType.MOUSE_UP):
            line = transcript.buffer.document.lines[event.position.y]
            if link.title_start <= event.position.x < len(line):
                start_request("", "Opening recipe…", url=link.url)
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
        if activity != saving:
            event.app.exit()

    header = [
        ("class:title", "  Mealie Coordinator  "),
        ("class:header", f"  {printable(library_host(session))}"),
    ]
    body = HSplit([
        bar(header, "header"),
        Window(height=1),
        transcript,
        bar(lambda: "  Paste recipe text" if session.paste.capture else "  Your message", "input-label"),
        composer,
        bar(footer, "footer"),
    ])
    root = FloatContainer(content=body, floats=[Float(xcursor=True, ycursor=True, content=CompletionsMenu())])
    return Application(
        layout=Layout(root, focused_element=composer),
        key_bindings=keys,
        style=Style.from_dict({
            **CHAT_COLORS,
            "header": "bg:#193d3b #d5efeb",
            "title": "bg:#5bd7c4 #132c2c bold",
            "accent": "#86bdff bold",
            "input-label": "bg:#243b60 #c1dcff bold",
            "composer": "bg:#17263d #e3efff",
            "footer": "#ddc896",
        }),
        full_screen=True,
        mouse_support=True,
        input=input,
        output=output,
    )


def run_screen(session):
    build_screen(session).run()
