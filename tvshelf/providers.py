"""The subscriptions to track, and how the names map onto TMDB's provider names.

Everything here is configuration-driven: add your own services to the config file
(see ``examples/config.example.json``). Each entry needs

    name      the name shown in the interface
    aliases   the names TMDB or the provider's site may use
    package   the Android package of its TV app, used to open a title on the TV

Matching is by exact name only, deliberately: TMDB lists channel add-ons such as
"Lionsgate Play Amazon Channel", and a loose match would subscribe you to things you
do not pay for.
"""

from __future__ import annotations

from .config import subscriptions


def normalize(name: str) -> str:
    return " ".join(name.lower().replace("+", " plus").replace("-", " ").split())


def match_subscriptions(tmdb_providers: list[dict]) -> dict[str, int]:
    """Map the configured subscription names to TMDB provider ids."""
    by_name = {normalize(item["provider_name"]): item["provider_id"] for item in tmdb_providers}
    matched: dict[str, int] = {}
    for subscription, info in subscriptions().items():
        for alias in info.get("aliases", [subscription]):
            provider_id = by_name.get(normalize(alias))
            if provider_id is not None:
                matched[subscription] = provider_id
                break
    return matched


def packages() -> dict[str, str]:
    """Subscription name -> Android package, for opening a title on the TV."""
    return {name: info.get("package", "") for name, info in subscriptions().items()}
