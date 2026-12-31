import copy
import errno
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

from mealie_coordinator import cli, recipe_ai, storage

FOOD_ID="00000000-0000-4000-8000-000000000001"
RID="00000000-0000-4000-8000-000000000002"
RECIPE={"id":RID,"slug":"carrot-soup","name":"Carrot soup","description":"A soup",
        "recipeServings":4,"recipeYieldQuantity":4,"recipeYield":"4 servings","nutrition":{"calories":"100"},
        "rating":5,"image":"abc","tags":[{"id":"tag"}],"recipeCategory":[],"tools":[],
        "recipeIngredient":[{"referenceId":"ingredient-1","quantity":250,"food":{"id":FOOD_ID,"name":"Carrot"},
            "unit":{"id":"g","name":"gram"},"note":"chopped","originalText":"250 g carrots","title":""}],
        "recipeInstructions":[{"id":"step1","text":"Cook for 10 minutes.","ingredientReferences":[{"referenceId":"ingredient-1"}]}],
        "notes":[{"id":"note1","title":"Tip","text":"Serve warm."}]}
TRANS={"name":"Morotssoppa","description":"En soppa","recipeYield":"4 portioner",
       "recipeIngredient/0/note":"hackad","recipeIngredient/0/originalText":"250 g morötter",
       "recipeInstructions/0/text":"Koka i 10 minuter.","notes/0/title":"Tips","notes/0/text":"Servera varm."}


def translate_with_shared_names(values, *_args, **_kwargs):
    shared = {key: value for key, value in values.items() if key.startswith("shared/")}
    return {**TRANS, **shared}, {}


BRIEF_DRAFT = {
    "name": "Lemon soup", "description": "Lentils with lemon.", "recipeYield": "4 servings",
    "recipeIngredient": ["1 cup lentils", "1 lemon"],
    "recipeInstructions": ["Simmer the lentils.", "Add lemon juice."],
}


class Mealie:
    base = "https://mealie.example"

    def __init__(self):
        other = {**copy.deepcopy(RECIPE), "id": "second", "slug": "lentil-soup", "name": "Lentil soup"}
        self.recipes = {"carrot-soup": copy.deepcopy(RECIPE), "lentil-soup": other}
        self.catalog = {"foods": [], "organizers/tags": [], "organizers/categories": []}
        self.writes = []
        self.parser_requests = []
        self.parsed_ingredients = []
        self.fail_write = False

    def items(self, kind):
        entries = list(self.recipes.values()) if kind == "recipes" else self.catalog[kind]
        return iter(copy.deepcopy(entries))

    def get(self, kind, slug):
        assert kind == "recipes"
        return copy.deepcopy(self.recipes[slug])

    def path(self, kind, slug):
        return f"/api/{kind}/{slug}"

    def call(self, method, path, body=None):
        if method == "GET" and path == "/api/users/self":
            return {"groupSlug": "home"}
        if method == "POST" and path == "/api/parser/ingredients":
            self.parser_requests.append(copy.deepcopy(body))
            return copy.deepcopy(self.parsed_ingredients)
        self.writes.append((method, path, copy.deepcopy(body)))
        if self.fail_write:
            raise RuntimeError("Connection lost")
        if method == "POST" and path.removeprefix("/api/") in self.catalog:
            entries = self.catalog[path.removeprefix("/api/")]
            entry = {"id": f"new-{path.rsplit('/', 1)[-1]}-{len(entries)}", **body}
            entries.append(entry)
            return copy.deepcopy(entry)
        if method == "POST":
            imported = json.loads(body["data"]) if "data" in body else BRIEF_DRAFT
            self.recipes["lemon-soup"] = {
                **copy.deepcopy(imported), "slug": "lemon-soup", "id": "new-recipe",
                "recipeIngredient": [
                    {"originalText": text, "note": text, "referenceId": f"imported-{index}", "quantity": 0}
                    for index, text in enumerate(imported["recipeIngredient"])
                ],
            }
            return "lemon-soup"
        slug = path.rsplit("/", 1)[-1]
        recipe = self.recipes[slug]
        recipe.update(copy.deepcopy(body))
        for row in recipe["recipeIngredient"]:
            row["display"] = "server-generated display"
        if recipe["name"] == "Morotssoppa" and slug == "carrot-soup":
            recipe["slug"] = "morotssoppa"
            self.recipes[recipe["slug"]] = self.recipes.pop(slug)
        return copy.deepcopy(recipe)


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workdir = temp.name
        self.api = Mealie()
        if os.name == "posix":
            old_umask = os.umask(0o077)
            self.addCleanup(os.umask, old_umask)

    def run_cli(self, *args, status=0):
        with patch.object(cli, "Mealie", return_value=self.api), \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as error:
            result = cli.main(list(args))
        self.assertEqual(result, status, error.getvalue())
        return output.getvalue(), error.getvalue()

    def plan(self, *args):
        output, _ = self.run_cli(*args, "--workdir", self.workdir)
        return Path(output.split("Plan saved to ")[-1].strip())

    def test_concurrent_apply_lock_releases_after_use(self):
        directory = Path(self.workdir)
        code = (
            "from pathlib import Path\n"
            "from sys import argv\n"
            "from mealie_coordinator.storage import PlanDirectoryBusy, lock_applies\n"
            "try:\n"
            "    with lock_applies(Path(argv[1])): pass\n"
            "except PlanDirectoryBusy:\n"
            "    raise SystemExit(7)\n"
        )
        args = [sys.executable, "-c", code, str(directory)]
        with storage.lock_applies(directory):
            self.assertEqual(subprocess.run(args, timeout=5).returncode, 7)
        self.assertEqual(subprocess.run(args, timeout=5).returncode, 0)

    def test_windows_lock_uses_one_byte_and_reports_contention(self):
        directory = Path(self.workdir)
        msvcrt = Mock(LK_NBLCK=1, LK_UNLCK=2)
        with patch.object(storage.os, "name", "nt"), patch.dict(sys.modules, {"msvcrt": msvcrt}):
            with storage.lock_applies(directory):
                descriptor = msvcrt.locking.call_args.args[0]
                self.assertEqual(msvcrt.locking.call_args, call(descriptor, msvcrt.LK_NBLCK, 1))
            self.assertEqual(msvcrt.locking.call_args, call(descriptor, msvcrt.LK_UNLCK, 1))
            msvcrt.locking.side_effect = OSError(errno.EACCES, "Locking violation")
            with self.assertRaises(storage.PlanDirectoryBusy), storage.lock_applies(directory):
                self.fail("Acquired a lock held by another process")

    def test_search_and_batch_translation_preflight(self):
        output, _ = self.run_cli("list", "--search", "CARROT")
        self.assertIn("carrot-soup", output)
        self.assertNotIn("lentil-soup", output)

        with patch.object(recipe_ai, "translate", side_effect=translate_with_shared_names) as ai:
            plan = self.plan("translate", "carrot-soup", RECIPE["id"], "second", "--language", "German")
        self.assertEqual(ai.call_count, 2)
        self.assertEqual(ai.call_args.args[-1], "German")
        self.run_cli("show", str(plan))
        self.run_cli("apply", str(plan))
        self.api.recipes["lentil-soup"]["description"] = "Edited after planning"
        self.run_cli("apply", str(plan), "--execute", status=1)
        self.assertEqual(self.api.writes, [])
        self.api.recipes["lentil-soup"]["description"] = RECIPE["description"]
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(len(self.api.writes), 2)
        self.assertEqual(self.api.recipes["morotssoppa"]["id"], RECIPE["id"])

    def test_filtered_translation_relinks_shared_labels_without_editing_other_recipes(self):
        tag = {"id": "tag", "name": "Weeknight", "slug": "weeknight"}
        category = {"id": "category", "name": "Dinner", "slug": "dinner"}
        carrot = RECIPE["recipeIngredient"][0]["food"]
        morot = {"id": "translated-food", "name": "Morot"}
        self.api.catalog = {
            "foods": [carrot, morot], "organizers/tags": [tag], "organizers/categories": [category],
        }
        for recipe in self.api.recipes.values():
            recipe.update(tags=[tag], recipeCategory=[category])
        original_other = copy.deepcopy(self.api.recipes["lentil-soup"])
        selected = self.api.recipes["carrot-soup"]
        selected["recipeIngredient"][0]["referencedRecipe"] = {"id": "second", "slug": "lentil-soup"}
        original_ingredient = copy.deepcopy(selected["recipeIngredient"][0])
        model_output = {
            **TRANS, f"shared/food/{FOOD_ID}": "Morot", "shared/tag/tag": "Vardag",
            "shared/category/category": "Middag",
        }
        with patch.object(recipe_ai, "translate", return_value=(model_output, {})) as ai:
            plan = self.plan("translate", "--search", "CARROT", "--tag", "weeknight",
                             "--category", "DINNER", "--language", "Swedish")
        ai.assert_called_once()
        self.assertEqual(ai.call_args.args[0]["shared/category/category"], "Dinner")
        output, _ = self.run_cli("apply", str(plan))
        self.assertIn("Carrot soup (carrot-soup)", output)
        self.assertNotIn("Lentil soup (lentil-soup)", output)
        self.assertIn("Food Carrot → Morot (link to existing translated-food)", output)
        self.assertIn("Tag Weeknight → Vardag (create and link)", output)
        self.assertIn("Category Dinner → Middag (create and link)", output)
        self.assertEqual(self.api.writes, [])

        morot["name"] = "Renamed after planning"
        _, error = self.run_cli("apply", str(plan), "--execute", status=1)
        self.assertIn("changed since planning", error)
        self.assertEqual(self.api.writes, [])
        morot["name"] = "Morot"

        self.run_cli("apply", str(plan), "--execute")
        updated = self.api.recipes["morotssoppa"]
        self.assertEqual(updated["tags"], [self.api.catalog["organizers/tags"][1]])
        self.assertEqual(updated["recipeCategory"], [self.api.catalog["organizers/categories"][1]])
        self.assertEqual(updated["recipeIngredient"][0]["food"], morot)
        for field in ("quantity", "unit", "referenceId", "referencedRecipe"):
            self.assertEqual(updated["recipeIngredient"][0][field], original_ingredient[field])
        self.assertEqual(self.api.recipes["lentil-soup"], original_other)
        self.assertEqual([write[:2] for write in self.api.writes], [
            ("POST", "/api/organizers/tags"), ("POST", "/api/organizers/categories"),
            ("PATCH", "/api/recipes/carrot-soup"),
        ])

    def test_all_translation_reuses_new_food_across_the_batch(self):
        food_key = f"shared/food/{FOOD_ID}"

        def model(values, *_args, **_kwargs):
            translated = dict(values)
            if food_key in values:
                translated[food_key] = "Morot"
            return translated, {}

        with patch.object(recipe_ai, "translate", side_effect=model) as ai:
            plan = self.plan("translate", "--all", "--language", "Swedish")
        self.assertEqual(ai.call_count, 2)
        self.assertNotIn(food_key, ai.call_args_list[1].args[0])
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(self.api.writes[0], ("POST", "/api/foods", {"name": "Morot"}))
        self.assertEqual(len(self.api.writes), 3)
        for recipe in self.api.recipes.values():
            self.assertEqual(recipe["recipeIngredient"][0]["food"], self.api.catalog["foods"][0])
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(len(self.api.writes), 3)

    def test_description_and_ingredient_edits(self):
        plan = self.plan("description", "carrot-soup", "--text", "Ginger and carrot soup.")
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(self.api.writes[0][2], {"description": "Ginger and carrot soup."})
        plan = self.plan("ingredients", "carrot-soup", "--quantity", "1=300",
                         "--note", "1=peeled", "--append", "1 pinch of black pepper")
        self.run_cli("apply", str(plan), "--execute")
        current = self.api.recipes["carrot-soup"]
        existing, appended = current["recipeIngredient"]
        original = RECIPE["recipeIngredient"][0]
        self.assertEqual(existing["quantity"], 300)
        self.assertEqual(existing["note"], "peeled")
        for key in ("food", "unit", "referenceId"):
            self.assertEqual(existing[key], original[key])
        self.assertEqual(current["recipeInstructions"], RECIPE["recipeInstructions"])
        self.assertEqual(appended["originalText"], "1 pinch of black pepper")
        output, _ = self.run_cli("ingredients", "carrot-soup")
        self.assertIn("2\t", output)
        plan = self.plan("ingredients", "carrot-soup", "--set", "2=2 pinches of black pepper")
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(current["recipeIngredient"][1]["note"], "2 pinches of black pepper")

    def test_translation_sends_language_with_recipe_text(self):
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": '{"name": "Suppe"}'}}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(recipe_ai, "request", return_value=reply) as request:
            translated, _ = recipe_ai.translate({"name": "Soup"}, "German")
        self.assertEqual(translated, {"name": "Suppe"})
        message = request.call_args.args[4]["messages"][1]
        self.assertEqual(json.loads(message["content"]), {"targetLanguage": "German", "text": {"name": "Soup"}})

    def test_translation_default_is_loaded_from_dotenv(self):
        env_file = Path(self.workdir) / ".env"
        env_file.write_text("MEALIE_DEFAULT_TRANSLATION_LANGUAGE=French\n", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True), patch.object(recipe_ai, "translate", side_effect=translate_with_shared_names) as ai:
            path = self.plan("--env-file", str(env_file), "translate", "carrot-soup")
        ai.assert_called_once()
        self.assertEqual(ai.call_args.args[-1], "French")
        self.assertIsNone(ai.call_args.kwargs["source_language"])
        self.assertEqual(storage.read(path)["translation"], {"sourceLanguage": None, "targetLanguage": "French"})

    def test_prompt_selects_languages_once_per_batch_and_flags_take_precedence(self):
        brief = "Translate from Italian into German"
        selected = {"sourceLanguage": "Italian", "targetLanguage": "German"}
        with patch.dict(os.environ, {"MEALIE_DEFAULT_TRANSLATION_LANGUAGE": "French"}), \
                patch.object(recipe_ai, "generate_json", return_value=(selected, {})) as resolve, \
                patch.object(recipe_ai, "translate", side_effect=translate_with_shared_names) as translate:
            path = self.plan("translate", "carrot-soup", "lentil-soup", "--prompt", brief)
        resolve.assert_called_once()
        self.assertEqual(resolve.call_args.args[1], {"request": brief})
        self.assertEqual(translate.call_count, 2)
        for call in translate.call_args_list:
            self.assertEqual(call.args[-1], "German")
            self.assertEqual(call.kwargs["source_language"], "Italian")
        self.assertEqual(storage.read(path)["translation"], selected)

        with patch.object(recipe_ai, "generate_json", return_value=(selected, {})), \
                patch.object(recipe_ai, "translate", side_effect=translate_with_shared_names) as translate:
            path = self.plan("translate", "carrot-soup", "--prompt", brief, "--target-language", "French")
        self.assertEqual(translate.call_args.args[-1], "French")
        self.assertEqual(translate.call_args.kwargs["source_language"], "Italian")
        self.assertEqual(storage.read(path)["translation"], {"sourceLanguage": "Italian", "targetLanguage": "French"})

    def test_explicit_source_language_is_sent_with_translation(self):
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": '{"name": "Suppe"}'}}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}), \
                patch.object(recipe_ai, "request", return_value=reply) as request:
            recipe_ai.translate({"name": "Soup"}, "German", source_language="English")
        data = json.loads(request.call_args.args[4]["messages"][1]["content"])
        self.assertEqual(data, {"targetLanguage": "German", "sourceLanguage": "English", "text": {"name": "Soup"}})

    def test_translation_without_target_warns_before_connecting(self):
        env_file = Path(self.workdir) / ".env"
        env_file.write_text("MEALIE_DEFAULT_TRANSLATION_LANGUAGE=\n", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "Mealie") as connect, \
                patch.object(recipe_ai, "translate") as translate, redirect_stderr(io.StringIO()) as error:
            status = cli.main(["--env-file", str(env_file), "translate", "carrot-soup",
                               "--source-language", "English", "--workdir", self.workdir])
        self.assertEqual(status, 1)
        self.assertIn("WARNING: No target language specified", error.getvalue())
        connect.assert_not_called()
        translate.assert_not_called()
        self.assertEqual(list(Path(self.workdir).glob("*.json")), [])

    def test_source_only_prompt_does_not_supply_a_target(self):
        env_file = Path(self.workdir) / ".env"
        env_file.touch()
        languages = {"sourceLanguage": "English", "targetLanguage": None}
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(recipe_ai, "generate_json", return_value=(languages, {})), \
                patch.object(recipe_ai, "translate") as translate:
            _, error = self.run_cli("--env-file", str(env_file), "translate", "carrot-soup",
                                    "--prompt", "Translate from English", "--workdir", self.workdir, status=1)
        self.assertIn("WARNING: No target language specified", error)
        translate.assert_not_called()
        self.assertEqual(list(Path(self.workdir).glob("*.json")), [])

    def test_translation_rejects_changed_amounts_extra_fields_and_links(self):
        for changed in (
            {**TRANS, "recipeInstructions/0/text": "Koka i 20 minuter."},
            {**TRANS, "extra": "unexpected"},
            {**TRANS, "description": "En soppa https://example.com"},
        ):
            reply = {**changed, f"shared/food/{FOOD_ID}": "Carrot"}
            with self.subTest(changed=changed), patch.object(recipe_ai, "translate", return_value=(reply, {})):
                self.run_cli("translate", "carrot-soup", "--target-language", "Swedish", "--workdir", self.workdir, status=1)
        self.assertEqual(list(Path(self.workdir).iterdir()), [])
        self.assertEqual(self.api.writes, [])

    def test_description_rewrite_uses_recipe_text(self):
        description = "En morotssoppa som serveras varm."
        with patch.object(recipe_ai, "generate_json", return_value=({"description": description}, {})) as ai:
            plan = self.plan("description", "carrot-soup", "--rewrite")
        _, data = ai.call_args.args
        self.assertEqual(data["ingredients"][0]["food"], "Carrot")
        self.assertNotIn("id", data)
        self.run_cli("apply", str(plan), "--execute")
        self.assertEqual(self.api.writes[0][2], {"description": description})

    def test_prompt_and_url_import_contracts(self):
        with patch.object(recipe_ai, "generate_json", return_value=(BRIEF_DRAFT, {})):
            prompt_plan = self.plan("add", "--prompt", "Lemon soup for four")
        self.run_cli("apply", str(prompt_plan))
        self.assertEqual(self.api.writes, [])
        self.run_cli("apply", str(prompt_plan), "--execute")
        self.run_cli("apply", str(prompt_plan), "--execute")
        method, path, body = self.api.writes[0]
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual((method, path), ("POST", "/api/recipes/create/html-or-json"))
        schema = json.loads(body["data"])
        self.assertEqual(schema["@type"], "Recipe")
        self.assertEqual(schema["recipeInstructions"][0], {"@type": "HowToStep", "text": "Simmer the lentils."})
        self.assertFalse(body["includeTags"])

        url = "https://example.com/recipes/lemon-soup"
        url_plan = self.plan("add", "--url", url)
        self.run_cli("apply", str(url_plan), "--execute")
        self.assertEqual(self.api.writes[1], ("POST", "/api/recipes/create/url", {
            "url": url, "includeTags": False, "includeCategories": False,
        }))

    def test_uncertain_import_is_not_retried(self):
        plan = self.plan("add", "--url", "https://example.com/recipes/lemon-soup")
        self.api.fail_write = True
        self.run_cli("apply", str(plan), "--execute", status=1)
        self.assertEqual(storage.read(plan)["jobs"][0]["status"], "needs-review")
        self.api.fail_write = False
        self.run_cli("apply", str(plan), "--execute", status=1)
        self.assertEqual(len(self.api.writes), 1)
