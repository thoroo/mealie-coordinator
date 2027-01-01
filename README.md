# Mealie Coordinator

[![CI](https://github.com/thoroo/mealie-coordinator/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/thoroo/mealie-coordinator/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://github.com/thoroo/mealie-coordinator/blob/main/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

> **Work in progress.** Mealie Coordinator is still under active development.

Ask questions about your connected Mealie collection, or create a reviewable plan to translate, edit, or add recipes.

## Setup

Use Git and Python 3.10 or later.

```bash
git clone https://github.com/thoroo/mealie-coordinator.git
cd mealie-coordinator
```

### Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
chmod 600 .env
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item .env.example .env
```

On Windows, keep the project and any plan files in a folder your account controls.

### Configure and run

Set `MEALIE_URL` to the server's base URL without the `/api` suffix. Create `MEALIE_TOKEN` under **User Settings → API Tokens** in Mealie. For natural-language chat, translation, AI description rewrites, and prompt-based drafts, set `OPENAI_API_KEY` and an `OPENAI_MODEL` available to your API account that supports function calling and JSON mode.

The CLI reads `.env` from the directory where you run it. Set `--env-file /path/to/settings.env` before a subcommand to choose another file. Exported shell variables take precedence. Values can be quoted, and variable references are treated literally.

Start the CLI with `mealie-coordinator` inside the activated virtual environment on Linux. On Windows, run `.\.venv\Scripts\mealie-coordinator.exe` from PowerShell or Windows Terminal.

## Ask about your recipes

Run the CLI without a subcommand to open the full-screen chat, or use `ask` for one question. Use `chat --plain` for a line-by-line prompt. The CLI also uses the plain prompt when piped or when the terminal dependency is unavailable. On Linux, launch with `.venv/bin/python -m mealie_coordinator` to use the project's installed dependencies without activating the virtual environment.

```bash
python3 -m mealie_coordinator
python3 -m mealie_coordinator ask "What soups are in my collection?"
```

Ask follow-ups in the same session, such as “Which of those use lentils?” Press Enter to send, Alt+Enter to add a line, and Tab to complete slash commands. The transcript follows new replies while you’re at the bottom. Scroll inside the transcript with the mouse wheel or Page Up and Page Down. Use Ctrl+Home and Ctrl+End to jump to either end.

The intro screen starts a new conversation when you submit a message or command. Press Esc to return to the intro and start another chat, or select an earlier chat by clicking it or pressing Tab and Enter. Each chat keeps its own transcript, recipe draft, and unsent message while the app stays open. Use `/quit` or Ctrl+D to exit.

Use `/search soup` to find recipes with just your Mealie credentials. Search checks names, slugs, descriptions, tags, and categories. Add filters with `/search soup --tag "Weeknight Meals" --category Dinner --max-cook-time 30`, or leave out `soup` to filter the whole library. Tag and category filters match names or slugs without regard to case. The cook-time limit is inclusive and measured in minutes. Recipes need a readable cook time to match this filter.

Search displays up to 15 recipes per page. Use `/more` to continue the same search. Click a recipe title in full-screen chat or use the hyperlink in terminals that support them. Type `/open 16` to open result 16 after displaying its page. Numbers stay valid across pages of the latest search.

With an OpenAI key configured, you can also ask “Show me soups tagged Weeknight Meals that take at most 30 minutes to cook.” Chat can check a sample of recipe titles and the collection’s tag and category names to choose search terms in the collection’s language. For example, an English search can match Swedish titles such as “Morotssoppa.” An explicit tag still needs a matching label in Mealie. Then ask “Show me the next page” or “Open result 16,” or use the equivalent slash commands on the same results.

| Command | Action |
| --- | --- |
| `/search [QUERY] [--tag TAG] [--category CATEGORY] [--max-cook-time MINUTES]` | Find recipes by text, filters, or both |
| `/more` | Show the next page of the latest search |
| `/open NUMBER` | Open a result from the latest search in your browser |
| `/add [LANGUAGE]` | Paste a recipe and open an editable draft |
| `/status` | Show the Mealie host and translation default |
| `/review PATH` | Preview a saved plan |
| `/clear` | Reset the conversation |
| `/help` | List commands |
| `/quit` | Exit the session |

Natural-language chat reads recipe summaries and details from Mealie and sends relevant results to OpenAI. Recipe changes use the plan and apply commands below. [OpenAI function calling guide](https://developers.openai.com/api/docs/guides/function-calling)

## Recipes

Find a slug or UUID with `python3 -m mealie_coordinator list --search soup`. Select explicit recipes, use `--all` for the visible collection, or combine `--search`, `--tag`, and `--category` to select recipes that match every supplied filter. Filters work like chat search. Tags and categories match names or slugs without regard to case.

```bash
python3 -m mealie_coordinator translate carrot-soup
python3 -m mealie_coordinator translate carrot-soup lentil-stew --target-language English
python3 -m mealie_coordinator translate carrot-soup --source-language auto --language English
python3 -m mealie_coordinator translate carrot-soup --prompt 'Translate into English'
python3 -m mealie_coordinator translate --all --target-language Swedish
python3 -m mealie_coordinator translate --search soup --tag Weeknight --category Dinner --target-language Swedish
```

Translation detects the source language by default. Use `--source-language auto` to explicitly request source detection. `--language` is an alias for `--target-language`. Set `MEALIE_DEFAULT_TRANSLATION_LANGUAGE=English` in `.env` to supply a default. Explicit arguments take precedence over languages in a prompt, which take precedence over the configured default. A prompt sets languages for the whole plan. If the target is missing, the CLI warns and exits without creating a plan.

The preview lists the selected recipes, their proposed text changes, and how translated foods, tags, and categories will be linked. Applying the plan reuses matching catalog entries or creates them, then updates the selected recipes' links. The original shared entries stay available to other recipes. Quantities, units, and linked recipe IDs are preserved. Mealie may change a recipe's URL slug when its title changes.

```bash
python3 -m mealie_coordinator description carrot-soup --text 'A creamy carrot soup with ginger.'
python3 -m mealie_coordinator description carrot-soup lentil-stew --rewrite
```

`--rewrite` drafts a description from each recipe's ingredients and instructions. Display ingredient row numbers before editing. `--set` replaces a free-text line, `--note` edits a note, `--quantity` edits a structured amount in its current unit, and `--append` adds a free-text line. You can combine ingredient edits in one plan.

```bash
python3 -m mealie_coordinator ingredients carrot-soup
python3 -m mealie_coordinator ingredients carrot-soup --quantity '1=300' --note '1=peeled'
python3 -m mealie_coordinator ingredients carrot-soup --append '1 pinch of black pepper'
```

## Add a recipe

In chat, enter `/add` to keep the recipe in its original language, or enter a target language such as `/add Swedish`. Paste the multiline recipe text, including text copied from an image, and press Enter to collect it. Full-screen chat shows the collected text in the transcript. Enter `/done` on its own to send it to OpenAI and generate the draft.

Review the draft and its notes about unclear amounts or missing steps. Use `/source` to see the original text again. Correct a title, description, or yield with `/edit title TEXT`, `/edit description TEXT`, or `/edit servings TEXT`. To replace a list, enter `/edit ingredients` or `/edit steps`, paste one item per line, then enter `/done` on its own. Use `/draft` to show the current version.

Enter `/save` to confirm and import the draft into Mealie. The recipe needs a title, at least one ingredient, and at least one step. The app uses Mealie's ingredient parser to fill in quantities and link matching foods and units from your group. Unmatched lines stay as text. [Mealie ingredient parser guide](https://mealie.io/contributors/guides/ingredient-parser/)

Use `/cancel` to discard the current paste or draft.

URL imports use Mealie's native recipe scraper. The URL plan shows the source, and Mealie fetches and parses it during apply. A text brief generates a recipe draft for review before import. Review the quantities and cooking steps before applying a draft. [Mealie API reference](https://demo.mealie.io/docs)

```bash
python3 -m mealie_coordinator add --url 'https://example.com/recipes/lentil-soup'
python3 -m mealie_coordinator add --prompt 'A 25-minute red lentil soup for four with lemon and spinach' --language English
```

## Review and apply

Planning prints the proposal and saves a private JSON file under `coordinator-data/` by default. Use `--workdir` to choose another directory. Replace `PLAN.json` below with the path printed by the planning command.

```bash
python3 -m mealie_coordinator show PLAN.json
python3 -m mealie_coordinator apply PLAN.json
python3 -m mealie_coordinator apply PLAN.json --execute
```

`show` works offline. `apply` checks the current state of every recipe in the batch before writing. If a recipe changed after planning, make a fresh plan. Writes run one recipe at a time and are journaled in the plan file. A later failure can leave earlier recipes saved. If a write needs review, check the journal and the live recipe in Mealie before making a new plan. Keep the plan files private. They contain recipe snapshots and results.
