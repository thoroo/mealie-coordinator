"""Match Mealie recipe summaries for chat and CLI selection."""
import re

ISO_COOK_TIME = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", re.IGNORECASE | re.ASCII)
TEXT_COOK_TIME = re.compile(
    r"(?:(\d+)\s*(?:hours?|hrs?|h|timme|timmar|tim)\s*)?"
    r"(?:(\d+)\s*(?:minutes?|mins?|m|minuter|minut)\s*)?"
    r"(?:(\d+)\s*(?:seconds?|secs?|s|sekunder|sekund|sek))?",
    re.IGNORECASE | re.ASCII,
)


def names(recipe, key):
    return [item["name"] for item in recipe.get(key) or [] if item.get("name")]


def summary(recipe):
    return {
        "slug": recipe["slug"],
        "name": recipe["name"],
        "description": (recipe.get("description") or "")[:700],
        "tags": names(recipe, "tags"),
        "categories": names(recipe, "recipeCategory"),
    }


def cook_time_seconds(recipe):
    seconds = recipe.get("performTimeSeconds")
    if type(seconds) is int and seconds >= 0:
        return seconds
    for key in ("performTime", "cookTime"):
        value = recipe.get(key)
        if not isinstance(value, str):
            continue
        value = value.strip()
        match = ISO_COOK_TIME.fullmatch(value) or TEXT_COOK_TIME.fullmatch(value)
        if match and any(match.groups()):
            hours, minutes, seconds = (int(part or 0) for part in match.groups())
            return hours * 3600 + minutes * 60 + seconds
    return None


def has_label(recipe, key, label):
    return any(label == (item.get(field) or "").casefold()
               for item in recipe.get(key) or [] for field in ("name", "slug"))


def filter_recipes(inventory, query, *, tag=None, category=None, max_cook_time=None):
    terms = query.casefold().split()
    tag = tag.strip().casefold() if tag else None
    category = category.strip().casefold() if category else None
    for recipe in inventory:
        if tag and not has_label(recipe, "tags", tag):
            continue
        if category and not has_label(recipe, "recipeCategory", category):
            continue
        if max_cook_time is not None:
            seconds = cook_time_seconds(recipe)
            if seconds is None or seconds > max_cook_time * 60:
                continue
        if terms:
            item = summary(recipe)
            text = " ".join((item["name"], item["slug"], item["description"],
                             *item["tags"], *item["categories"])).casefold()
            if not all(term in text for term in terms):
                continue
        yield recipe
