"""Find subscription offers and open verified links on the Fire TV."""

import json
import os
import shlex
import subprocess
import threading
import urllib.request
from urllib.parse import urlsplit

from .catalogue import IPv4HTTPSHandler
from .config import device, subscriptions
from .providers import normalize

OFFERS_URL = "https://apis.justwatch.com/graphql"
def hosts() -> dict[str, set[str]]:
    """Subscription name -> the hosts a verified link is allowed to point at.

    This is the guard rail: a link is only followed when it is HTTPS, on one of these
    hosts, with no credentials and no odd port.
    """
    return {name: set(info.get("hosts", [])) for name, info in subscriptions().items()}
QUERY = """query S($country: Country!, $language: Language!, $first: Int!, $filter: TitleFilter) {
  popularTitles(country: $country, first: $first, filter: $filter) {
    edges { node {
      objectType
      content(country: $country, language: $language) { title externalIds { tmdbId } }
      offers(country: $country, platform: WEB) { monetizationType standardWebURL package { clearName } }
    } }
  }
}"""
_lock = threading.Lock()


def find_offer(response: dict, tmdb_id: int, provider: str) -> str:
    if response.get("errors"):
        raise ValueError("The streaming link provider returned an error")
    aliases = {normalize(alias) for alias in subscriptions()[provider]["aliases"]}
    for extra in subscriptions()[provider].get("extra_aliases", []):
        aliases.add(normalize(extra))
    nodes = response.get("data", {}).get("popularTitles", {}).get("edges", [])
    for edge in nodes:
        node = edge["node"]
        if node.get("objectType") != "MOVIE" or str(node["content"]["externalIds"].get("tmdbId")) != str(tmdb_id):
            continue
        for offer in node.get("offers", []):
            url = offer.get("standardWebURL") or ""
            parsed = urlsplit(url)
            if (offer.get("monetizationType") == "FLATRATE"
                    and normalize(offer["package"]["clearName"]) in aliases
                    and parsed.scheme == "https"
                    and parsed.hostname in hosts().get(provider, set())
                    and parsed.username is None and parsed.password is None
                    and parsed.port in (None, 443)):
                return url
    raise ValueError("No verified subscription link found for this movie and service")


def offer_url(tmdb_id: int, title: str, provider: str) -> str:
    if provider not in hosts():
        raise ValueError("Opening titles on this service is not supported")
    body = json.dumps({
        "query": QUERY,
        "variables": {"country": "IN", "language": "en", "first": 10, "filter": {"searchQuery": title}},
    }).encode()
    request = urllib.request.Request(
        OFFERS_URL, body, {"Content-Type": "application/json", "User-Agent": "tv-shelf"}, method="POST"
    )
    opener = urllib.request.build_opener(IPv4HTTPSHandler()) if os.environ.get("TVSHELF_IPV4") == "1" else urllib.request.build_opener()
    with opener.open(request, timeout=20) as response:
        return find_offer(json.load(response), tmdb_id, provider)


def open_title(tmdb_id: int, title: str, provider: str) -> None:
    url = offer_url(tmdb_id, title, provider)
    package = subscriptions()[provider].get("package", "")
    with _lock:
        subprocess.run(["adb", "connect", device()], capture_output=True, text=True, timeout=15)
        state = subprocess.run(["adb", "-s", device(), "get-state"], capture_output=True, text=True, timeout=15)
        if state.returncode or state.stdout.strip() != "device":
            raise ValueError("Fire TV is unavailable or has not authorised this machine")
        installed = subprocess.run(["adb", "-s", device(), "shell", "pm", "path", package], capture_output=True, text=True, timeout=15)
        if installed.returncode or not installed.stdout.startswith("package:"):
            raise ValueError(f"{provider} is not installed or the Fire TV is unavailable")
        command = f"am start -W -a android.intent.action.VIEW -d {shlex.quote(url)} {shlex.quote(package)}"
        result = subprocess.run(["adb", "-s", device(), "shell", command], capture_output=True, text=True, timeout=30)
        if result.returncode or "Status: ok" not in result.stdout:
            raise ValueError("Fire TV did not confirm opening this movie")
