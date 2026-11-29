"""Cyanite similarity and playlist matching.

Suggestions stay unapproved until an operator adds a sourced following
and a confirmed submission route. The access token never leaves the request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.error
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

LIBRARY_LIST_QUERY = """
query LibraryList($first: Int!) {
  libraryTracks(first: $first) {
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

ANALYSIS_QUERY = """
query LibraryAnalysis($id: ID!) {
  libraryTrack(id: $id) {
    __typename
    ... on LibraryTrack {
      id
      title
      audioAnalysisV6 {
        __typename
        ... on AudioAnalysisV6Finished {
          result {
            bpmRangeAdjusted
            bpmPrediction { value }
            keyPrediction { value }
            timeSignature
            predominantVoiceGender
            voicePresenceProfile
            energyLevel
            emotionalProfile
            musicalEraTag
            genreTags
            subgenreTags
            moodTags
            characterTags
            movementTags
            instrumentTags
          }
        }
        ... on AudioAnalysisV6Failed {
          error { message }
        }
      }
    }
    ... on LibraryTrackNotFoundError {
      message
    }
  }
}
"""

UPLOAD_REQUEST = """
mutation FileUploadRequest {
  fileUploadRequest {
    __typename
    ... on FileUploadRequest {
      id
      uploadUrl
    }
    ... on FileUploadRequestError {
      code
      message
    }
  }
}
"""

LIBRARY_CREATE = """
mutation CreateLibraryTrack($input: LibraryTrackCreateInput!) {
  libraryTrackCreate(input: $input) {
    __typename
    ... on LibraryTrackCreateSuccess {
      createdLibraryTrack { id title }
    }
    ... on LibraryTrackCreateError {
      code
      message
    }
  }
}
"""

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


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


@dataclass
class LibraryTrackRef:
    library_id: str
    title: str
    external_id: str


@dataclass
class AnalysisReport:
    library_id: str
    title: str
    status: str
    details: dict
    notice: str = ""


class CyaniteClient:
    def __init__(self, token: str, post=None, upload=None):
        if not token.strip():
            raise CyaniteError("CYANITE_ACCESS_TOKEN is not set.")
        self.token = token.strip()
        self._post = post or self._http_post
        self._upload = upload or self._http_upload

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

    def library_tracks(self, limit: int = 50) -> list[LibraryTrackRef]:
        payload = self._post(LIBRARY_LIST_QUERY, {"first": limit})
        edges = (((payload.get("data") or {}).get("libraryTracks") or {}).get("edges")) or []
        tracks: list[LibraryTrackRef] = []
        for edge in edges:
            node = edge.get("node") or {}
            if not node.get("id"):
                continue
            tracks.append(
                LibraryTrackRef(
                    library_id=str(node["id"]),
                    title=str(node.get("title") or "Untitled"),
                    external_id=str(node.get("externalId") or ""),
                )
            )
        return tracks

    def analysis(self, library_track_id: str) -> AnalysisReport:
        payload = self._post(ANALYSIS_QUERY, {"id": library_track_id})
        node = ((payload.get("data") or {}).get("libraryTrack")) or {}
        if node.get("__typename") == "LibraryTrackNotFoundError":
            raise CyaniteError(node.get("message") or "Cyanite could not find that library track.")
        audio = node.get("audioAnalysisV6") or {}
        kind = audio.get("__typename") or ""
        if kind == "AudioAnalysisV6Failed":
            message = ((audio.get("error") or {}).get("message")) or "Cyanite analysis failed."
            return AnalysisReport(library_track_id, str(node.get("title") or ""), "failed", {}, message)
        if kind != "AudioAnalysisV6Finished":
            return AnalysisReport(
                library_track_id,
                str(node.get("title") or ""),
                "pending",
                {},
                "Cyanite has not finished this analysis yet.",
            )
        result = audio.get("result") or {}
        return AnalysisReport(
            library_track_id,
            str(node.get("title") or ""),
            "finished",
            summarize_analysis(result),
            "",
        )

    def upload_master(self, filename: str, data: bytes, *, title: str, external_id: str = "") -> LibraryTrackRef:
        if not filename.lower().endswith(".mp3"):
            raise CyaniteError("Cyanite accepts an mp3.")
        if not data:
            raise CyaniteError("The upload was empty.")
        if len(data) > MAX_UPLOAD_BYTES:
            raise CyaniteError("That file is larger than a 15-minute mp3. Cyanite stops at 15 minutes.")
        requested = self._post(UPLOAD_REQUEST, {})
        upload = ((requested.get("data") or {}).get("fileUploadRequest")) or {}
        if upload.get("__typename") == "FileUploadRequestError" or not upload.get("uploadUrl"):
            raise CyaniteError(upload.get("message") or upload.get("code") or "Cyanite did not accept the upload.")
        self._upload(str(upload["uploadUrl"]), data)
        created_input = {"uploadId": str(upload.get("id") or ""), "title": title.strip() or filename}
        if external_id.strip():
            created_input["externalId"] = external_id.strip()
        created = self._post(LIBRARY_CREATE, {"input": created_input})
        result = ((created.get("data") or {}).get("libraryTrackCreate")) or {}
        if result.get("__typename") != "LibraryTrackCreateSuccess":
            raise CyaniteError(result.get("message") or result.get("code") or "Cyanite did not create the library track.")
        track = result.get("createdLibraryTrack") or {}
        if not track.get("id"):
            raise CyaniteError("Cyanite created the track without an id.")
        return LibraryTrackRef(str(track["id"]), str(track.get("title") or title), external_id.strip())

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

    def playlist_matches(self, library_track_id: str, limit: int = 10) -> list[PlaylistFit]:
        return self._playlists(library_track_id, limit)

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
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                body = json.loads(detail)
            except json.JSONDecodeError:
                body = {}
            message = ((body.get("errors") or [{}])[0]).get("message")
            raise CyaniteError(message or "Cyanite could not be reached.") from exc
        except Exception as exc:
            raise CyaniteError("Cyanite could not be reached.") from exc
        if payload.get("errors"):
            message = payload["errors"][0].get("message") or "Cyanite rejected the request."
            raise CyaniteError(message)
        return payload

    def _http_upload(self, upload_url: str, data: bytes) -> None:
        request = urllib.request.Request(
            upload_url,
            data=data,
            headers={"Content-Type": "audio/mpeg"},
            method="PUT",
        )
        try:
            with urllib.request.urlopen(request, timeout=120):
                return
        except Exception as exc:
            raise CyaniteError("Cyanite did not accept the audio file.") from exc


def summarize_analysis(result: dict) -> dict:
    """Keep the raw result and a stable set of detail fields. Missing stays unknown."""

    def text(value) -> str:
        if value is None or value == "" or value == []:
            return ""
        if isinstance(value, list):
            return ", ".join(str(item) for item in value if item not in (None, ""))
        if isinstance(value, dict):
            parts = [f"{key} {value[key]}" for key in value if value[key] not in (None, "", [], {})]
            return ", ".join(parts)
        return str(value)

    prediction = result.get("bpmPrediction") if isinstance(result.get("bpmPrediction"), dict) else {}
    key = result.get("keyPrediction") if isinstance(result.get("keyPrediction"), dict) else {}
    fields = {
        "bpm": text(result.get("bpm")) or text(result.get("bpmRangeAdjusted")) or text(prediction.get("value")),
        "key": text(result.get("key")) or text(key.get("value")),
        "meter": text(result.get("timeSignature")),
        "vocal_gender": text(result.get("predominantVoiceGender")),
        "vocal_presence": text(result.get("voicePresenceProfile")),
        "genres": text(result.get("genreTags")),
        "subgenres": text(result.get("subgenreTags")),
        "moods": text(result.get("moodTags")),
        "character": text(result.get("characterTags")),
        "movement": text(result.get("movementTags")),
        "instruments": text(result.get("instrumentTags")),
        "energy": text(result.get("energyLevel")),
        "emotional_profile": text(result.get("emotionalProfile")),
        "era": text(result.get("musicalEra")) or text(result.get("musicalEraTag")),
    }
    return {"fields": fields, "raw": result}


def client_from_env() -> CyaniteClient:
    return CyaniteClient(os.environ.get("CYANITE_ACCESS_TOKEN", ""))


def webhook_signature_matches(secret: str, signature: str, body: bytes) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip())
