import copy
import io
import json
import os
import tempfile
import unittest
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
