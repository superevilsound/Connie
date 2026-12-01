"""Live playlist observations for Cyanite suggestions."""
import os
import re
import time
from threading import Lock
from urllib.parse import urlsplit

import httpx

from connie.discovery.contacts import EMAIL

_gate = Lock()
_next = 0.0


def lookup(playlist_id):
    global _next
    key = os.getenv("ARTIST_TOOLS_API_KEY")
    if not key:
        raise ValueError("Add ARTIST_TOOLS_API_KEY to .env to refresh playlist analytics.")
    if not re.fullmatch(r"[A-Za-z0-9]{22}", playlist_id):
        raise ValueError("This Cyanite result has no usable Spotify playlist ID.")
    with _gate:
        time.sleep(max(0, _next - time.monotonic()))
        _next = time.monotonic() + 1.1
        try:
            response = httpx.get(f"https://api.artist.tools/v2/playlists/{playlist_id}",
                                 headers={"x-api-key": key}, timeout=12)
            response.raise_for_status()
            data = response.json().get("data")
        except httpx.HTTPStatusError as exc:
            raise ValueError(f"artist.tools returned HTTP {exc.response.status_code}. Retry after checking access or quota.") from exc
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise ValueError("artist.tools could not return playlist data.") from exc
    if not isinstance(data, dict) or data.get("spotifyId") != playlist_id:
        raise ValueError("artist.tools has no matching record for this playlist.")
    return data


def form_url(value):
    if not isinstance(value, str):
        return False
    return value.startswith(("https://", "http://")) and bool(urlsplit(value).hostname)


def snapshot(data):
    tracks = data.get("tracks") or {}
    contact = data.get("contactData") or {}
    routes = []
    for service in ("submithub", "groover", "submitlink", "dailyplaylists"):
        url = contact.get(service)
        if form_url(url):
            routes.append({"title": service, "url": url, "address": "", "kind": "form"})
    email = contact.get("email")
    if isinstance(email, str) and EMAIL.fullmatch(email):
        routes.append({"title": "Curator email", "url": "", "address": email, "kind": "email"})
    return {"followers": (data.get("followers") or {}).get("total"),
            "listeners": data.get("listenerData") or {}, "last_add": tracks.get("newestDate"),
            "as_of": data.get("dataUpdatedAt"), "owner": (data.get("ownerData") or {}).get("name"),
            "routes": routes}
