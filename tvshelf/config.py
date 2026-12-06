"""Everything that is specific to your household lives here.

Nothing in the code has a hard-coded IP, a subscription name, a tailnet hostname or a
device address. The configuration is a JSON file:

    ~/.config/tv-shelf/config.json      (preferred)
    ./config.json                        (per checkout)

and a few environment variables can override it:

    TVSHELF_CONFIG       path to the config file
    TVSHELF_DB           path to the SQLite database
    TVSHELF_HOST         address the server binds to
    TVSHELF_PORT         port the server binds to
    TVSHELF_DEVICE       the Fire TV, for ADB, e.g. 192.0.2.50:5555

Secrets are never in this file. They are read from the environment, or from an env
file (``~/.config/tv-shelf/env``, mode 0600):

    TMDB_TOKEN           a TMDB API read access token (required)
    VOYAGE_API_KEY       optional: hosted embeddings
    GEMINI_API_KEY       optional: hosted embeddings
    OPENAI_API_KEY       optional: hosted embeddings
    TRAKT_CLIENT_ID      optional: Trakt watch history
    TVSHELF_TOKEN        optional: shared secret for the capture agent
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_PATHS = [
    Path(os.environ.get("TVSHELF_CONFIG", "")) if os.environ.get("TVSHELF_CONFIG") else None,
    Path.home() / ".config" / "tv-shelf" / "config.json",
    Path.cwd() / "config.json",
]
ENV_FILE = Path.home() / ".config" / "tv-shelf" / "env"

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8765,
    "device": "",
    "regions": ["IN"],
    "languages": {"en": "English", "hi": "Hindi"},
    "subscriptions": [
        {
            "name": "Example Streaming",
            "aliases": ["example streaming"],
            "package": "com.example.streaming",
        }
    ],
    "addon": {
        "id": "org.tvshelf.addon",
        "name": "TV Shelf",
        "version": "1.0.0",
        "description": "Personal film and series recommendations, and links to your own "
                       "streaming subscriptions.",
        "logo": "",
        "background": "",
    },
    "database": "",
    "token_file": "",
}

_config: dict | None = None


def load_env() -> None:
    """Read KEY=VALUE pairs from the env file, without overriding the environment."""
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"'))


def config() -> dict:
    global _config
    if _config is not None:
        return _config
    merged = dict(DEFAULTS)
    for path in CONFIG_PATHS:
        if path and path.is_file():
            try:
                merged.update(json.loads(path.read_text(encoding="utf-8")))
            except json.JSONDecodeError as error:
                raise SystemExit(f"{path} is not valid JSON: {error}") from error
            break
    if os.environ.get("TVSHELF_HOST"):
        merged["host"] = os.environ["TVSHELF_HOST"]
    if os.environ.get("TVSHELF_PORT"):
        merged["port"] = int(os.environ["TVSHELF_PORT"])
    if os.environ.get("TVSHELF_DEVICE"):
        merged["device"] = os.environ["TVSHELF_DEVICE"]
    if os.environ.get("TVSHELF_DB"):
        merged["database"] = os.environ["TVSHELF_DB"]
    _config = merged
    return merged


def subscriptions() -> dict[str, dict]:
    """The subscriptions to track, keyed by the name shown to the household."""
    return {item["name"]: item for item in config()["subscriptions"]}


def regions() -> list[str]:
    return list(config()["regions"])


def languages() -> dict[str, str]:
    return dict(config()["languages"])


def addon() -> dict:
    return dict(config()["addon"])


def device() -> str:
    return config()["device"]


def data_dir() -> Path:
    """Where the database and the notices live."""
    configured = config().get("data_dir")
    if configured:
        return Path(configured)
    return database_path().parent


def database_path() -> Path:
    configured = config().get("database")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / "data" / "tvshelf.db"


def token() -> str:
    """The shared secret the capture agent uses to post watch events."""
    load_env()
    if os.environ.get("TVSHELF_TOKEN"):
        return os.environ["TVSHELF_TOKEN"]
    path = config().get("token_file")
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8").strip()
    return ""
