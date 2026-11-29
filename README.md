# Connie

Connie is the local promotion desk for Super Evil. It helps the label find legitimate playlist audiences for a roster track, write a separate note for each curator, and see whether real listens are moving toward one million.

Phase 1 is a pilot for Elzera and one focus track from String Garden. Mail stays on this machine. The simulator does not connect to Gmail or Microsoft. Bot playlists, stream farms, and paid guarantees of plays or placements are refused and never count toward the goal.

The operator UI binds to `127.0.0.1` only.

## Setup

Python 3.11 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
connie init-db
connie seed
connie serve
```

Open http://127.0.0.1:8000.

`connie seed` creates Elzera, the String Garden release, and Spotify track `6n3DnARRFaXveC5nY7cpkh`. Comparisons, playlists, and the voice guide are entered in the desk. Connie does not invent them.

In another terminal:

```bash
connie worker --once
```

The Outreach screen can also run the simulator. Live sending stays off until a later phase connects the label mailbox.

Set `CONNIE_OLLAMA_MODEL` only after checking this Mac’s chip and memory. Without it, Connie drafts from the approved voice guide and the verified facts for that playlist.

Cyanite can suggest similar songs and playlist fits. Create an integration at [app.cyanite.ai/integrations](https://app.cyanite.ai/integrations), put the access token in `.env` as `CYANITE_ACCESS_TOKEN`, and upload the master with its Spotify track id as the external id. On the track page, Connie asks Cyanite and files the results as pending comparisons and unsendsable playlist leads. A playlist whose description offers guaranteed or artificial plays is marked illegitimate.

Spotify’s Web API supplies artwork and can try a known playlist lineup. It does not supply stream counts. Put `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `.env`. Listening figures and momentum still come from a Spotify for Artists CSV import.

## Screens

- **Promotions** — one card per Spotify campaign, with lifetime listens, 28-day pace against the required pace, confirmed playlists, and pitches waiting on a reply. Artist notes and the voice guide stay on the same page.
- **Track** — the promotion room: momentum, the playlists it is on, pitches and replies, Cyanite targets, and a Spotify artwork refresh.
- **Discovery** — goal playlists and imported leads, with the match, source, check date, route, and rank reason. Stale, blocked, unknown, form-only, and illegitimate routes stay visible and out of the queue.
- **Outreach** — one draft per playlist, policy approval, pause, simulated sends, replies, and roster-wide opt-out.
- **Reporting** — confirm an add before any stream number exists, import a CSV, and export one artist’s report.

Playlist lead CSV columns: `platform`, `canonical_id`, `name`, `owner`, `source_url`, `checked_at`, `activity_score`, `legitimacy`, `illegitimate_reason`, `route_status`, `route_kind`, `route_address`, `curator_name`, `curator_email`, `curator_relationship`, `accepts_followups`, `is_goal`, `matching_tracks`.

Metric CSV columns: `platform`, `track_key`, `playlist_key`, `metric`, `value`, `interval_start`, `interval_end`, `as_of`, `source`, `trusted`. A blank value stays unknown. The same track, playlist, metric, and interval replaces that window. Overlapping windows are kept separately. Figures tied to a bot playlist or a guaranteed-play source are stored and excluded from the million-listen progress.

Proposed send policy, editable per campaign: 5 new emails per business day across the label, one follow-up after 7 business days, and an immediate pause.

## What stays off this machine’s git history

The database, audio masters, mailbox tokens, and exports are gitignored. Do not commit them. The GitHub repository is for the application only.

## Tests

```bash
pytest
```
