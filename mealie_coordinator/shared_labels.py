"""Plan and apply recipe links to translated Mealie catalog entries."""

ENDPOINTS = {"food": "foods", "tag": "organizers/tags", "category": "organizers/categories"}


def locations(recipe):
    for index, row in enumerate(recipe.get("recipeIngredient") or []):
        path = ("recipeIngredient", index)
        yield "food", (*path, "food"), row.get("food")
        for sub_index, substitution in enumerate(row.get("substitutions") or []):
            yield "food", (*path, "substitutions", sub_index, "substituteFood"), substitution.get("substituteFood")
    for kind, field in (("tag", "tags"), ("category", "recipeCategory")):
        for index, label in enumerate(recipe.get(field) or []):
            yield kind, (field, index), label


def shared_names(recipe):
    for kind, path, entry in locations(recipe):
        if isinstance(entry, dict) and entry.get("id") and entry.get("name"):
            key = f"shared/{kind}/{entry['id']}"
            yield key, kind, path, entry


class Catalog:
    def __init__(self, api):
        self.api = api
        self.entries = {}

    def inventory(self, kind):
        if kind not in self.entries:
            self.entries[kind] = list(self.api.items(ENDPOINTS[kind]))
        return self.entries[kind]

    def by_name(self, kind, name):
        matches = [entry for entry in self.inventory(kind) if entry["name"].casefold() == name.casefold()]
        if len(matches) > 1:
            raise RuntimeError(f"Multiple {kind} entries match {name!r}")
        return matches[0] if matches else None

    def resolve(self, link, *, create=False):
        kind, name = link["kind"], link["name"]
        if ident := link["id"]:
            entry = next((item for item in self.inventory(kind) if item["id"] == ident), None)
            if entry is None or entry["name"] != name:
                raise RuntimeError(f"Translated {kind} {name!r} changed since planning. Make a fresh plan.")
            return entry
        entry = self.by_name(kind, name)
        if entry is None and create:
            entry = self.api.call("POST", f"/api/{ENDPOINTS[kind]}", {"name": name})
            if not isinstance(entry, dict) or not entry.get("id") or entry.get("name") != name:
                raise RuntimeError(f"Could not verify creation of {kind} {name!r}")
            self.inventory(kind).append(entry)
        return entry


def plan_links(recipe, catalog, translated_names):
    links = []
    for key, kind, path, source in shared_names(recipe):
        name = translated_names[key]
        if name.casefold() == source["name"].casefold():
            continue
        target = catalog.by_name(kind, name)
        links.append({
            "kind": kind, "path": list(path), "source": source["name"],
            "name": target["name"] if target else name, "id": target["id"] if target else None,
        })
    return links


def link_entries(draft, links, entries):
    for link, entry in zip(links, entries):
        *parents, field = link["path"]
        node = draft
        for part in parents:
            node = node[part]
        if field == "substituteFood":
            node["substituteFoodId"] = entry["id"]
            node[field] = {key: entry[key] for key in ("id", "name", "pluralName") if key in entry}
        else:
            node[field] = entry
    for field in ("tags", "recipeCategory"):
        if any(link["path"][0] == field for link in links):
            draft[field] = list({entry["id"]: entry for entry in draft[field]}.values())


def validate_links(before, links, catalog):
    sources = {path: (kind, entry["name"]) for _, kind, path, entry in shared_names(before)}
    targets = {}
    seen = set()
    for link in links:
        path = tuple(link["path"])
        if path in seen or sources.get(path) != (link["kind"], link["source"]):
            raise ValueError("Invalid shared label location in translation plan")
        seen.add(path)
        name = link["name"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Expected a translated shared label name")
        entry = catalog.resolve(link)
        if path[-1] == "substituteFood":
            targets[path] = ("id", entry["id"]) if entry else ("name", name.casefold())

    # Mealie deduplicates substitute foods per ingredient, which can discard notes.
    substitutions = set()
    for _, _, path, entry in shared_names(before):
        if path[-1] == "substituteFood":
            target = targets.get(path, ("id", entry["id"]))
            key = (path[1], target)
            if key in substitutions:
                raise ValueError("Translated substitutions would link to the same food on one ingredient")
            substitutions.add(key)
