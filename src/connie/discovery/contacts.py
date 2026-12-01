"""Public pages that may name a curator contact.

The operator still confirms the address, the kind of route, and any fee.
A page mention is not a confirmed route.
"""

from __future__ import annotations

from html.parser import HTMLParser
import re
import urllib.parse
import urllib.request

EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
class ResultLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        url = dict(attrs).get("href") or ""
        parsed = urllib.parse.urlsplit(url)
        if (parsed.hostname or "").endswith("duckduckgo.com") or parsed.path == "/l/":
            url = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
        if url.startswith(("http://", "https://")) and url not in self.links:
            self.links.append(url)


def find_public_contacts(playlist_name: str, curator_name: str = "", fetch=None) -> list[dict]:
    query = f'"{playlist_name}" {curator_name} playlist submit music curator contact'
    page = (fetch or duckduckgo_html)(query)
    links = ResultLinks()
    links.feed(page)
    candidates = [{"url": "", "address": email, "title": "Possible email", "kind": "email"}
                  for email in dict.fromkeys(EMAIL.findall(page))]
    for url in links.links[:8]:
        candidates.append({"url": url, "address": "", "title": "Review possible submission page", "kind": "form"})
    return candidates[:12]


def duckduckgo_html(query: str) -> str:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    request = urllib.request.Request(url, headers={"User-Agent": "Connie"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", "replace")
