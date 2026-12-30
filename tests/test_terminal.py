import asyncio
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from mealie_coordinator import assistant, cli, terminal
from tests.test_coordinator import Mealie


class TerminalTests(unittest.TestCase):
    def test_plain_chat_search_opens_third_result_without_openai(self):
        api = Mealie()
        api.recipes["tomatsoppa"] = {"slug": "tomatsoppa", "name": "Tomatsoppa"}
        api.recipes["tomato-soup"] = {"slug": "tomato-soup", "name": "Tomato soup"}
        with patch.dict(terminal.os.environ, {"OPENAI_API_KEY": ""}), \
                patch.object(cli, "Mealie", return_value=api), \
                patch.object(assistant.client, "request") as request, \
                patch.object(api, "call", return_value={"groupSlug": "my kitchen"}) as profile, \
                patch.object(terminal.webbrowser, "open", return_value=True) as browser, \
                patch("builtins.input", side_effect=["/search soup", "/open 3", "/quit"]), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["chat", "--plain"]), 0)

        self.assertIn("1. [Carrot soup](https://mealie.example/g/my%20kitchen/r/carrot-soup)\n"
                      "2. [Lentil soup](https://mealie.example/g/my%20kitchen/r/lentil-soup)\n"
                      "3. [Tomato soup](https://mealie.example/g/my%20kitchen/r/tomato-soup)", output.getvalue())
        self.assertNotIn("Tomatsoppa", output.getvalue())
        self.assertIn("Opened Tomato soup", output.getvalue())
        browser.assert_called_once_with("https://mealie.example/g/my%20kitchen/r/tomato-soup")
        profile.assert_called_once_with("GET", "/api/users/self")
        request.assert_not_called()
        self.assertEqual(api.writes, [])

    def test_open_only_uses_the_current_result_list(self):
        session = assistant.Session(Mealie())
        with patch.object(terminal.webbrowser, "open") as browser:
            self.assertIn("first", terminal.command(session, "/open 1").text)
            terminal.command(session, "/search soup")
            self.assertIn("Usage", terminal.command(session, "/open two").text)
            self.assertIn("1 to 2", terminal.command(session, "/open 0").text)
            self.assertIn("1 to 2", terminal.command(session, "/open 3").text)
            self.assertIn("No matching recipes", terminal.command(session, "/search pizza").text)
            self.assertIn("first", terminal.command(session, "/open 1").text)
            terminal.command(session, "/search soup")
            terminal.command(session, "/clear")
            self.assertIn("first", terminal.command(session, "/open 1").text)
        browser.assert_not_called()

    def test_plain_terminal_hyperlink_uses_only_the_recipe_title_as_label(self):
        result = terminal.command(assistant.Session(Mealie()), "/search carrot")
        self.assertIn(
            "1. \x1b]8;;https://mealie.example/g/home/r/carrot-soup\x1b\\Carrot soup\x1b]8;;\x1b\\",
            result.plain_text(hyperlinks=True),
        )

    def test_open_prints_recipe_url_when_browser_is_unavailable(self):
        session = assistant.Session(Mealie())
        terminal.command(session, "/search soup")
        with patch.object(terminal.webbrowser, "open", return_value=False):
            result = terminal.command(session, "/open 2")
        self.assertIn("https://mealie.example/g/home/r/lentil-soup", result.text)

    def test_search_displays_results_when_mealie_profile_is_temporarily_unavailable(self):
        session = assistant.Session(Mealie())
        with patch.object(session.api, "call", side_effect=[RuntimeError("Profile unavailable"), {"groupSlug": "home"}]), \
                patch.object(terminal.webbrowser, "open", return_value=True) as browser:
            result = terminal.command(session, "/search soup")
            self.assertIn("1. Carrot soup (carrot-soup)", result.text)
            self.assertIn("Opened Carrot soup", terminal.command(session, "/open 1").text)
        browser.assert_called_once_with("https://mealie.example/g/home/r/carrot-soup")

    def test_missing_screen_dependency_explains_plain_fallback(self):
        session = assistant.Session(Mealie())
        with patch.object(terminal.sys.stdin, "isatty", return_value=True), \
                patch.object(terminal.sys.stdout, "isatty", return_value=True), \
                patch.dict(terminal.os.environ, {"TERM": "xterm"}), \
                patch.dict(terminal.sys.modules, {"mealie_coordinator.screen": None}), \
                patch.object(terminal, "plain_chat") as plain, redirect_stderr(io.StringIO()) as error:
            import builtins

            import_module = builtins.__import__

            def without_prompt_toolkit(name, *args, **kwargs):
                if name == "screen":
                    raise ModuleNotFoundError(name="prompt_toolkit")
                return import_module(name, *args, **kwargs)

            with patch.object(builtins, "__import__", side_effect=without_prompt_toolkit):
                terminal.interactive(session)
        plain.assert_called_once_with(session)
        self.assertIn("Activate the project's virtual environment", error.getvalue())

    def test_status_shows_library_and_access(self):
        session = assistant.Session(Mealie())
        status = terminal.command(session, "/status").text
        self.assertIn("mealie.example", status)
        self.assertIn("Read-only chat", status)
        self.assertNotIn(session.model, status)
        self.assertNotIn("/model", terminal.command(session, "/help").text)

    def test_review_preserves_windows_paths(self):
        session = assistant.Session(Mealie())
        plan = r"C:\Users\Mealie\recipe plans\plan.json"
        with patch.object(terminal, "read", return_value={"jobs": []}) as reader:
            terminal.command(session, f"/review {plan}")
        self.assertEqual(reader.call_args.args[0], Path(plan))

    def test_review_uses_local_plan_and_clear_resets_history(self):
        session = assistant.Session(Mealie())
        session.history.append({"role": "user", "content": "soup"})
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir) / "my plan.json"
            path.write_text(json.dumps({
                "operation": "add",
                "jobs": [{"source": "url", "status": "planned",
                          "proposal": "https://example.com/soup"}],
            }), encoding="utf-8")
            result = terminal.command(session, f'/review "{path}"')
        self.assertIn("https://example.com/soup", result.text)
        self.assertEqual(session.api.writes, [])
        self.assertTrue(terminal.command(session, "/clear").clear)
        self.assertEqual(session.history, [])


@unittest.skipUnless(importlib.util.find_spec("prompt_toolkit"), "terminal dependency is unavailable")
class ScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_screen_renders_and_accepts_a_question(self):
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.layout.controls import BufferControl
        from prompt_toolkit.output.vt100 import Vt100_Output

        from mealie_coordinator.screen import build_screen

        rendered = io.StringIO()
        output = Vt100_Output(rendered, lambda: Size(rows=24, columns=100), enable_cpr=False)
        session = assistant.Session(Mealie())
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def answer(question, *, progress):
            loop.call_soon_threadsafe(started.set)
            return f"Two soups in your library. Asked: {question}"

        async def wait_for_text(text):
            while text not in rendered.getvalue():
                await asyncio.sleep(0.01)

        async def wait_for_transcript(text):
            while text not in transcript.text:
                await asyncio.sleep(0.01)

        with patch.object(session, "ask", side_effect=answer) as ask, \
                patch.object(session.api, "call", return_value={"groupSlug": "home"}), \
                patch.object(terminal.webbrowser, "open", side_effect=[False, True]) as browser, \
                create_pipe_input() as pipe:
            app = build_screen(session, input=pipe, output=output)
            transcript_window = next(
                window for window in app.layout.find_all_windows()
                if isinstance(window.content, BufferControl) and window.content.buffer.read_only()
            )
            transcript = transcript_window.content.buffer
            task = asyncio.create_task(app.run_async())
            try:
                await asyncio.wait_for(wait_for_text("Mealie Coordinator"), 2)
                await asyncio.wait_for(wait_for_text("  > "), 2)
                pipe.send_text("/stat\t\r")
                await asyncio.wait_for(wait_for_text("Default translation"), 2)
                pipe.send_text("/sear\t soup\r")
                await asyncio.wait_for(wait_for_transcript("2. Lentil soup"), 2)
                await asyncio.wait_for(wait_for_text("Carrot soup"), 2)
                self.assertNotIn("https://", transcript.text)
                row = transcript.document.lines.index("1. Carrot soup")
                y, x = transcript_window.render_info._rowcol_to_yx[row, 3]
                pipe.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
                await asyncio.wait_for(wait_for_transcript("Could not open your browser."), 2)
                pipe.send_text("/open 2\r")
                await asyncio.wait_for(wait_for_transcript("Opened Lentil soup"), 2)
                self.assertEqual(browser.call_args_list, [
                    call("https://mealie.example/g/home/r/carrot-soup"),
                    call("https://mealie.example/g/home/r/lentil-soup"),
                ])
                ask.assert_not_called()
                pipe.send_text("What soups are there?\r")
                await asyncio.wait_for(started.wait(), 2)
                await asyncio.wait_for(wait_for_transcript("Two soups in your library."), 2)
                ask.assert_called_once()
                self.assertEqual(ask.call_args.args, ("What soups are there?",))
                self.assertTrue(callable(ask.call_args.kwargs["progress"]))
                pipe.send_text("/quit\r")
                await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
