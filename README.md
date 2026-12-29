# Mealie Coordinator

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

Ask follow-ups in the same session, such as “Which of those use lentils?” Press Enter to send, Alt+Enter to add a line, and Tab to complete slash commands. Use Page Up and Page Down to scroll the transcript.

Use `/search soup` to find recipes with just your Mealie credentials. Search checks names, slugs, descriptions, tags, and categories and displays up to 15 matches. Click a recipe title in full-screen chat to open it. Plain chat shows linked titles on terminals that support hyperlinks. Type `/open 3` to open the third recipe from the latest search in your browser.

| Command | Action |
| --- | --- |
| `/search QUERY` | Find matching recipes and display linked titles |
| `/open NUMBER` | Open a result from the latest search in your browser |
| `/status` | Show the Mealie host and translation default |
| `/review PATH` | Preview a saved plan |
| `/clear` | Reset the conversation |
| `/help` | List commands |
| `/quit` | Exit the session |

Natural-language chat reads recipe summaries and details from Mealie and sends relevant results to OpenAI. Recipe changes use the plan and apply commands below. [OpenAI function calling guide](https://developers.openai.com/api/docs/guides/function-calling)

## Recipes

Find a slug or UUID with `python3 -m mealie_coordinator list --search soup`. Translation detects the source language by default. To use English as your default target, set `MEALIE_DEFAULT_TRANSLATION_LANGUAGE=English` in `.env`. If the target is missing, the CLI warns and exits without creating a plan. Explicit arguments take precedence over languages in a prompt, which take precedence over the configured default. A prompt sets languages for the whole plan. Translation preserves quantities, units, and shared food links. Use `--all` to select the entire visible collection.

```bash
python3 -m mealie_coordinator translate carrot-soup
python3 -m mealie_coordinator translate carrot-soup lentil-stew --target-language English
python3 -m mealie_coordinator translate carrot-soup --source-language auto --language English
python3 -m mealie_coordinator translate carrot-soup --prompt 'Translate into English'
```

`--language` is an alias for `--target-language`. Use `--source-language auto` to explicitly request source detection.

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
