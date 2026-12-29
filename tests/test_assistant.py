import copy
import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mealie_coordinator import assistant, cli, config
from tests.test_coordinator import Mealie


def tool_reply(name, arguments):
    return {"choices": [{
        "finish_reason": "tool_calls",
        "message": {"content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }]},
    }]}


def answer_reply(answer):
    return {"choices": [{"finish_reason": "stop", "message": {"content": answer}}]}


class AssistantTests(unittest.TestCase):
    def test_dotenv_selected_file_configures_client_and_preserves_export(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"OPENAI_MODEL": "exported"}, clear=True):
            dotenv = Path(tmp) / "config.env"
            dotenv.write_text(
                "export MEALIE_URL='https://mealie.example' # home\n"
                "MEALIE_TOKEN=abc#literal\n"
                "OPENAI_API_KEY=dummy\n"
                "OPENAI_MODEL=dotenv\n",
                encoding="utf-8",
            )
            config.load_env(dotenv)
            api = assistant.client.Mealie()
            self.assertEqual(api.base, "https://mealie.example")
            self.assertEqual(api.token, "abc#literal")
            self.assertEqual(config.model_name(), "exported")

    def test_ask_reads_recipe_details_and_keeps_followup_context(self):
        api = Mealie()
        sent = []

        def respond(*args, **kwargs):
            sent.append(copy.deepcopy(args[4]))
            return next(replies)

        replies = iter([
            tool_reply("search_recipes", {"query": "carrot"}),
            tool_reply("get_recipe", {"recipe": "carrot-soup"}),
            answer_reply("Carrot soup uses 250 grams of carrot."),
            answer_reply("The recipe serves four."),
        ])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(assistant.client, "request", side_effect=respond):
            session = assistant.Session(api)
            self.assertIn("250 grams", session.ask("What is in my carrot soup?"))
            self.assertIn("serves four", session.ask("How many servings is that?"))

        results = [json.loads(payload["messages"][-1]["content"]) for payload in sent[1:3]]
        self.assertEqual(results[0]["total"], 1)
        self.assertEqual(results[1]["ingredients"][0]["quantity"], 250)
        self.assertEqual(sent[2]["messages"][-1]["tool_call_id"], "call_1")
        self.assertEqual(sent[3]["messages"][1]["content"], "What is in my carrot soup?")
        self.assertFalse(sent[0]["store"])
        self.assertEqual(api.writes, [])

    def test_mealie_timeout_stops_the_turn_without_another_model_call(self):
        api = Mealie()
        progress = []
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(api, "items", side_effect=RuntimeError("GET /api/recipes: timed out after 10 seconds")), \
                patch.object(assistant.client, "request", return_value=tool_reply("search_recipes", {"query": "soup"})) as model:
            session = assistant.Session(api)
            with self.assertRaisesRegex(RuntimeError, r"Could not read the Mealie library.*timed out after 10 seconds"):
                session.ask("Which soups do I have?", progress=progress.append)
        model.assert_called_once()
        self.assertEqual(model.call_args.kwargs["timeout"], assistant.CHAT_TIMEOUT)
        self.assertEqual(progress, ["Waiting for OpenAI…", "Reading your Mealie library…"])
        self.assertEqual(session.history, [])

    def test_recipe_references_use_the_connected_group_and_verified_slugs(self):
        api = Mealie()
        reply = "• Carrot soup [recipe:carrot-soup]\n• Lentil soup [recipe:lentil-soup]"
        replies = [tool_reply("search_recipes", {"query": "carrot"}), answer_reply(reply)]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(api, "call", return_value={"groupSlug": "test kitchen"}) as profile, \
                patch.object(assistant.client, "request", side_effect=replies):
            self.assertEqual(
                assistant.Session(api).ask("Which carrot soups do I have?"),
                "• Carrot soup — https://mealie.example/g/test%20kitchen/r/carrot-soup\n• Lentil soup",
            )
        profile.assert_called_once_with("GET", "/api/users/self")

    def test_recipe_reference_keeps_a_findable_slug_when_profile_is_unavailable(self):
        api = Mealie()
        library = assistant.Library(api)
        library.detail("carrot-soup")
        with patch.object(api, "call", side_effect=RuntimeError("Profile unavailable")):
            self.assertEqual(library.link_recipes("Carrot soup [recipe:carrot-soup]"), "Carrot soup (carrot-soup)")

    def test_mealie_get_reports_bounded_connection_and_read_timeouts(self):
        with patch.dict(os.environ, {"MEALIE_URL": "https://mealie.example", "MEALIE_TOKEN": "dummy"}):
            api = assistant.client.Mealie()
        for error in (urllib.error.URLError(TimeoutError()), TimeoutError()):
            with self.subTest(error=type(error).__name__), \
                    patch.object(assistant.client.urllib.request, "urlopen", side_effect=error) as open_url:
                with self.assertRaisesRegex(RuntimeError, r"GET /api/recipes: timed out after 10 seconds"):
                    list(api.items("recipes"))
                self.assertEqual(open_url.call_args.kwargs["timeout"], assistant.client.MEALIE_READ_TIMEOUT)

    def test_chat_and_one_shot_entry_points(self):
        options = {"OPENAI_API_KEY": "dummy"}
        with patch.dict(os.environ, options), patch.object(cli, "Mealie", return_value=Mealie()), \
                patch.object(assistant.client, "request", return_value=answer_reply("Two soups.")), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["ask", "How many soups?"]), 0)
            with patch("builtins.input", side_effect=["How many soups?", "/clear", "/quit"]):
                self.assertEqual(cli.main([]), 0)
        self.assertEqual(output.getvalue().count("Two soups."), 2)
        self.assertIn("Conversation cleared.", output.getvalue())

    def test_unknown_tool_cannot_write(self):
        api = Mealie()
        result = assistant.Library(api).call("delete_recipe", '{"recipe": "carrot-soup"}')
        self.assertIn("error", result)
        self.assertEqual(api.writes, [])
