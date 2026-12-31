"""Full-screen terminal interface for the recipe library."""
import asyncio
from dataclasses import dataclass
from threading import Thread

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_up
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    ConditionalContainer, Dimension, DynamicContainer, Float, FloatContainer, HSplit, Layout, ScrollablePane, Window,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from .assistant import Session, printable
from .pasted_recipe import QUOTE_ENDINGS
from .terminal import CHAT_COLORS, CHAT_ERRORS, COMMANDS, chat_reply, command, library_host, line_style, open_recipe_link

WELCOME = """Ask about recipes in your Mealie library.

/search QUERY    Find recipes by keyword
/open NUMBER     Open a search result in your browser
/add [LANGUAGE]  Paste a recipe and review it before saving

/status          Show the library and session settings
/review PATH     Preview a saved recipe plan
/help            See all commands"""


def bar(text, style):
    return Window(FormattedTextControl(text), height=1, style=f"class:{style}")


def chat_row(title, activate):
    keys = KeyBindings()

    @keys.add("enter")
    @keys.add(" ")
    def open_from_keyboard(event):
        activate()

    control = FormattedTextControl(f"  {title}", focusable=True, key_bindings=keys, show_cursor=False)

    def click(event):
        if event.event_type == MouseEventType.MOUSE_UP and event.button in (MouseButton.LEFT, MouseButton.NONE):
            activate()
            return None
        return NotImplemented

    control.mouse_handler = click
    return Window(control, height=1, wrap_lines=False,
                  style=lambda: "class:chat-row.focused" if get_app().layout.has_focus(control) else "class:chat-row")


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


@dataclass
class ChatView:
    container: FloatContainer
    composer: TextArea
    saving: Condition
    title: str = ""


def build_chat(session, *, start_chat, quit_app, chat_list):
    transcript_links = {}
    transcript_styles = {}
    is_intro = Condition(lambda: not view.title)
    transcript = TextArea(text=WELCOME, read_only=True, focusable=~is_intro,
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
    following = True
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
        cursor = len(updated) if following else transcript.buffer.cursor_position
        transcript.buffer.set_document(Document(updated, cursor), bypass_readonly=True)

    def follow_latest():
        nonlocal following
        following = True
        transcript.buffer.cursor_position = len(transcript.text)

    def scroll_to_row(row):
        nonlocal following
        window = transcript.window
        info = window.render_info
        if info is None or info.window_height == 0:
            return
        # A wrapped line can occupy several screen rows. Use its rendered height
        # when finding the last page, even if the buffer has few logical lines.
        height = 0
        last_page = info.ui_content.line_count - 1
        for index in range(last_page, -1, -1):
            height += info.get_height_for_line(index)
            if height > info.window_height:
                break
            last_page = index
        if row >= last_page:
            follow_latest()
        else:
            following = False
            row = max(0, row)
            transcript.buffer.cursor_position = transcript.document.translate_row_col_to_index(row, 0)
            window.vertical_scroll = row

    def footer():
        if activity:
            return f"  {activity}"
        if session.paste.capture:
            count = len("\n".join(session.paste.lines).strip().splitlines())
            collected = f"{count} {'line' if count == 1 else 'lines'} collected" if count else "Enter collect"
            review = "Close quote or /done" if session.paste.closing_quotes else "/done review"
            return f"  {collected}  ·  {review}  ·  /cancel discard"
        if is_intro():
            return "  Enter start chat  ·  Click a chat or use Tab"
        shortcuts = "  PgUp/PgDn scroll  ·  Esc chats"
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
            result = chat_reply(session, question, progress=lambda message: post(set_activity, message))
            post(finish, "Mealie", result.text, result.links)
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
            quit_app()
            return
        if activity or (not question and not capturing):
            return
        if is_intro():
            transcript.buffer.set_document(Document(""), bypass_readonly=True)
            start_chat(view, question)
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
        if name in {"/search", "/more", "/open"}:
            start_request(question, "Reading your Mealie library…")
            return
        if question.startswith("/"):
            result = command(session, question)
            if result.exit:
                quit_app()
            elif result.clear:
                transcript_links.clear()
                transcript_styles.clear()
                transcript.buffer.set_document(Document(result.text), bypass_readonly=True)
                follow_latest()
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
        if event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            direction = -1 if event.event_type == MouseEventType.SCROLL_UP else 1
            scroll_to_row(transcript.window.vertical_scroll + direction)
            return None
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
        if is_intro() and (not event.app.layout.has_focus(composer) or not composer.text):
            event.app.layout.focus_next()
            return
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

    @keys.add("s-tab", filter=is_intro)
    def previous_chat(event):
        event.app.layout.focus_previous()

    @keys.add("escape", "enter")
    def newline(event):
        event.app.layout.focus(composer)
        composer.buffer.insert_text("\n")

    @keys.add("pageup", filter=~is_intro)
    def previous_page(event):
        nonlocal following
        following = False
        event.app.layout.focus(transcript)
        scroll_page_up(event)
        event.app.layout.focus(composer)

    @keys.add("pagedown", filter=~is_intro)
    def next_page(event):
        info = transcript.window.render_info
        if info and info.displayed_lines:
            scroll_to_row(max(info.last_visible_line(), transcript.window.vertical_scroll + 1))

    @keys.add("c-home", filter=~is_intro)
    def transcript_start(event):
        scroll_to_row(0)

    @keys.add("c-end", filter=~is_intro)
    def transcript_end(event):
        follow_latest()

    @keys.add("c-c")
    def reset_composer(event):
        composer.buffer.reset()
        event.app.layout.focus(composer)

    body = HSplit([
        transcript,
        ConditionalContainer(DynamicContainer(chat_list), filter=is_intro),
        bar(lambda: "  Paste recipe text" if session.paste.capture else "  New chat" if is_intro()
            else "  Your message", "input-label"),
        composer,
        bar(footer, "footer"),
    ], key_bindings=keys)
    root = FloatContainer(content=body, floats=[Float(xcursor=True, ycursor=True, content=CompletionsMenu())])
    view = ChatView(root, composer, Condition(lambda: activity == saving))
    return view


def build_screen(session, *, input=None, output=None):
    """Build the application without taking over the terminal yet."""
    keys = KeyBindings()
    conversations = []
    selected = None
    history_buttons = HSplit([])
    history = ConditionalContainer(HSplit([
        bar("  Chats", "header"),
        ScrollablePane(history_buttons, height=lambda: Dimension(min=1, preferred=min(5, len(conversations)), max=5),
                       show_scrollbar=False),
    ]), filter=Condition(lambda: bool(conversations)))

    def select(view):
        nonlocal selected
        selected = view
        get_app().layout.focus((selected or intro).composer)

    def start_chat(view, question):
        nonlocal intro
        title = " ".join(printable(question).split())
        if question.split(maxsplit=1)[0] == "/add":
            title = "Recipe import"
        view.title = title if len(title) <= 34 else title[:33] + "…"
        conversations.append(view)
        history_buttons.children.append(chat_row(f"{len(conversations)}. {view.title}", lambda: select(view)))
        intro = make_intro(Session(session.api, debug=session.debug))
        select(view)

    def quit_app():
        if not any(chat.saving() for chat in conversations):
            get_app().exit()

    def make_intro(chat_session):
        return build_chat(chat_session, start_chat=start_chat, quit_app=quit_app, chat_list=lambda: history)

    intro = make_intro(session)

    @keys.add("escape", filter=Condition(lambda: selected is not None))
    def show_intro(event):
        select(None)

    @keys.add("c-d")
    def quit_key(event):
        quit_app()

    header = [
        ("class:title", "  Mealie Coordinator  "),
        ("class:header", f"  {printable(library_host(session))}"),
    ]
    root = HSplit([
        bar(header, "header"),
        Window(height=1),
        DynamicContainer(lambda: (selected or intro).container),
    ])
    return Application(
        layout=Layout(root, focused_element=intro.composer),
        key_bindings=keys,
        style=Style.from_dict({
            **CHAT_COLORS,
            "header": "bg:#193d3b #d5efeb",
            "title": "bg:#5bd7c4 #132c2c bold",
            "accent": "#86bdff bold",
            "input-label": "bg:#243b60 #c1dcff bold",
            "composer": "bg:#17263d #e3efff",
            "footer": "#ddc896",
            "chat-row": "bg:#192b39 #a7ceff",
            "chat-row.focused": "bg:#243b60 #c1dcff bold",
        }),
        full_screen=True,
        mouse_support=True,
        input=input,
        output=output,
    )


def run_screen(session):
    build_screen(session).run()
