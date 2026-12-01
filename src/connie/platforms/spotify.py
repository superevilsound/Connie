"""Spotify catalog identity.

The Web API returns artwork and track names. It does not return stream
counts, and another curator’s playlist is often unreadable.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

TOKEN_URL = "https://accounts.spotify.com/api/token"
API_ROOT = "https://api.spotify.com"


class SpotifyError(RuntimeError):
    pass


class SpotifyAccessError(SpotifyError):
    pass


@dataclass
class TrackIdentity:
    spotify_id: str
    name: str
    artists: str
    artwork_url: str


@dataclass
class PlaylistSearchHit:
    playlist_id: str
    name: str
    url: str
    owner: str
    follower_count: int | None


class SpotifyClient:
    def __init__(self, client_id: str, client_secret: str, *, token_post=None, get=None):
        if not client_id.strip() or not client_secret.strip():
            raise SpotifyError("Add SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET to .env.")
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self._token_post = token_post or self._http_token
        self._get = get or self._http_get
        self._token = ""

    def identity(self, spotify_id: str) -> TrackIdentity:
        payload = self._get(f"/v1/tracks/{spotify_id}")
        images = ((payload.get("album") or {}).get("images")) or []
        artwork = images[0].get("url", "") if images else ""
        artists = ", ".join(artist.get("name", "") for artist in payload.get("artists") or [] if artist.get("name"))
        return TrackIdentity(
            spotify_id=spotify_id,
            name=str(payload.get("name") or ""),
            artists=artists,
            artwork_url=artwork,
        )

    def lineup(self, playlist_id: str, track_id: str) -> str:
        path = f"/v1/playlists/{playlist_id}/tracks?fields=items(track(id)),next,total&limit=50"
        seen = 0
        total = None
        while path:
            try:
                payload = self._get(path)
            except SpotifyAccessError:
                return "not_readable"
            items = payload.get("items") or []
            seen += len(items)
            if payload.get("total") is not None:
                total = payload.get("total")
            for item in items:
                if ((item.get("track") or {}).get("id")) == track_id:
                    return "present"
            nxt = payload.get("next") or ""
            if not nxt or seen >= 200:
                break
            path = nxt
        if total is not None and seen >= total:
            return "absent"
        return "unchecked"

    def owner(self, playlist_id: str) -> tuple[str, str]:
        payload = self._get(f"/v1/playlists/{playlist_id}?fields=owner(id,display_name)")
        owner = payload.get("owner") or {}
        return str(owner.get("id") or ""), str(owner.get("display_name") or "")

    def search_playlists(self, query: str, limit: int = 5) -> list[PlaylistSearchHit]:
        text = query.strip()
        if not text:
            return []
        encoded = urllib.parse.quote(text)
        payload = self._get(f"/v1/search?q={encoded}&type=playlist&limit={limit}")
        items = ((payload.get("playlists") or {}).get("items")) or []
        hits: list[PlaylistSearchHit] = []
        for item in items:
            if not item or not item.get("id") or not item.get("name"):
                continue
            followers = item.get("followers") or {}
            count = followers.get("total")
            hits.append(
                PlaylistSearchHit(
                    playlist_id=str(item["id"]),
                    name=str(item["name"]),
                    url=str(((item.get("external_urls") or {}).get("spotify")) or ""),
                    owner=str(((item.get("owner") or {}).get("display_name")) or ""),
                    follower_count=int(count) if isinstance(count, int) else None,
                )
            )
        return hits

    def _http_token(self) -> str:
        raw = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        request = urllib.request.Request(
            TOKEN_URL,
            data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
            headers={
                "Authorization": f"Basic {raw}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode())
        except Exception as exc:
            raise SpotifyError("Spotify refused the client credentials.") from exc
        token = payload.get("access_token") or ""
        if not token:
            raise SpotifyError("Spotify did not return an access token.")
        return token

    def _http_get(self, path: str) -> dict:
        if not self._token:
            self._token = self._token_post()
        url = path if path.startswith("http") else f"{API_ROOT}{path}"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise SpotifyAccessError("Spotify will not show this playlist lineup.") from exc
            raise SpotifyError("Spotify could not be reached.") from exc
        except SpotifyError:
            raise
        except Exception as exc:
            raise SpotifyError("Spotify could not be reached.") from exc


def client_from_env() -> SpotifyClient:
    return SpotifyClient(os.environ.get("SPOTIFY_CLIENT_ID", ""), os.environ.get("SPOTIFY_CLIENT_SECRET", ""))
