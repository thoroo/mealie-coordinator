import asyncio
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from mealie_coordinator import assistant, cli, recipe_ai, recipes, terminal
from tests.test_assistant import answer_reply, tool_reply
from tests.test_coordinator import BRIEF_DRAFT, Mealie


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

    def test_search_filters_paginate_with_stable_numbers_and_links(self):
        api = Mealie()
        common = {
            "tags": [{"name": "Weeknight Meals", "slug": "weeknight-meals"}],
            "recipeCategory": [{"name": "Dinner", "slug": "dinner"}],
            "performTimeSeconds": 1800,
        }
        api.recipes = {
            f"soup-{number}": {**common, "slug": f"soup-{number}", "name": f"Soup {number}"}
            for number in range(1, 17)
        }
        api.recipes.update({
            "slow": {**common, "slug": "slow", "name": "Slow soup", "performTimeSeconds": 1801},
            "untagged": {**common, "slug": "untagged", "name": "Untagged soup", "tags": []},
            "starter": {**common, "slug": "starter", "name": "Starter soup", "recipeCategory": []},
            "salad": {**common, "slug": "salad", "name": "Salad"},
        })
        session = assistant.Session(api)
        with patch.object(api, "items", wraps=api.items) as inventory, \
                patch.object(assistant.client, "request") as request, \
                patch.object(terminal.webbrowser, "open", return_value=True) as browser:
            self.assertIn("find recipes first", terminal.command(session, "/more").text)
            first = terminal.command(
                session, '/search soup --tag "WEEKNIGHT MEALS" --category dinner --max-cook-time 30',
            )
            self.assertIn("Showing 1–15 of 16 matches", first.text)
            self.assertIn("15. Soup 15", first.text)
            api.recipes.pop("soup-1")
            second = terminal.command(session, "/more")
            self.assertIn("16. Soup 16", second.text)
            self.assertIn("No more matching recipes", second.text)
            self.assertEqual(second.links, (
                terminal.RecipeLink(0, 4, "https://mealie.example/g/home/r/soup-16"),
            ))
            self.assertIn("Opened Soup 1", terminal.command(session, "/open 1").text)
            self.assertIn("Opened Soup 16", terminal.command(session, "/open 16").text)
            self.assertIn("No more matching recipes", terminal.command(session, "/more").text)
            inventory.assert_called_once_with("recipes")
            request.assert_not_called()
            self.assertEqual(browser.call_args_list, [
                call("https://mealie.example/g/home/r/soup-1"),
                call("https://mealie.example/g/home/r/soup-16"),
            ])
            terminal.command(session, "/clear")
            self.assertIn("find recipes first", terminal.command(session, "/more").text)

    def test_filter_only_search_accepts_legacy_times_and_rejects_invalid_filters(self):
        api = Mealie()
        api.recipes["carrot-soup"].update(performTime="PT30M")
        api.recipes["lentil-soup"].update(cookTime="1 hour 5 minutes")
        api.recipes["unknown"] = {"slug": "unknown", "name": "Unknown", "totalTimeSeconds": 600}
        session = assistant.Session(api)
        result = terminal.command(session, "/search --max-cook-time 64")
        self.assertIn("1. Carrot soup", result.text)
        self.assertNotIn("Lentil soup", result.text)
        self.assertNotIn("Unknown", result.text)
        self.assertIn("2. Lentil soup", terminal.command(session, "/search --max-cook-time 65").text)
        for invalid in ("--tag", '--category ""', "--max-cook-time -1",
                        "--max-cook-time quick", "--unknown value"):
            with self.subTest(invalid=invalid):
                self.assertIn("Usage: /search", terminal.command(session, f"/search {invalid}").text)

    def test_plain_chat_mixes_natural_language_search_actions_and_slash_commands(self):
        api = Mealie()
        for recipe in api.recipes.values():
            recipe.update(tags=[{"name": "Weeknight Meals"}], performTimeSeconds=1800)
        api.recipes["slow-soup"] = {
            "slug": "slow-soup", "name": "Slow soup", "tags": [{"name": "Weeknight Meals"}],
            "performTimeSeconds": 1801,
        }
        replies = [
            tool_reply("browse_recipes", {"query": "soup", "tag": "Weeknight Meals", "max_cook_time": True}),
            tool_reply("browse_recipes", {"query": "soup", "tag": "Weeknight Meals", "max_cook_time": 30}),
            tool_reply("open_result", {"number": 2}),
            tool_reply("browse_more", {}),
        ]
        inputs = [
            "Show me soups tagged Weeknight Meals that need half an hour or less of cooking",
            "/more", "Open result two in my browser", "/open 1",
            '/search soup --tag "Weeknight Meals" --max-cook-time 30', "Next page please", "/quit",
        ]
        with patch.dict(terminal.os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(terminal, "PAGE_SIZE", 1), \
                patch.object(assistant.client, "request", side_effect=replies) as model, \
                patch.object(terminal.webbrowser, "open", return_value=True) as browser, \
                patch("builtins.input", side_effect=inputs), redirect_stdout(io.StringIO()) as output:
            terminal.plain_chat(assistant.Session(api))

        transcript = output.getvalue()
        self.assertEqual(transcript.count("2. [Lentil soup]"), 2)
        self.assertIn("Opened Lentil soup", transcript)
        self.assertIn("Opened Carrot soup", transcript)
        self.assertNotIn("Slow soup", transcript)
        self.assertEqual(model.call_count, 4)
        self.assertEqual(browser.call_args_list, [
            call("https://mealie.example/g/home/r/lentil-soup"),
            call("https://mealie.example/g/home/r/carrot-soup"),
        ])
        self.assertEqual(api.writes, [])

    def test_natural_language_search_uses_swedish_names_labels_and_cook_times(self):
        api = Mealie()
        weeknight = [{"name": "Vardagsmat"}]
        api.recipes = {
            "morotssoppa": {"slug": "morotssoppa", "name": "Morotssoppa", "tags": weeknight,
                            "performTime": "30 minuter"},
            "linssoppa": {"slug": "linssoppa", "name": "Linssoppa", "tags": weeknight,
                          "performTime": "1 timme 10 minuter"},
            "tomatsoppa": {"slug": "tomatsoppa", "name": "Tomatsoppa", "performTimeSeconds": 1200},
            "svampsoppa": {"slug": "svampsoppa", "name": "Svampsoppa", "tags": weeknight,
                           "totalTimeSeconds": 1200},
        }
        replies = iter([
            tool_reply("get_search_vocabulary", {}),
            tool_reply("browse_recipes", {"query": "soup", "tag": "Weeknight Meals", "max_cook_time": 30}),
            tool_reply("browse_recipes", {"query": "sopp", "tag": "Vardagsmat", "max_cook_time": 30}),
        ])
        tool_results = []

        def respond(*args, **kwargs):
            last_message = args[4]["messages"][-1]
            if last_message["role"] == "tool":
                tool_results.append(json.loads(last_message["content"]))
            return next(replies)

        with patch.dict(terminal.os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(api, "items", wraps=api.items) as inventory, \
                patch.object(assistant.client, "request", side_effect=respond):
            result = terminal.chat_reply(
                assistant.Session(api), "Show me soups tagged Weeknight Meals that take at most 30 minutes to cook."
            )

        self.assertIn("Morotssoppa", tool_results[0]["recipeTitles"])
        self.assertEqual(tool_results[0]["tags"], ["Vardagsmat"])
        self.assertEqual(tool_results[1], {"total": 0, "searchVocabulary": tool_results[0]})
        self.assertEqual(result.text.splitlines()[0], "1. Morotssoppa")
        self.assertEqual(len(result.links), 1)
        inventory.assert_called_once_with("recipes")

    def test_natural_language_search_can_explain_a_missing_tag_after_no_matches(self):
        api = Mealie()
        api.recipes["carrot-soup"].update(name="Morotssoppa", performTime="20 minuter")
        replies = [
            tool_reply("browse_recipes", {"query": "sopp", "tag": "Weeknight Meals", "max_cook_time": 30}),
            answer_reply("Your collection has no Weeknight Meals tag."),
        ]
        session = assistant.Session(api)
        with patch.dict(terminal.os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(assistant.client, "request", side_effect=replies):
            result = terminal.chat_reply(session, "Show me quick soups tagged Weeknight Meals.")

        self.assertEqual(result.text, "Your collection has no Weeknight Meals tag.")
        self.assertEqual(result.links, ())
        self.assertIn("No more matching recipes", terminal.command(session, "/more").text)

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
        self.assertIn("Recipe imports require /save", status)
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

    def test_plain_chat_paste_flags_gaps_and_applies_only_after_edits_and_save(self):
        session = assistant.Session(Mealie())
        draft = {
            "name": "Citrontryfflar", "description": "", "recipeYield": "",
            "recipeIngredient": ["? g choklad", "½ citron"], "recipeInstructions": [],
            "warnings": ["Otydlig mängd choklad.", "Tillagningssteg saknas."],
        }
        source = "Citrontryfflar\n\nIngredienser\n? g choklad\n½ citron"

        def prompts():
            yield from ["/add", *source.split("\n"), "/done", "/source", "/save"]
            self.assertEqual(session.api.writes, [])
            yield from ["/edit ingredients", "200 g choklad", "½ citron", "/done",
                        "/edit servings 8 tryfflar", "/edit steps", "Smält chokladen.",
                        "Rör ner citronskal.", "/done", "/draft"]
            self.assertEqual(session.api.writes, [])
            yield from ["/save", "/save", "/quit"]

        with tempfile.TemporaryDirectory() as workdir, \
                patch.object(recipes, "PLAN_DIR", Path(workdir)), \
                patch.object(recipe_ai, "generate_json", return_value=(draft, {})) as ai, \
                patch.object(session, "ask") as ask, \
                patch("builtins.input", side_effect=prompts()), redirect_stdout(io.StringIO()) as output:
            terminal.plain_chat(session)
            journal, = Path(workdir).glob("add-*.json")
            self.assertEqual(json.loads(journal.read_text(encoding="utf-8"))["jobs"][0]["status"], "applied")

        ask.assert_not_called()
        ai.assert_called_once()
        self.assertEqual(ai.call_args.args[1], {"recipeText": source, "targetLanguage": None})
        self.assertIn(source, output.getvalue())
        self.assertIn("Otydlig mängd choklad.", output.getvalue())
        self.assertIn("Add the missing steps", output.getvalue())
        self.assertIn("\nhttps://mealie.example/g/home/r/lemon-soup\n", output.getvalue())
        self.assertNotIn("Plan journal", output.getvalue())
        (method, endpoint, body), = session.api.writes
        self.assertEqual((method, endpoint), ("POST", "/api/recipes/create/html-or-json"))
        schema = json.loads(body["data"])
        self.assertEqual(schema["recipeYield"], "8 tryfflar")
        self.assertEqual(schema["recipeIngredient"], ["200 g choklad", "½ citron"])
        self.assertEqual([step["text"] for step in schema["recipeInstructions"]],
                         ["Smält chokladen.", "Rör ner citronskal."])
        self.assertNotIn("description", schema)

    def test_paste_saves_matched_ingredients_and_preserves_unmatched_text(self):
        with patch.object(cli, "Mealie", return_value=Mealie()), patch.object(terminal, "interactive") as run:
            self.assertEqual(cli.main(["--debug"]), 0)
        session = run.call_args.args[0]
        lines = ["2,4 liter vispgrädde", "¾ dl strösocker", "12 gelatinblad", "½–1 citron"]
        session.api.parsed_ingredients = [
            {"input": lines[0], "ingredient": {"quantity": 2.4, "food": {"id": "cream"}, "unit": {"id": "liter"}}},
            {"input": lines[1], "ingredient": {"quantity": 0.75, "food": {"id": "sugar"}, "unit": {"id": "dl"}}},
            {"input": lines[2], "ingredient": {"quantity": 12, "food": {"id": "gelatin"}, "unit": None}},
            {"input": lines[3], "ingredient": {"quantity": 0.5, "food": {"name": "citron"}, "unit": None}},
        ]
        draft = {**BRIEF_DRAFT, "recipeIngredient": lines, "warnings": []}
        with tempfile.TemporaryDirectory() as workdir, \
                patch.object(recipes, "PLAN_DIR", Path(workdir)), \
                patch.object(recipe_ai, "generate_json", return_value=(draft, {})):
            for command in ('/add "Saffranspannacotta"', "/draft"):
                terminal.command(session, command)
            self.assertEqual(session.api.parser_requests, [])
            result = terminal.command(session, "/save")
            journal, = Path(workdir).glob("add-*.json")
            saved_job = json.loads(journal.read_text(encoding="utf-8"))["jobs"][0]

        url = "https://mealie.example/g/home/r/lemon-soup"
        self.assertEqual(result.text.splitlines()[0], url)
        self.assertEqual(result.links, (terminal.RecipeLink(0, 0, url),))
        self.assertIn(f"Plan journal: {journal}", result.text)
        self.assertIn("Ingredients interpreted: 3 of 4", result.text)
        self.assertEqual(session.api.parser_requests, [{"parser": "brute", "ingredients": lines}])
        self.assertEqual([write[0] for write in session.api.writes], ["POST", "PATCH"])
        rows = session.api.recipes["lemon-soup"]["recipeIngredient"]
        self.assertEqual([row["quantity"] for row in rows], [2.4, 0.75, 12, 0])
        self.assertEqual([row["originalText"] for row in rows], lines)
        self.assertEqual([row["referenceId"] for row in rows], [f"imported-{index}" for index in range(4)])
        self.assertEqual(rows[-1]["note"], lines[-1])
        self.assertEqual(saved_job["status"], "applied")
        self.assertEqual(saved_job["after"]["recipeIngredient"], rows)

    def test_failed_import_requires_checking_the_journal_before_retry(self):
        session = assistant.Session(Mealie())
        session.api.fail_write = True
        with tempfile.TemporaryDirectory() as workdir, \
                patch.object(recipes, "PLAN_DIR", Path(workdir)), \
                patch.object(recipe_ai, "generate_json", return_value=({**BRIEF_DRAFT, "warnings": []}, {})):
            for line in ("/add", "Lemon soup", "/done"):
                terminal.command(session, line)
            self.assertIn("Check Mealie and the journal", terminal.command(session, "/save").text)
            self.assertIn("prior write needs reconciliation", terminal.command(session, "/save").text)
            self.assertEqual(len(session.api.writes), 1)

    def test_interpretation_write_failure_does_not_create_the_recipe_again(self):
        session = assistant.Session(Mealie())
        session.api.parsed_ingredients = [
            {"input": "1 cup lentils", "ingredient": {"quantity": 1, "food": {"id": "lentils"}, "unit": {"id": "cup"}}},
            {"input": "1 lemon", "ingredient": {"quantity": 1, "food": {"id": "lemon"}, "unit": None}},
        ]
        call_api = session.api.call

        def disconnected_on_patch(method, path, body=None):
            if method == "PATCH":
                raise RuntimeError("Connection lost")
            return call_api(method, path, body)

        with tempfile.TemporaryDirectory() as workdir, \
                patch.object(recipes, "PLAN_DIR", Path(workdir)), \
                patch.object(session.api, "call", side_effect=disconnected_on_patch), \
                patch.object(recipe_ai, "generate_json", return_value=({**BRIEF_DRAFT, "warnings": []}, {})):
            terminal.command(session, '/add "Lemon soup"')
            self.assertIn("Check Mealie and the journal", terminal.command(session, "/save").text)
            self.assertIn("prior write needs reconciliation", terminal.command(session, "/save").text)
            journal, = Path(workdir).glob("add-*.json")
            job = json.loads(journal.read_text(encoding="utf-8"))["jobs"][0]
            self.assertEqual(job["createdSlug"], "lemon-soup")
            self.assertEqual(job["status"], "needs-review")
            self.assertEqual(len(session.api.writes), 1)

    def test_plain_chat_parses_quoted_add_across_input_lines(self):
        source = "Saffranspannacotta med halloncoulis\n24 portioner\n\n¾ dl strösocker\n1. Koka."
        first, *rest = source.split("\n")
        for flag, language, opening, closing in (("", None, '"', '"'), (" --swedish", "Swedish", "“", "”")):
            with self.subTest(flag=flag):
                session = assistant.Session(Mealie())
                lines = ["/add English", "/cancel", f"/add{flag} {opening}{first}", *rest[:-1],
                         f"{rest[-1]}{closing}", "/source", "/quit"]
                with patch.object(recipe_ai, "generate_json",
                                  return_value=({**BRIEF_DRAFT, "warnings": []}, {})) as ai, \
                        patch("builtins.input", side_effect=lines), redirect_stdout(io.StringIO()) as output:
                    terminal.plain_chat(session)
                ai.assert_called_once()
                self.assertEqual(ai.call_args.args[1], {"recipeText": source, "targetLanguage": language})
                self.assertIn("Title: Lemon soup", output.getvalue())
                self.assertIn(source, output.getvalue())
                self.assertEqual(session.api.writes, [])


@unittest.skipUnless(importlib.util.find_spec("prompt_toolkit"), "terminal dependency is unavailable")
class ScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_intro_starts_and_reopens_separate_chats_while_a_reply_is_pending(self):
        from threading import Event

        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.layout.controls import BufferControl
        from prompt_toolkit.output import DummyOutput

        from mealie_coordinator.screen import WELCOME, build_screen

        session = assistant.Session(Mealie(), debug=True)
        first_started = Event()
        release_first = Event()

        def answer(chat, question, *, progress, run_action):
            if question == "First question":
                first_started.set()
                if not release_first.wait(8):
                    raise RuntimeError("The test did not release the first reply")
            chat.history.append({"role": "user", "content": question})
            return f"Reply to {question}"

        def transcript():
            return next(window.content.buffer.text for window in app.layout.find_all_windows()
                        if isinstance(window.content, BufferControl) and window.content.buffer.read_only())

        async def until(predicate):
            while not predicate():
                await asyncio.sleep(0.01)

        def chat_row(title):
            screen = app.renderer.last_rendered_screen
            if screen:
                for y, cells in screen.data_buffer.items():
                    if title in "".join(cells[x].char for x in sorted(cells)):
                        return y + 1
            return None

        with patch.object(assistant.Session, "ask", autospec=True, side_effect=answer) as ask, create_pipe_input() as pipe:
            app = build_screen(session, input=pipe, output=DummyOutput())
            task = asyncio.create_task(app.run_async())
            try:
                self.assertEqual(transcript(), WELCOME)
                pipe.send_text("First question\r")
                await asyncio.wait_for(until(first_started.is_set), 2)
                pipe.send_text("unsent first-chat text\x1b")
                await asyncio.wait_for(until(lambda: chat_row("1. First question") is not None), 3)
                pipe.send_text("Second question\r")
                await asyncio.wait_for(until(lambda: "Reply to Second question" in transcript()), 2)
                second = ask.call_args.args[0]
                self.assertIsNot(second, session)
                self.assertIs(second.api, session.api)
                self.assertTrue(second.debug)
                self.assertEqual(second.history, [{"role": "user", "content": "Second question"}])

                release_first.set()
                await asyncio.wait_for(until(lambda: bool(session.history)), 2)
                self.assertNotIn("First question", transcript())
                pipe.send_text("\x1b")
                await asyncio.wait_for(until(lambda: chat_row("1. First question") is not None), 3)
                pipe.send_text("\t\r")
                await asyncio.wait_for(until(lambda: "Reply to First question" in transcript()), 2)
                self.assertNotIn("Second question", transcript())
                self.assertEqual(app.current_buffer.text, "unsent first-chat text")
                pipe.send_text("\x03")
                await asyncio.wait_for(until(lambda: not app.current_buffer.text), 2)
                pipe.send_text("/quit\r")
                await asyncio.wait_for(task, 2)
            finally:
                release_first.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_wrapped_draft_follows_output_and_scrolls_inside_the_screen(self):
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.layout.controls import BufferControl
        from prompt_toolkit.output.vt100 import Vt100_Output

        from mealie_coordinator.screen import build_screen

        rendered = io.StringIO()
        output = Vt100_Output(rendered, lambda: Size(rows=20, columns=52), enable_cpr=False)
        session = assistant.Session(Mealie())
        last_step = "Serve with the raspberry coulis."
        draft = {**BRIEF_DRAFT, "name": "Saffranspannacotta", "warnings": [], "recipeInstructions": [
            "Let the dessert cool slightly and then refrigerate overnight before continuing."
        ] * 8 + [last_step]}

        def visible():
            return [transcript.document.lines[row] for row in window.render_info.displayed_lines]

        async def until(predicate):
            while not predicate():
                await asyncio.sleep(0.01)

        def sees(text):
            return window.render_info and any(text in line for line in visible())

        with patch.object(recipe_ai, "generate_json", return_value=(draft, {})) as ai, create_pipe_input() as pipe:
            app = build_screen(session, input=pipe, output=output)
            window = next(window for window in app.layout.find_all_windows()
                          if isinstance(window.content, BufferControl) and window.content.buffer.read_only())
            transcript = window.content.buffer
            task = asyncio.create_task(app.run_async())
            try:
                source = "Saffranspannacotta\n24 portioner\n¾ dl strösocker\n1. Koka."
                pipe.send_text(f"\x1b[200~/add\n{source}\x1b[201~\r")
                await asyncio.wait_for(until(lambda: sees(last_step)), 2)
                ai.assert_called_once()
                self.assertEqual(ai.call_args.args[1], {"recipeText": source, "targetLanguage": None})
                bottom = window.vertical_scroll
                y, x = window.render_info._rowcol_to_yx[window.render_info.first_visible_line(), 0]
                pipe.send_text(f"\x1b[<64;{x + 1};{y + 1}M")
                await asyncio.wait_for(until(lambda: window.vertical_scroll < bottom), 2)
                pipe.send_text(f"\x1b[<65;{x + 1};{y + 1}M")
                await asyncio.wait_for(until(lambda: window.vertical_scroll == bottom), 2)
                pipe.send_text("\x1b[5~")
                await asyncio.wait_for(until(lambda: sees("Title: Saffranspannacotta")), 2)
                reading_position = window.vertical_scroll
                pipe.send_text("/status\r")
                await asyncio.wait_for(until(lambda: "Default translation" in transcript.text), 2)
                self.assertEqual(window.vertical_scroll, reading_position)

                pipe.send_text("unsent text\x1b")
                await asyncio.wait_for(until(lambda: "1. Recipe import" in rendered.getvalue()), 3)
                self.assertFalse(task.done())
                self.assertIsNotNone(session.paste.draft)
                pipe.send_text("\t\r")
                await asyncio.wait_for(until(lambda: app.current_buffer.text == "unsent text"), 2)
                self.assertEqual(window.vertical_scroll, reading_position)
                pipe.send_text("\x03")
                await asyncio.wait_for(until(lambda: not app.current_buffer.text), 2)
                pipe.send_text("\x1b[6~")  # Page Down
                await asyncio.wait_for(until(lambda: window.vertical_scroll > reading_position), 2)
                pipe.send_text("\x1b[1;5F")  # Ctrl+End
                await asyncio.wait_for(until(lambda: sees("Default translation")), 2)
                pipe.send_text("/quit\r")
                await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_full_screen_keeps_a_bracketed_paste_together_until_review(self):
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.layout.controls import BufferControl
        from prompt_toolkit.output import DummyOutput

        from mealie_coordinator.screen import build_screen

        session = assistant.Session(Mealie())
        source = "Soppa\n\n4 portioner\n1 citron\nKoka."

        async def wait_for_text(text, occurrences=1):
            while transcript.text.count(text) < occurrences:
                await asyncio.sleep(0.01)

        with patch.object(recipe_ai, "generate_json", return_value=({**BRIEF_DRAFT, "warnings": []}, {})) as ai, \
                patch.object(session, "ask") as ask, create_pipe_input() as pipe:
            app = build_screen(session, input=pipe, output=DummyOutput())
            transcript_window = next(window for window in app.layout.find_all_windows()
                                     if isinstance(window.content, BufferControl) and window.content.buffer.read_only())
            transcript = transcript_window.content.buffer
            task = asyncio.create_task(app.run_async())
            try:
                pipe.send_text("/add English\r")
                await asyncio.wait_for(wait_for_text("Paste the recipe text"), 2)
                app.layout.focus(transcript_window)
                pipe.send_text(f"\x1b[200~{source}\x1b[201~\r")
                await asyncio.wait_for(wait_for_text(f"Pasted recipe text\n{source}"), 2)
                ai.assert_not_called()
                self.assertEqual(session.api.writes, [])
                pipe.send_text("/done\r")
                await asyncio.wait_for(wait_for_text("Title: Lemon soup"), 2)
                ai.assert_called_once()
                self.assertEqual(ai.call_args.args[1], {"recipeText": source, "targetLanguage": "English"})
                ask.assert_not_called()
                self.assertEqual(session.api.writes, [])
                pipe.send_text("/cancel\r")
                await asyncio.wait_for(wait_for_text("Draft discarded."), 2)

                inline_source = "Saffranspannacotta\n24 portioner\n¾ dl strösocker\n1. Koka."
                ai.return_value = ({**BRIEF_DRAFT, "name": "Saffranspannacotta", "warnings": []}, {})
                pipe.send_text(f'\x1b[200~/add --swedish "{inline_source}"\x1b[201~\r')
                await asyncio.wait_for(wait_for_text("Title: Saffranspannacotta"), 2)
                self.assertEqual(ai.call_count, 2)
                self.assertEqual(ai.call_args.args[1], {"recipeText": inline_source, "targetLanguage": "Swedish"})
                ask.assert_not_called()
                self.assertEqual(session.api.writes, [])

                for index, (closing_input, title) in enumerate(
                    [("”", "Halloncoulis"), ('\x1b[200~"\x1b[201~', "Saffransdessert")], 1
                ):
                    pipe.send_text("/cancel\r")
                    await asyncio.wait_for(wait_for_text("Draft discarded.", index + 1), 2)
                    ai.return_value = ({**BRIEF_DRAFT, "name": title, "warnings": []}, {})
                    pipe.send_text(f'\x1b[200~/add --swedish "{inline_source}\x1b[201~\r')
                    await asyncio.wait_for(wait_for_text("Continue pasting", index), 2)
                    self.assertEqual(ai.call_count, index + 1)
                    app.layout.focus(transcript_window)
                    pipe.send_text(closing_input)
                    await asyncio.wait_for(wait_for_text(f"Title: {title}"), 2)
                    self.assertEqual(ai.call_count, index + 2)
                    self.assertEqual(ai.call_args.args[1], {"recipeText": inline_source, "targetLanguage": "Swedish"})
                    self.assertEqual(session.api.writes, [])

                with tempfile.TemporaryDirectory() as workdir, \
                        patch.object(recipes, "PLAN_DIR", Path(workdir)), \
                        patch.object(terminal.webbrowser, "open", return_value=True) as browser:
                    pipe.send_text("/save\r")
                    url = "https://mealie.example/g/home/r/lemon-soup"
                    await asyncio.wait_for(wait_for_text(f"/save\n\n{url}\n"), 2)
                    row = transcript.document.lines.index(url)
                    async def wait_for_link():
                        while (row, 0) not in transcript_window.render_info._rowcol_to_yx:
                            await asyncio.sleep(0.01)

                    await asyncio.wait_for(wait_for_link(), 2)
                    y, x = transcript_window.render_info._rowcol_to_yx[row, 0]
                    before_click = transcript.text
                    pipe.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
                    async def wait_for_browser():
                        while not browser.called:
                            await asyncio.sleep(0.01)

                    await asyncio.wait_for(wait_for_browser(), 2)
                    pipe.send_text("/quit\r")
                    await asyncio.wait_for(task, 2)
                    browser.assert_called_once_with(url)
                    self.assertEqual(transcript.text, before_click)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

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

        def answer(question, *, progress, run_action):
            if question == "Show me the next page":
                return run_action("browse_more", "{}", assistant.Library(session.api))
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
                patch.object(terminal, "PAGE_SIZE", 1), \
                patch.object(terminal.webbrowser, "open", side_effect=[False, True, True]) as browser, \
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
                await asyncio.wait_for(wait_for_transcript("Use /more for the next page."), 2)
                await asyncio.wait_for(wait_for_text("Carrot soup"), 2)
                self.assertNotIn("https://", transcript.text)
                row = transcript.document.lines.index("1. Carrot soup")
                y, x = transcript_window.render_info._rowcol_to_yx[row, 3]
                pipe.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
                await asyncio.wait_for(wait_for_transcript("Could not open your browser."), 2)
                ask.assert_not_called()
                pipe.send_text("Show me the next page\r")
                await asyncio.wait_for(wait_for_transcript("2. Lentil soup"), 2)
                await asyncio.wait_for(wait_for_text("No more matching recipes"), 2)
                row = transcript.document.lines.index("2. Lentil soup")
                y, x = transcript_window.render_info._rowcol_to_yx[row, 3]
                pipe.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
                async def wait_for_second_click():
                    while browser.call_count < 2:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_second_click(), 2)
                pipe.send_text("/open 2\r")
                await asyncio.wait_for(wait_for_text("Opened Lentil soup in your browser."), 2)
                self.assertEqual(browser.call_args_list, [
                    call("https://mealie.example/g/home/r/carrot-soup"),
                    call("https://mealie.example/g/home/r/lentil-soup"),
                    call("https://mealie.example/g/home/r/lentil-soup"),
                ])
                ask.assert_called_once()
                row = transcript.document.lines.index("Opened Lentil soup in your browser.")
                y, x = transcript_window.render_info._rowcol_to_yx[row, 0]
                pipe.send_text(f"What soups \x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}mare there?\r")
                await asyncio.wait_for(started.wait(), 2)
                await asyncio.wait_for(wait_for_transcript("Two soups in your library."), 2)
                self.assertEqual(ask.call_count, 2)
                self.assertEqual(ask.call_args.args, ("What soups are there?",))
                self.assertTrue(callable(ask.call_args.kwargs["progress"]))
                pipe.send_text("/quit\r")
                await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
