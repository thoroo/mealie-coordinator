"""Recipe selection, planning, and application."""
import argparse
import copy
import difflib
import json
import math
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from . import recipe_ai, shared_labels
from .recipe_content import recipe_content
from .recipe_search import filter_recipes
from .storage import save

PLAN_DIR = Path("coordinator-data")
DRAFT_PROMPT = """Write a practical recipe based on the user's brief. Respect the
specified ingredients, quantities, servings, and dietary preferences. Fill in
missing cooking details. Write in the requested language or the brief's language.
Return a JSON object with exactly name, description, recipeYield (text such as
'4 servings'), recipeIngredient (a list of ingredient lines with amounts), and
recipeInstructions (a list of complete cooking steps in order). The three other
values must be strings. Do not include an image, a source URL or nutrition claims."""
DRAFT_TEXT = ("name", "description", "recipeYield")
DRAFT_LISTS = ("recipeIngredient", "recipeInstructions")
CREATE_ENDPOINTS = {
    "url": "/api/recipes/create/url",
    "prompt": "/api/recipes/create/html-or-json",
    "paste": "/api/recipes/create/html-or-json",
}
UPDATE_FIELDS = {
    "translate": set(recipe_ai.RECIPE_FIELDS) | {"slug"},
    "description": {"description"},
    "ingredients": {"recipeIngredient"},
}


def nonblank(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected non-empty text")
    return value.strip()


def recipe_url(value):
    value = nonblank(value)
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or any(c.isspace() for c in value)):
        raise ValueError("Use an HTTP(S) recipe URL without embedded credentials")
    # Accessing port also validates it, when present.
    if parsed.port == 0:
        raise ValueError("Invalid recipe URL port")
    return value


def validate_draft(value, *, pasted=False):
    if not isinstance(value, dict) or set(value) != set(DRAFT_TEXT + DRAFT_LISTS):
        raise ValueError("Draft must contain name, description, yield, ingredients, and instructions")
    result = {"name": nonblank(value["name"])}
    for key in DRAFT_TEXT[1:]:
        if pasted and isinstance(value[key], str) and not value[key].strip():
            continue
        result[key] = nonblank(value[key])
    for key in DRAFT_LISTS:
        if not isinstance(value[key], list) or not value[key]:
            raise ValueError(f"{key} must be a non-empty list")
        result[key] = [nonblank(line) for line in value[key]]
    return result


def import_body(source, proposal):
    options = {"includeTags": False, "includeCategories": False}
    if source not in CREATE_ENDPOINTS:
        raise ValueError(f"Unknown recipe source: {source}")
    if source == "url":
        return {**options, "url": recipe_url(proposal)}
    schema = {"@context": "https://schema.org", "@type": "Recipe",
              **validate_draft(proposal, pasted=source == "paste")}
    schema["recipeInstructions"] = [
        {"@type": "HowToStep", "text": line} for line in schema["recipeInstructions"]
    ]
    return {**options, "data": json.dumps(schema, ensure_ascii=False)}


def select_recipes(api, selectors, every=False, *, search=None, tag=None, category=None):
    inventory = list(api.items("recipes"))
    if every:
        return inventory
    if any((search, tag, category)):
        return list(filter_recipes(inventory, search or "", tag=tag, category=category))
    lookup = {str(item[key]): item for item in inventory for key in ("id", "slug")}
    missing = [selector for selector in selectors if selector not in lookup]
    if missing:
        raise ValueError(f"Recipe not found: {', '.join(missing)}")
    selected = {lookup[selector]["id"]: lookup[selector] for selector in selectors}
    return list(selected.values())


def get_recipe(api, item):
    recipe = api.get("recipes", item["slug"])
    if recipe.get("id") != item["id"]:
        raise RuntimeError(f"Recipe ID mismatch for {item['slug']}")
    return recipe


def row_value(value):
    index, separator, text = value.partition("=")
    if not separator or not index.isascii() or not index.isdecimal() or int(index) < 1:
        raise argparse.ArgumentTypeError("Use a one-based ingredient row, for example 2=value")
    return int(index) - 1, text.strip()


def ingredient_rows(recipe, args):
    rows = copy.deepcopy(recipe.get("recipeIngredient") or [])
    for field, edits in (("text", args.set_text), ("note", args.note), ("quantity", args.quantity)):
        for index, value in edits:
            if index >= len(rows):
                raise ValueError(f"Ingredient row {index + 1} does not exist")
            row = rows[index]
            linked = any(row.get(key) for key in ("food", "unit", "referencedRecipe"))
            if field == "text":
                if linked or row.get("quantity"):
                    raise ValueError(f"Row {index + 1} is structured. Use --note or --quantity")
                line = nonblank(value)
                row.update(note=line, originalText=line)
            elif field == "quantity":
                if not linked:
                    raise ValueError(f"Row {index + 1} is free text. Use --set")
                quantity = float(value)
                if not math.isfinite(quantity) or quantity < 0 or round(quantity, 3) != quantity:
                    raise ValueError("Quantity must be nonnegative with up to three decimal places")
                row["quantity"] = quantity
            else:
                row["note"] = value
    for value in args.append:
        line = nonblank(value)
        rows.append({
            "referenceId": str(uuid4()), "note": line, "originalText": line,
            "food": None, "unit": None, "referencedRecipe": None, "quantity": 0,
        })
    return rows


def propose_translation(recipe, languages, catalog, translated_names):
    fields = recipe_ai.text_slots(recipe)
    labels = {
        key: entry["name"] for key, _, _, entry in shared_labels.shared_names(recipe)
        if key not in translated_names
    }
    source = {key: value for key, (_, value) in fields.items()}
    source.update(labels)
    translated, usage = recipe_ai.translate(
        source, languages["targetLanguage"], source_language=languages["sourceLanguage"],
    )
    recipe_ai.validate_translation(source, translated)
    changes = recipe_ai.translation_patch(recipe, fields, translated)
    translated_names.update({key: translated[key].strip() for key in labels})
    links = shared_labels.plan_links(recipe, catalog, translated_names)
    if links:
        shared_labels.validate_links(recipe, links, catalog)
    return changes, usage, links


def propose(recipe, args):
    if args.command == "description":
        if args.text is not None:
            value, usage = {"description": args.text}, None
        else:
            value, usage = recipe_ai.generate_json(recipe_ai.DESCRIPTION_PROMPT, recipe_content(recipe))
        changes = {"description": recipe_ai.validate_description(value)}
    else:
        changes, usage = {"recipeIngredient": ingredient_rows(recipe, args)}, None
    return {key: value for key, value in changes.items() if recipe.get(key) != value}, usage


def make_plan(api, args, languages=None):
    if args.command == "add":
        if args.url is not None:
            return make_add_plan(api, args.workdir, "url", recipe_url(args.url))
        proposal, usage = recipe_ai.generate_json(DRAFT_PROMPT, {
            "brief": nonblank(args.prompt), "language": args.language,
        })
        return make_add_plan(api, args.workdir, "prompt", validate_draft(proposal), usage=usage)
    plan = {"version": 1, "server": api.base, "operation": args.command, "jobs": []}
    if languages is not None:
        plan["translation"] = languages
    selection = {}
    if args.command == "translate":
        selection = {"every": args.all, "search": args.search, "tag": args.tag, "category": args.category}
    catalog = shared_labels.Catalog(api)
    translated_names = {}
    for item in select_recipes(api, args.recipes, **selection):
        recipe = get_recipe(api, item)
        print(f"Planning {recipe['name']} ({recipe['slug']})", flush=True, file=sys.stderr)
        if args.command == "translate":
            changes, usage, links = propose_translation(recipe, languages, catalog, translated_names)
        else:
            changes, usage = propose(recipe, args)
            links = []
        job = {"before": recipe, "changes": changes, "usage": usage, "status": "planned"}
        if links:
            job["sharedLinks"] = links
        plan["jobs"].append(job)
    if not plan["jobs"]:
        raise ValueError("No recipes matched")
    return save_plan(args.workdir, plan)


def make_add_plan(api, workdir, source, proposal, **details):
    job = {"source": source, "proposal": proposal, "status": "planned", **details}
    return save_plan(workdir, {"version": 1, "server": api.base, "operation": "add", "jobs": [job]})


def save_plan(workdir, plan):
    path = workdir / f"{plan['operation']}-{uuid4()}.json"
    save(path, plan)
    return path, plan


def normalized(recipe):
    """Compare recipe snapshots without values Mealie may regenerate."""
    result = copy.deepcopy(recipe)
    for key in ("dateUpdated", "updatedAt", "updated_at", "date_updated"):
        result.pop(key, None)
    for ingredient in result.get("recipeIngredient") or []:
        ingredient.pop("display", None)
        food = ingredient.get("food")
        if isinstance(food, dict):
            food.pop("recipeCount", None)
        reference = ingredient.get("referencedRecipe")
        if isinstance(reference, dict) and reference.get("id"):
            ingredient["referencedRecipe"] = {"id": reference["id"]}
    for step in result.get("recipeInstructions") or []:
        step.pop("id", None)
    for key in ("tags", "recipeCategory", "tools"):
        if isinstance(result.get(key), list):
            result[key] = sorted(result[key], key=lambda item: item.get("id", ""))
            for item in result[key]:
                item.pop("recipeCount", None)
    return result


def show(plan, *, stream=None):
    if languages := plan.get("translation"):
        source = languages["sourceLanguage"] or "auto-detect"
        print(f"Translation: {source} → {languages['targetLanguage']}", file=stream)
    for job in plan["jobs"]:
        if plan["operation"] == "add":
            print(f"Add from {job['source']} [{job['status']}]", file=stream)
            print(json.dumps(job["proposal"], ensure_ascii=False, indent=2), file=stream)
            if job.get("createdSlug"):
                print(f"Mealie slug: {job['createdSlug']}", file=stream)
            continue
        before, changes = job["before"], job["changes"]
        print(f"{before['name']} ({before['slug']}) [{job['status']}]", file=stream)
        links = job.get("sharedLinks", [])
        for link in links:
            action = f"link to existing {link['id']}" if link["id"] else "create and link"
            print(f"  {link['kind'].capitalize()} {link['source']} → {link['name']} ({action})", file=stream)
        if not changes:
            if not links:
                print("  No changes", file=stream)
            continue
        old = {key: before.get(key) for key in changes}
        new = {**old, **changes}
        # Ignore display-only values and recipe step IDs in the preview.
        old = json.dumps(normalized(old), ensure_ascii=False, indent=2, sort_keys=True)
        new = json.dumps(normalized(new), ensure_ascii=False, indent=2, sort_keys=True)
        for line in difflib.unified_diff(old.splitlines(), new.splitlines(), "before", "proposed", n=1):
            print(line, file=stream)


def patch_body(changes):
    body = copy.deepcopy(changes)
    for row in body.get("recipeIngredient", []):
        row.pop("display", None)
    return body


def verify_update(before, body, observed):
    expected = normalized({**before, **body})
    actual = normalized(observed)
    # Mealie can regenerate the slug when a recipe's title changes.
    if body.get("name", before["name"]) != before["name"]:
        expected["slug"] = actual.get("slug")
    old_steps = before.get("recipeInstructions") or []
    new_ids = [step.get("id") for step in observed.get("recipeInstructions") or []]
    if old_steps and all(step.get("id") for step in old_steps):
        if not all(new_ids) or len(set(new_ids)) != len(new_ids):
            raise RuntimeError(f"Invalid step IDs after updating {before['slug']}")
    # Appended rows may gain additional default fields from Mealie.
    previous_count = len(before.get("recipeIngredient") or [])
    wanted_rows = expected.get("recipeIngredient") or []
    actual_rows = actual.get("recipeIngredient") or []
    for index in range(previous_count, min(len(wanted_rows), len(actual_rows))):
        actual_rows[index] = {key: actual_rows[index].get(key) for key in wanted_rows[index]}
    changed = [key for key in sorted(expected.keys() | actual.keys()) if expected.get(key) != actual.get(key)]
    if changed:
        raise RuntimeError(f"Verification failed for {before['slug']}: {', '.join(changed)}")


def ingredient_fields(row):
    return (row.get("referenceId"), row.get("quantity"), (row.get("unit") or {}).get("id"),
            (row.get("food") or {}).get("id"), row.get("note") or "", row.get("originalText"))


def interpret_pasted_ingredients(api, recipe, job):
    rows = recipe["recipeIngredient"]
    inputs = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("food") or row.get("unit") or row.get("referencedRecipe"):
            continue
        text = row.get("originalText") or row.get("note")
        if isinstance(text, str) and text.strip():
            inputs.append((index, text))
    stats = job["ingredientParsing"] = {"structured": 0, "total": len(inputs)}
    if not inputs:
        return recipe
    try:
        parsed = api.call("POST", "/api/parser/ingredients", {
            "parser": "brute", "ingredients": [text for _, text in inputs],
        })
    except (OSError, RuntimeError):
        stats["warning"] = "Mealie’s ingredient parser was unavailable."
        return recipe
    if not isinstance(parsed, list) or len(parsed) != len(inputs):
        stats["warning"] = "Mealie returned an unexpected ingredient parser response."
        return recipe

    updated = copy.deepcopy(rows)
    for (index, text), item in zip(inputs, parsed):
        if not isinstance(item, dict) or item.get("input") != text:
            continue
        parsed_row = item.get("ingredient")
        if not isinstance(parsed_row, dict) or (parsed_row.get("referencedRecipe") or parsed_row.get("substitutions")):
            continue
        food, unit = parsed_row.get("food"), parsed_row.get("unit")
        quantity, note = parsed_row.get("quantity"), parsed_row.get("note")
        if (not isinstance(food, dict) or not food.get("id")
                or (unit is not None and (not isinstance(unit, dict) or not unit.get("id")))
                or type(quantity) not in (int, float) or not math.isfinite(quantity) or quantity <= 0
                or (note is not None and not isinstance(note, str))):
            continue
        updated[index].update(food=food, unit=unit, quantity=quantity, note=note or "", originalText=text)
        stats["structured"] += 1
    if not stats["structured"]:
        return recipe

    slug = recipe["slug"]
    api.call("PATCH", api.path("recipes", slug), patch_body({"recipeIngredient": updated}))
    observed = api.get("recipes", slug)
    if (observed.get("id") != recipe["id"] or observed.get("slug") != slug
            or list(map(ingredient_fields, observed.get("recipeIngredient") or []))
            != list(map(ingredient_fields, updated))):
        raise RuntimeError(f"Could not verify the interpreted ingredients on the created recipe {slug}")
    return observed


def apply(api, path, plan, execute, *, stream=None):
    if plan.get("version") != 1 or plan.get("server") != api.base:
        raise ValueError("Plan version or Mealie server does not match")
    operation = plan["operation"]
    jobs = plan["jobs"]
    catalog = shared_labels.Catalog(api)
    if any(job["status"] not in ("planned", "applied", "unchanged") for job in jobs):
        raise RuntimeError(f"A prior write needs reconciliation in Mealie: {path}")

    pending = [job for job in jobs if job["status"] == "planned"]
    for job in pending:
        if operation == "add":
            import_body(job["source"], job["proposal"])
        else:
            before, changes = job["before"], job["changes"]
            links = job.get("sharedLinks", [])
            if changes.keys() - UPDATE_FIELDS[operation]:
                raise ValueError("Unexpected fields in plan")
            if links:
                if operation != "translate":
                    raise ValueError("Unexpected shared label links in plan")
                shared_labels.validate_links(before, links, catalog)
            if normalized(get_recipe(api, before)) != normalized(before):
                raise RuntimeError(f"Recipe changed since planning: {before['slug']}. Make a fresh plan.")

    if not pending or not execute:
        show(plan, stream=stream)
        if pending:
            print("Preview only. Use --execute to write to Mealie.", file=stream)
        return
    for job in pending:
        if operation != "add":
            before, changes = job["before"], job["changes"]
            links = job.get("sharedLinks", [])
            if not changes and not links:
                job["status"] = "unchanged"
                save(path, plan)
                continue
            if normalized(get_recipe(api, before)) != normalized(before):
                raise RuntimeError(f"Recipe changed during apply: {before['slug']}. Make a fresh plan.")

        job["status"] = "writing"
        save(path, plan)
        try:
            if operation == "add":
                source = job["source"]
                result = api.call("POST", CREATE_ENDPOINTS[source], import_body(source, job["proposal"]))
                slug = nonblank(result)
                job["createdSlug"] = slug
                save(path, plan)
                observed = api.get("recipes", slug)
                job["after"] = observed
                if (observed.get("slug") != slug or not observed.get("id") or not observed.get("name")
                        or not observed.get("recipeIngredient") or not observed.get("recipeInstructions")):
                    raise RuntimeError(f"Imported recipe is incomplete: {slug}")
                if source == "paste":
                    observed = interpret_pasted_ingredients(api, observed, job)
                    job["after"] = observed
            else:
                linked_fields = {link["path"][0] for link in links}
                body = patch_body({**{field: before[field] for field in linked_fields}, **changes})
                if links:
                    shared_labels.link_entries(body, links, [catalog.resolve(link, create=True) for link in links])
                result = api.call("PATCH", api.path("recipes", before["slug"]), body)
                slug = result.get("slug") if isinstance(result, dict) and result.get("id") == before["id"] else None
                if not slug and "name" in body:
                    slug = select_recipes(api, [before["id"]])[0]["slug"]
                observed = get_recipe(api, {**before, "slug": slug or before["slug"]})
                job["after"] = observed
                verify_update(before, body, observed)
        except Exception as exc:
            job["status"] = "needs-review"
            save(path, plan)
            raise RuntimeError(f"{exc}. Check Mealie and the journal before retrying: {path}") from exc
        job["status"] = "applied"
        save(path, plan)
        print(f"Saved {observed['name']} ({observed['slug']})", file=stream)
