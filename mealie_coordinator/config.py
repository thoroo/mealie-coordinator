"""Load Mealie Coordinator settings from a local dotenv file."""
import os
import re
import shlex
from pathlib import Path

TRANSLATION_LANGUAGE_KEY = "MEALIE_DEFAULT_TRANSLATION_LANGUAGE"
KEYS = {"MEALIE_URL", "MEALIE_TOKEN", "OPENAI_API_KEY", "OPENAI_MODEL", TRANSLATION_LANGUAGE_KEY}
ASSIGNMENT = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")


def load_env(path=None):
    """Load a dotenv file. Variables already set by the shell take precedence."""
    source = Path(".env") if path is None else Path(path)
    try:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        if path is None:
            return
        raise

    values = {}
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError(f"{source}:{number}: expected NAME=value")
        key, value = match.groups()
        if key not in KEYS:
            continue
        if value.startswith(("'", '"')):
            try:
                parts = shlex.split(value, comments=True, posix=True)
                if len(parts) != 1:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{source}:{number}: invalid quoted value for {key}") from None
            value = parts[0]
        elif value.startswith("#"):
            value = ""
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key] = value
    for key, value in values.items():
        os.environ.setdefault(key, value)


def model_name():
    return os.environ.get("OPENAI_MODEL", "").strip() or "gpt-6.1-terra"


def default_translation_language():
    return os.environ.get(TRANSLATION_LANGUAGE_KEY, "").strip()
