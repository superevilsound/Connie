"""Cyanite similarity and playlist matching.

Suggestions stay unapproved until an operator adds a sourced following
and a confirmed submission route. The access token never leaves the request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.request
from dataclasses import dataclass

ENDPOINT = "https://api.cyanite.ai/graphql"

SIMILAR_QUERY = """
query SimilarSongs($trackId: ID!, $first: Int!) {
  advancedSearch(trackID: $trackId, target: { spotify: {} }, first: $first) {
    __typename
    ... on AdvancedSearchError {
      code
      message
    }
    ... on AdvancedSearchConnection {
      edges {
        node {
          score
          track {
            __typename
            ... on AdvancedSearchNodeSpotifyTrack {
              id
              title
            }
          }
        }
      }
    }
  }
}
"""

PLAYLIST_QUERY = """
query PlaylistFits($trackId: ID!, $first: Int!) {
  playlistMatching(first: $first, reference: { library: { trackId: $trackId } }) {
    __typename
    ... on PlaylistMatchingError {
      code
      message
    }
    ... on PlaylistMatchingConnection {
      edges {
        node {
          id
          name
          description
          url
        }
      }
    }
  }
}
"""

LIBRARY_QUERY = """
query LibraryTrack($externalId: String!) {
  libraryTracks(first: 5, filter: { externalId: $externalId }) {
    edges {
      node {
        id
        title
        externalId
      }
    }
  }
}
"""


class CyaniteError(RuntimeError):
    pass


@dataclass
class SimilarSong:
    spotify_id: str
    title: str
    score: float | None


@dataclass
class PlaylistFit:
    playlist_id: str
    name: str
    description: str
    url: str


@dataclass
class CyaniteMatches:
    library_track_id: str
    songs: list[SimilarSong]
    playlists: list[PlaylistFit]
    notice: str = ""


class CyaniteClient:
    def __init__(self, token: str, post=None):
        if not token.strip():
            raise CyaniteError("CYANITE_ACCESS_TOKEN is not set.")
        self.token = token.strip()
        self._post = post or self._http_post

    def matches_for_spotify_track(self, spotify_id: str, *, library_track_id: str = "", limit: int = 10) -> CyaniteMatches:
        library_id = library_track_id.strip() or self._library_id_for(spotify_id)
        if not library_id:
            raise CyaniteError(
                "Cyanite does not have this song in the library yet. Upload it in Cyanite, "
                "set the external id to the Spotify track id, or paste the library track id."
            )
        notice = ""
        try:
            songs = self._similar(spotify_id, limit)
        except CyaniteError as exc:
            if "not eligible" not in str(exc).lower():
                raise
            songs = []
            notice = str(exc)
        playlists = self._playlists(library_id, limit)
        return CyaniteMatches(library_track_id=library_id, songs=songs, playlists=playlists, notice=notice)

    def _library_id_for(self, spotify_id: str) -> str:
        payload = self._post(LIBRARY_QUERY, {"externalId": spotify_id})
        edges = (((payload.get("data") or {}).get("libraryTracks") or {}).get("edges")) or []
        for edge in edges:
            node = edge.get("node") or {}
            if node.get("id"):
                return str(node["id"])
        return ""

    def _similar(self, spotify_id: str, limit: int) -> list[SimilarSong]:
        payload = self._post(SIMILAR_QUERY, {"trackId": spotify_id, "first": limit})
        result = ((payload.get("data") or {}).get("advancedSearch")) or {}
        if result.get("__typename") == "AdvancedSearchError":
            raise CyaniteError(result.get("message") or result.get("code") or "Cyanite similarity search failed.")
        songs: list[SimilarSong] = []
        for edge in result.get("edges") or []:
            node = edge.get("node") or {}
            track = node.get("track") or {}
            if track.get("__typename") != "AdvancedSearchNodeSpotifyTrack":
                continue
            if not track.get("id"):
                continue
            score = node.get("score")
            songs.append(
                SimilarSong(
                    spotify_id=str(track["id"]),
                    title=str(track.get("title") or "Untitled"),
                    score=float(score) if isinstance(score, (int, float)) else None,
                )
            )
        return songs

    def _playlists(self, library_track_id: str, limit: int) -> list[PlaylistFit]:
        payload = self._post(PLAYLIST_QUERY, {"trackId": library_track_id, "first": limit})
        result = ((payload.get("data") or {}).get("playlistMatching")) or {}
        if result.get("__typename") == "PlaylistMatchingError":
            raise CyaniteError(result.get("message") or result.get("code") or "Cyanite playlist matching failed.")
        playlists: list[PlaylistFit] = []
        for edge in result.get("edges") or []:
            node = edge.get("node") or {}
            if not node.get("id") or not node.get("name"):
                continue
            playlists.append(
                PlaylistFit(
                    playlist_id=str(node["id"]),
                    name=str(node["name"]),
                    description=str(node.get("description") or ""),
                    url=str(node.get("url") or ""),
                )
            )
        return playlists

    def _http_post(self, query: str, variables: dict) -> dict:
        request = urllib.request.Request(
            ENDPOINT,
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                payload = json.loads(response.read().decode())
        except Exception as exc:
            raise CyaniteError("Cyanite could not be reached.") from exc
        if payload.get("errors"):
            message = payload["errors"][0].get("message") or "Cyanite rejected the request."
            raise CyaniteError(message)
        return payload


def client_from_env() -> CyaniteClient:
    return CyaniteClient(os.environ.get("CYANITE_ACCESS_TOKEN", ""))


def webhook_signature_matches(secret: str, signature: str, body: bytes) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip())
