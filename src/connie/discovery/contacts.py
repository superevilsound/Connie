"""Public pages that may name a curator contact.

The operator still confirms the address, the kind of route, and any fee.
A page mention is not a confirmed route.
"""

from __future__ import annotations

import re
import urllib.parse
import urllib.request

EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
HREF = re.compile(r'href="(https?://[^"]+)"', re.I)


def find_public_contacts(playlist_name: str, curator_name: str = "", fetch=None) -> list[dict]:
    query = " ".join(part for part in (playlist_name, "playlist", "submit", curator_name) if part.strip())
    page = (fetch or duckduckgo_html)(query)
    seen: set[str] = set()
    candidates: list[dict] = []
    for url in HREF.findall(page):
        if "duckduckgo.com" in url or url in seen:
            continue
        seen.add(url)
        candidates.append({"url": url, "address": "", "title": url})
        if len(candidates) >= 5:
            break
    for address in dict.fromkeys(match.group(0).lower() for match in EMAIL.finditer(page)):
        if candidates and not candidates[0]["address"]:
            candidates[0]["address"] = address
        else:
            candidates.append({"url": "", "address": address, "title": address})
    return candidates[:8]


def duckduckgo_html(query: str) -> str:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    request = urllib.request.Request(url, headers={"User-Agent": "Connie"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", "replace")
