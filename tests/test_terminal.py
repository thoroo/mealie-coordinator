import asyncio
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from mealie_coordinator import assistant, terminal
from tests.test_coordinator import Mealie


class TerminalTests(unittest.TestCase):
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

        with patch.object(session, "ask", side_effect=answer) as ask, create_pipe_input() as pipe:
            app = build_screen(session, input=pipe, output=output)
            task = asyncio.create_task(app.run_async())
            try:
                await asyncio.wait_for(wait_for_text("Mealie Coordinator"), 2)
                await asyncio.wait_for(wait_for_text("  > "), 2)
                pipe.send_text("/stat\t\r")
                await asyncio.wait_for(wait_for_text("Default translation"), 2)
                pipe.send_text("What soups are there?\r")
                await asyncio.wait_for(started.wait(), 2)
                await asyncio.wait_for(wait_for_text("Two soups in your library."), 2)
                ask.assert_called_once()
                self.assertEqual(ask.call_args.args, ("What soups are there?",))
                self.assertTrue(callable(ask.call_args.kwargs["progress"]))
                pipe.send_text("/quit\r")
                await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
