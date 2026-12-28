"""Project recipe text for AI consumers without account or organizer IDs."""


def recipe_content(recipe):
    ingredients = []
    for row in recipe.get("recipeIngredient") or []:
        food = row.get("food") or {}
        unit = row.get("unit") or {}
        ingredients.append({
            "food": food.get("name") if isinstance(food, dict) else str(food),
            "quantity": row.get("quantity"),
            "unit": unit.get("name") if isinstance(unit, dict) else str(unit),
            "note": row.get("note"),
            "originalText": row.get("originalText"),
        })
    return {
        "title": recipe.get("name"),
        "description": recipe.get("description"),
        "ingredients": ingredients,
        "instructions": [step.get("text") for step in recipe.get("recipeInstructions") or []],
        "totalTime": recipe.get("totalTime"),
        "totalTimeSeconds": recipe.get("totalTimeSeconds"),
    }
