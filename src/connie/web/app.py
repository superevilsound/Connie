from __future__ import annotations

import json
import os
from datetime import date
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from connie.config import database_url
from connie.discovery.cyanite import CyaniteError, client_from_env, webhook_signature_matches
from connie.platforms.spotify import SpotifyError
from connie.platforms.spotify import client_from_env as spotify_client_from_env
from pathlib import Path

from connie.db.models import Artist, Campaign, Playlist, Track
from connie.db.session import create_schema, make_engine, make_session_factory
from connie.drafts.base import OllamaDrafter, TemplateDrafter
from connie.imports.csv_import import parse_date, parse_optional_int
from connie.mail.simulator import SimulatedMailbox
from connie.services import operations as ops, submissions
from connie.db.models import ManualSubmission
from connie.worker.loop import run_available

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))
TEMPLATES.env.filters["pretty"] = lambda value: "—" if value is None else value


def create_app(url: str | None = None) -> FastAPI:
    chosen = url or database_url()
    if chosen.startswith("sqlite:///"):
        Path(chosen.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(chosen)
    create_schema(engine)
    factory = make_session_factory(engine)
    migrated = factory()
    try:
        ops.migrate_playlist_selection(migrated)
        migrated.commit()
    except Exception:
        migrated.rollback()
        raise
    finally:
        migrated.close()
    app = FastAPI(title="Connie", docs_url=None, redoc_url=None)
    app.state.session_factory = factory
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    def session_dep():
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def go(path: str, notice: str) -> RedirectResponse:
        joiner = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{joiner}notice={quote(notice)}", status_code=303)

    def playlist_home(track_id: int, notice: str, session: Session, playlist_id: int | None = None) -> RedirectResponse:
        campaign = ops.open_campaign(session, track_id, "spotify")
        if campaign is not None and playlist_id is not None:
            return go(f"/campaigns/{campaign.id}/playlists/{playlist_id}", notice)
        if campaign is not None:
            return go(f"/campaigns/{campaign.id}/playlists", notice)
        return go(f"/tracks/{track_id}", notice)

    @app.post("/webhooks/cyanite")
    async def cyanite_webhook(request: Request):
        body = await request.body()
        try:
            event = json.loads(body.decode() or "{}")
        except json.JSONDecodeError:
            return Response(status_code=422)
        if not isinstance(event, dict):
            return Response(status_code=422)
        if event.get("type") == "TEST":
            return Response(status_code=200)
        secret = os.environ.get("CYANITE_WEBHOOK_SECRET", "")
        signature = request.headers.get("signature", "")
        if not webhook_signature_matches(secret, signature, body):
            return Response(status_code=400)
        resource = event.get("resource") or {}
        library_id = str(resource.get("id") or "") if isinstance(resource, dict) else ""
        if library_id:
            session = factory()
            try:
                ops.note_cyanite_library_event(session, library_id)
                session.commit()
            except Exception:
                session.rollback()
            finally:
                session.close()
        return Response(status_code=200)

    @app.get("/", response_class=HTMLResponse)
    def roster(
        request: Request,
        notice: str = "",
        q: str = "",
        status: str = "active",
        session: Session = Depends(session_dep),
    ):
        chosen_status = status if status in {"active", "paused", "archived"} else "active"
        if os.getenv("CYANITE_ACCESS_TOKEN") and ops.cyanite_sync_due(session):
            try:
                synced = ops.sync_cyanite_library(session, client_from_env())
                notice = f"{synced} {notice}".strip()
            except CyaniteError:
                pass
        artists = ops.load_roster(session)
        for artist in artists:
            for release in artist.releases:
                for track in release.tracks:
                    track.open_campaign = ops.open_campaign(session, track.id, "spotify")
        return TEMPLATES.TemplateResponse(
            request,
            "roster.html",
            {
                "artists": artists,
                "promotions": ops.promotion_cards(session, date.today(), status=chosen_status, query=q),
                "notice": notice,
                "query": q,
                "status_filter": chosen_status,
            },
        )

    @app.get("/library", response_class=HTMLResponse)
    def library(request: Request, notice: str = "", session: Session = Depends(session_dep)):
        return TEMPLATES.TemplateResponse(
            request,
            "library.html",
            {
                "artists": ops.load_roster(session),
                "focus_tracks": ops.cyanite_focus_tracks(session),
                "notice": notice,
            },
        )

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, notice: str = "", session: Session = Depends(session_dep)):
        return TEMPLATES.TemplateResponse(
            request,
            "settings.html",
            {"voice": ops.current_voice(session), "notice": notice},
        )

    @app.post("/roster/artists/{artist_id}")
    def save_artist(
        artist_id: int,
        voice_notes: str = Form(""),
        audience_notes: str = Form(""),
        aliases: str = Form(""),
        genres: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        ops.update_artist_notes(
            session,
            artist_id,
            voice_notes=voice_notes,
            audience_notes=audience_notes,
            aliases=aliases,
            genres=genres,
        )
        return go("/library", "Artist notes saved.")

    @app.post("/roster/voice")
    def save_voice(
        tone: str = Form(""),
        guidance: str = Form(""),
        phrases_to_avoid: str = Form(""),
        approved_by: str = Form("operator"),
        session: Session = Depends(session_dep),
    ):
        guide = ops.save_voice_guide(
            session,
            tone=tone,
            guidance=guidance,
            phrases_to_avoid=phrases_to_avoid,
            approved_by=approved_by,
        )
        return go("/settings", f"Voice guide v{guide.version} approved.")

    @app.post("/roster/examples")
    def save_example(
        subject: str = Form(""),
        body: str = Form(""),
        note: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            ops.add_example(session, subject=subject, body=body, note=note)
        except ValueError as exc:
            return go("/settings", str(exc))
        return go("/settings", "Example kept with the current voice guide.")

    @app.post("/roster/comparisons")
    def save_comparison(
        track_id: int = Form(...),
        kind: str = Form(...),
        reference_artist: str = Form(""),
        reference_track: str = Form(""),
        link: str = Form(""),
        following_source: str = Form(""),
        following_figure: str = Form(""),
        following_as_of: str = Form(""),
        evidence: str = Form(""),
        playlists_note: str = Form(""),
        approved_by: str = Form("operator"),
        fit_score: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            ops.add_comparison(
                session,
                track_id=track_id,
                kind=kind,
                reference_artist=reference_artist,
                reference_track=reference_track,
                link=link,
                following_source=following_source,
                following_figure=parse_optional_int(following_figure),
                following_as_of=parse_date(following_as_of),
                evidence=evidence,
                playlists_note=playlists_note,
                approved_by=approved_by,
                fit_score=float(fit_score) if fit_score.strip() else None,
            )
        except ValueError as exc:
            return go("/library", str(exc))
        return go("/library", "Comparison recorded.")

    @app.get("/tracks/{track_id}", response_class=HTMLResponse)
    def track_dashboard(
        track_id: int,
        request: Request,
        notice: str = "",
        sort: str = "followers",
        source: str = "",
        legitimacy: str = "",
        fee: str = "",
        contact: str = "",
        session: Session = Depends(session_dep),
    ):
        board = ops.dashboard_for_track(session, track_id, date.today())
        targets = ops.identified_playlists(
            session,
            board["track"],
            sort=sort if sort in {"followers", "listeners", "activity", "contact"} else "followers",
            source="cyanite",
            legitimacy=legitimacy,
            fee=fee,
            contact=contact,
        )
        open_campaign = ops.open_campaign(session, track_id, "spotify")
        chosen = {lead.playlist_id: lead for lead in (open_campaign.leads if open_campaign is not None else [])}
        for row in targets:
            lead = chosen.get(row["playlist"].id)
            row["selected"] = bool(lead and lead.selected)
            row["submitted"] = lead and session.get(ManualSubmission, lead.id)
        return TEMPLATES.TemplateResponse(
            request,
            "track.html",
            {
                "notice": notice,
                "today": date.today(),
                "targets": targets,
                "playlist_sort": sort,
                "playlist_source": source,
                "playlist_legitimacy": legitimacy,
                "playlist_fee": fee,
                "playlist_contact": contact,
                "open_campaign": open_campaign,
                **board,
            },
        )

    @app.post("/cyanite/sync")
    def cyanite_sync(session: Session = Depends(session_dep)):
        try:
            notice = ops.sync_cyanite_library(session, client_from_env())
        except CyaniteError as exc:
            return go("/library", str(exc))
        return go("/library", notice)

    @app.post("/cyanite/upload")
    async def cyanite_upload(
        upload: UploadFile = File(...),
        title: str = Form(""),
        external_id: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        data = await upload.read()
        try:
            notice = ops.upload_focus_track(
                session,
                client_from_env(),
                filename=upload.filename or "track.mp3",
                data=data,
                title=title,
                external_id=external_id,
            )
        except CyaniteError as exc:
            return go("/library", str(exc))
        return go("/library", notice)

    @app.post("/tracks/{track_id}/cyanite")
    def cyanite_matches(
        track_id: int,
        library_track_id: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            if library_track_id.strip():
                track = session.get(Track, track_id)
                if track is not None:
                    ops._remember_cyanite_id(session, track.id, library_track_id.strip())
                    track.is_focus = True
            notice = ops.pull_cyanite_analysis(session, track_id, client_from_env())
            if os.getenv("ARTIST_TOOLS_API_KEY"):
                for row in ops.identified_playlists(session, session.get(Track, track_id), source="cyanite"):
                    try:
                        submissions.refresh(session, row["playlist"])
                    except ValueError as exc:
                        notice += f" Analytics refresh incomplete: {exc}"
                        break
        except (CyaniteError, ValueError) as exc:
            return go(f"/tracks/{track_id}", str(exc))
        return go(f"/tracks/{track_id}", notice)

    @app.post("/tracks/{track_id}/playlists/{playlist_id}/select")
    def select_playlist(
        track_id: int,
        playlist_id: int,
        selected: str = Form("yes"),
        session: Session = Depends(session_dep),
    ):
        try:
            campaign = ops.open_campaign(session, track_id, "spotify")
            if campaign is None:
                raise ValueError("Open a promotion before selecting playlists.")
            notice = ops.set_playlist_selected(session, campaign.id, playlist_id, selected == "yes")
        except ValueError as exc:
            return playlist_home(track_id, str(exc), session)
        return go(f"/campaigns/{campaign.id}/playlists", notice)

    @app.post("/tracks/{track_id}/playlists/{playlist_id}/contact")
    def find_contact(track_id: int, playlist_id: int, session: Session = Depends(session_dep)):
        try:
            notice = ops.search_playlist_contact(session, playlist_id)
        except ValueError as exc:
            return playlist_home(track_id, str(exc), session, playlist_id)
        return playlist_home(track_id, notice, session, playlist_id)

    @app.post("/tracks/{track_id}/playlists/{playlist_id}/confirm")
    def confirm_contact(
        track_id: int,
        playlist_id: int,
        address: str = Form(""),
        kind: str = Form("email"),
        fee: str = Form("unknown"),
        curator_name: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            notice = ops.confirm_playlist_contact(
                session,
                playlist_id,
                address=address,
                kind=kind,
                fee=fee,
                curator_name=curator_name,
            )
        except ValueError as exc:
            return playlist_home(track_id, str(exc), session, playlist_id)
        return playlist_home(track_id, notice, session, playlist_id)

    @app.post("/tracks/{track_id}/launch")
    def launch_campaign(
        track_id: int,
        name: str = Form(""),
        target_date: str = Form(""),
        baseline_listens: str = Form(""),
        tracked_spend_cents: str = Form("0"),
        session: Session = Depends(session_dep),
    ):
        try:
            campaign = ops.launch_selected_campaign(
                session,
                track_id,
                name=name,
                target_date=parse_date(target_date),
                baseline_listens=parse_optional_int(baseline_listens),
                tracked_spend_cents=parse_optional_int(tracked_spend_cents) or 0,
            )
        except ValueError as exc:
            return playlist_home(track_id, str(exc), session)
        session.flush()
        return go(f"/campaigns/{campaign.id}/playlists", "Campaign opened for the selected playlists.")

    @app.post("/tracks/{track_id}/spotify")
    def spotify_refresh(track_id: int, session: Session = Depends(session_dep)):
        try:
            notice = ops.refresh_spotify_track(session, track_id, spotify_client_from_env(), date.today())
        except (SpotifyError, ValueError) as exc:
            return go(f"/tracks/{track_id}", str(exc))
        return go(f"/tracks/{track_id}", notice)

    @app.post("/tracks/{track_id}/campaigns")
    def start_campaign(
        track_id: int,
        platform: str = Form("spotify"),
        name: str = Form(""),
        target_date: str = Form(""),
        baseline_listens: str = Form(""),
        tracked_spend_cents: str = Form("0"),
        session: Session = Depends(session_dep),
    ):
        campaign = ops.create_campaign(
            session,
            track_id=track_id,
            platform=platform,
            name=name,
            target_date=parse_date(target_date),
            baseline_listens=parse_optional_int(baseline_listens),
            tracked_spend_cents=parse_optional_int(tracked_spend_cents) or 0,
        )
        session.flush()
        return go(f"/campaigns/{campaign.id}", "Campaign opened.")

    @app.get("/tracks/{track_id}/promote", response_class=HTMLResponse)
    def promote(track_id: int, request: Request, notice: str = "", session: Session = Depends(session_dep)):
        track = session.get(Track, track_id)
        if track is None:
            return go("/", "Track not found.")
        existing = ops.open_campaign(session, track.id, "spotify")
        if existing is not None:
            return RedirectResponse(f"/campaigns/{existing.id}", status_code=303)
        return TEMPLATES.TemplateResponse(
            request,
            "promote.html",
            {
                "notice": notice,
                "track": track,
                "artist": track.release.artist,
                "release": track.release,
            },
        )

    @app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
    def campaign_overview(campaign_id: int, request: Request, notice: str = "", session: Session = Depends(session_dep)):
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return go("/", "Campaign not found.")
        board = ops.dashboard_for_track(session, campaign.track_id, date.today())
        notice, watching = _placement_watch(session, campaign, notice)
        href, label = ops.next_action(session, campaign)
        groups = {
            stage: [pitch for pitch in pitches if pitch["campaign_id"] == campaign.id and not pitch["simulated"]]
            for stage, pitches in board["pitch_groups"].items()
        }
        return TEMPLATES.TemplateResponse(
            request,
            "campaign_overview.html",
            {
                "notice": notice,
                "tab": "overview",
                "placement_watch": watching,
                "timeline": submissions.timeline(session, campaign),
                "next_href": href,
                "next_label": label,
                **board,
                "pitch_groups": groups,
                "campaign": campaign,
            },
        )

    @app.post("/campaigns/{campaign_id}/archive")
    def archive(campaign_id: int, session: Session = Depends(session_dep)):
        try:
            ops.archive_campaign(session, campaign_id)
        except ValueError as exc:
            return go("/", str(exc))
        return go("/", "Promotion archived.")

    @app.get("/campaigns/{campaign_id}/playlists", response_class=HTMLResponse)
    def campaign_playlists(
        campaign_id: int,
        request: Request,
        notice: str = "",
        sort: str = "overlap",
        source: str = "",
        legitimacy: str = "",
        fee: str = "",
        contact: str = "",
        session: Session = Depends(session_dep),
    ):
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return go("/", "Campaign not found.")
        notice, watching = _placement_watch(session, campaign, notice)
        board = ops.dashboard_for_track(session, campaign.track_id, date.today())
        targets = ops.identified_playlists(
            session,
            board["track"],
            sort=sort if sort in {"overlap", "followers", "listeners", "activity", "contact"} else "overlap",
            source="cyanite",
            legitimacy=legitimacy,
            fee=fee,
            contact=contact,
        )
        leads = {lead.playlist_id: lead for lead in campaign.leads}
        for row in targets:
            lead = leads.get(row["playlist"].id)
            row["selected"] = bool(lead and lead.selected)
            row["submitted"] = lead and session.get(ManualSubmission, lead.id)
        return TEMPLATES.TemplateResponse(
            request,
            "campaign_playlists.html",
            {
                "notice": notice,
                "tab": "playlists",
                "placement_watch": watching,
                "targets": targets,
                "playlist_sort": sort,
                "playlist_source": source,
                "playlist_legitimacy": legitimacy,
                "playlist_fee": fee,
                "playlist_contact": contact,
                **board,
                "campaign": campaign,
            },
        )

    @app.get("/campaigns/{campaign_id}/playlists/{playlist_id}", response_class=HTMLResponse)
    def campaign_playlist(campaign_id: int, playlist_id: int, request: Request, notice: str = "", session: Session = Depends(session_dep)):
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return go("/", "Campaign not found.")
        notice, watching = _placement_watch(session, campaign, notice)
        board = ops.dashboard_for_track(session, campaign.track_id, date.today())
        rows = ops.identified_playlists(session, board["track"], source="cyanite")
        row = next((item for item in rows if item["playlist"].id == playlist_id), None)
        if row is None:
            return go(f"/campaigns/{campaign_id}/playlists", "This playlist is outside this song’s Cyanite results.")
        lead = next((item for item in campaign.leads if item.playlist_id == playlist_id), None)
        row["selected"] = bool(lead and lead.selected)
        row["submitted"] = lead and session.get(ManualSubmission, lead.id)
        status = ""
        for item, label, _age in submissions.timeline(session, campaign):
            if item.lead.playlist_id == playlist_id:
                status = label
        shared = ops.shared_curator_playlists(session, row["playlist"])
        owner_id = row["playlist"].owner_id
        return TEMPLATES.TemplateResponse(
            request,
            "campaign_playlist.html",
            {
                "notice": notice,
                "tab": "playlists",
                "placement_watch": watching,
                "row": row,
                "submission_status": status,
                "shared_owner": [item for item in shared if owner_id and item.owner_id == owner_id],
                "shared_address": [item for item in shared if not owner_id or item.owner_id != owner_id],
                **board,
                "campaign": campaign,
            },
        )

    @app.post("/campaigns/{campaign_id}/playlists/{playlist_id}/select")
    def campaign_select(
        campaign_id: int,
        playlist_id: int,
        selected: str = Form("yes"),
        session: Session = Depends(session_dep),
    ):
        try:
            notice = ops.set_playlist_selected(session, campaign_id, playlist_id, selected == "yes")
        except ValueError as exc:
            return go(f"/campaigns/{campaign_id}/playlists", str(exc))
        return go(f"/campaigns/{campaign_id}/playlists", notice)

    @app.post("/campaigns/{campaign_id}/playlists/{playlist_id}/work/{action}")
    def playlist_work(campaign_id: int, playlist_id: int, action: str, session: Session = Depends(session_dep)):
        campaign = session.get(Campaign, campaign_id)
        path = f"/campaigns/{campaign_id}/playlists"
        if not campaign or campaign.status == "archived":
            return go("/", "Open an active promotion first.")
        matches = ops.identified_playlists(session, campaign.track, source="cyanite")
        playlist = next((r["playlist"] for r in matches if r["playlist"].id == playlist_id), None)
        if playlist is None:
            return go(path, "This playlist is outside this song’s Cyanite results.")
        try:
            if action == "refresh":
                data = submissions.refresh(session, playlist)
                ops.note_overlap(session, campaign.track, playlist, data)
                ops.remember_spotify_owner(session, playlist)
                lead = next((row for row in campaign.leads if row.playlist_id == playlist.id and row.selected), None)
                item = session.get(ManualSubmission, lead.id) if lead is not None else None
                detail = f"/campaigns/{campaign_id}/playlists/{playlist_id}"
                if item is not None and submissions.check(session, item, data):
                    return go(detail, f"Placement confirmed for {playlist.name}.")
                return go(detail, "Playlist analytics refreshed.")
            if action == "submitted":
                ops.set_playlist_selected(session, campaign.id, playlist.id, True)
                submissions.record(session, campaign, playlist)
                return go(f"/campaigns/{campaign_id}/playlists/{playlist_id}", "Submission recorded.")
            elif action in {"reply", "followup"}:
                lead = ops.campaign_playlist(session, campaign.id, playlist.id)
                item = session.get(ManualSubmission, lead.id)
                if item is None:
                    raise ValueError("Record the submission first.")
                if action == "reply":
                    item.replied_on = item.replied_on or submissions.today()
                else:
                    item.followed_on = item.followed_on or submissions.today()
            else:
                raise ValueError("Unknown playlist action.")
        except ValueError as exc:
            return go(path, str(exc))
        return go(f"/campaigns/{campaign_id}/outreach", "Submission timeline updated.")

    @app.get("/campaigns/{campaign_id}/outreach", response_class=HTMLResponse)
    def campaign_outreach(campaign_id: int, request: Request, notice: str = "", session: Session = Depends(session_dep)):
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return go("/", "Campaign not found.")
        notice, watching = _placement_watch(session, campaign, notice)
        context = _outreach_context(session, campaign, notice)
        context["placement_watch"] = watching
        context["timeline"] = submissions.timeline(session, campaign)
        context["scoped"] = True
        context["tab"] = "outreach"
        board = ops.dashboard_for_track(session, campaign.track_id, date.today())
        context.update({"artist": board["artist"], "track": board["track"], "release": board["release"]})
        return TEMPLATES.TemplateResponse(request, "outreach.html", context)

    @app.get("/campaigns/{campaign_id}/results", response_class=HTMLResponse)
    def campaign_results(campaign_id: int, request: Request, notice: str = "", session: Session = Depends(session_dep)):
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return go("/", "Campaign not found.")
        board = ops.dashboard_for_track(session, campaign.track_id, date.today())
        owned = {lead.playlist_id for lead in campaign.leads}
        placements = [
            item
            for item in board["placements"]
            if item.campaign_id == campaign.id or (item.campaign_id is None and item.playlist_id in owned)
        ]
        names = set()
        for item in placements:
            playlist = session.get(Playlist, item.playlist_id)
            if playlist is not None:
                names.add(playlist.name)
        return TEMPLATES.TemplateResponse(
            request,
            "campaign_results.html",
            {
                "notice": notice,
                "tab": "results",
                **board,
                "placements": placements,
                "playlist_rows": [row for row in board["playlist_rows"] if row["name"] in names],
                "confirmed_adds": len({(item.track_id, item.playlist_id) for item in placements}),
                "campaign": campaign,
            },
        )

    @app.get("/discovery", response_class=HTMLResponse)
    def discovery(request: Request, campaign: int | None = None, notice: str = "", session: Session = Depends(session_dep)):
        return _legacy_campaign(request, session, campaign, notice, "playlists")

    @app.post("/discovery/playlists")
    def save_playlist(
        campaign: int | None = Form(None),
        platform: str = Form("spotify"),
        canonical_id: str = Form(...),
        name: str = Form(...),
        owner_name: str = Form(""),
        source_url: str = Form(""),
        checked_at: str = Form(""),
        activity_score: str = Form("0"),
        legitimacy: str = Form("unknown"),
        illegitimate_reason: str = Form(""),
        matching_tracks: str = Form(""),
        is_goal: str = Form(""),
        route_status: str = Form("unknown"),
        route_kind: str = Form("email"),
        route_address: str = Form(""),
        curator_name: str = Form(""),
        curator_email: str = Form(""),
        curator_relationship: str = Form("none"),
        accepts_followups: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            ops.add_playlist(
                session,
                platform=platform,
                canonical_id=canonical_id,
                name=name,
                owner_name=owner_name,
                source_url=source_url,
                checked_at=parse_date(checked_at),
                activity_score=float(activity_score or 0),
                legitimacy=legitimacy,
                illegitimate_reason=illegitimate_reason,
                matching_tracks=matching_tracks,
                is_goal=is_goal == "yes",
                route_status=route_status,
                route_kind=route_kind,
                route_address=route_address,
                curator_name=curator_name,
                curator_email=curator_email,
                curator_relationship=curator_relationship,
                accepts_followups=accepts_followups == "yes",
            )
        except ValueError as exc:
            return go(_discovery_path(campaign), str(exc))
        return go(_discovery_path(campaign), "Playlist saved.")

    @app.post("/discovery/import")
    async def import_playlists(
        campaign: int | None = Form(None),
        upload: UploadFile = File(...),
        session: Session = Depends(session_dep),
    ):
        text = (await upload.read()).decode("utf-8-sig")
        try:
            ops.import_playlist_csv(session, text, upload.filename or "")
        except ValueError as exc:
            return go(_discovery_path(campaign), str(exc))
        return go(_discovery_path(campaign), "Playlist leads imported.")

    @app.post("/discovery/rules")
    def save_rules(
        campaign: int | None = Form(None),
        fit_weight: float = Form(0.5),
        activity_weight: float = Form(0.3),
        relationship_weight: float = Form(0.2),
        exploration_share: float = Form(0.2),
        session: Session = Depends(session_dep),
    ):
        ops.update_ranking_rule(
            session,
            fit_weight=fit_weight,
            activity_weight=activity_weight,
            relationship_weight=relationship_weight,
            exploration_share=exploration_share,
        )
        return go(_discovery_path(campaign), "Ranking weights saved.")

    @app.post("/discovery/rank")
    def rank(campaign: int = Form(...), session: Session = Depends(session_dep)):
        leads = ops.rank_campaign(session, campaign)
        sendable = sum(1 for lead in leads if lead.status == "recommended")
        return go(_discovery_path(campaign), f"Ranked {len(leads)} playlists. {sendable} can be pitched.")

    @app.get("/outreach", response_class=HTMLResponse)
    def outreach(request: Request, campaign: int | None = None, notice: str = "", session: Session = Depends(session_dep)):
        return _legacy_campaign(request, session, campaign, notice, "outreach")

    @app.post("/outreach/policy")
    def save_policy(
        campaign: int = Form(...),
        sender: str = Form(""),
        daily_cap: int = Form(5),
        followup_business_days: int = Form(7),
        paid_ceiling_cents: int = Form(0),
        cooldown_days: int = Form(30),
        approved_by: str = Form("operator"),
        session: Session = Depends(session_dep),
    ):
        ops.approve_policy(
            session,
            campaign,
            sender=sender,
            daily_cap=daily_cap,
            followup_business_days=followup_business_days,
            paid_ceiling_cents=paid_ceiling_cents,
            cooldown_days=cooldown_days,
            approved_by=approved_by,
        )
        return go(_outreach_path(campaign), "Send policy approved. Live mailbox sending stays off.")

    @app.post("/outreach/pause")
    def pause(campaign: int = Form(...), paused: str = Form("yes"), session: Session = Depends(session_dep)):
        ops.set_paused(session, campaign, paused == "yes")
        label = "paused" if paused == "yes" else "resumed"
        return go(_outreach_path(campaign), f"Campaign {label}.")

    @app.post("/outreach/draft")
    def draft(campaign: int = Form(...), lead_id: int = Form(...), session: Session = Depends(session_dep)):
        import os

        drafter = TemplateDrafter()
        model = os.environ.get("CONNIE_OLLAMA_MODEL", "").strip()
        if model:
            drafter = OllamaDrafter(model=model, fallback=TemplateDrafter())
        try:
            ops.campaign_lead(session, campaign, lead_id)
            pitch = ops.draft_for_lead(session, lead_id, drafter)
        except ValueError as exc:
            return go(_outreach_path(campaign), str(exc))
        if pitch.status == "rejected":
            return go(_outreach_path(campaign), pitch.rejection_reason)
        return go(_outreach_path(campaign), "Draft is ready for approval.")

    @app.post("/outreach/approve")
    def approve(campaign: int = Form(...), pitch_id: int = Form(...), session: Session = Depends(session_dep)):
        try:
            ops.campaign_pitch(session, campaign, pitch_id)
            pitch = ops.approve_pitch(session, pitch_id, "operator")
        except ValueError as exc:
            return go(_outreach_path(campaign), str(exc))
        if pitch.status != "approved":
            return go(_outreach_path(campaign), pitch.rejection_reason or "Pitch was not approved.")
        return go(_outreach_path(campaign), "Pitch approved.")

    @app.post("/outreach/queue")
    def queue(campaign: int = Form(...), pitch_id: int = Form(...), session: Session = Depends(session_dep)):
        try:
            ops.campaign_pitch(session, campaign, pitch_id)
            ops.enqueue_pitch(session, pitch_id)
        except ValueError as exc:
            return go(_outreach_path(campaign), str(exc))
        return go(_outreach_path(campaign), "Pitch queued for the simulated mailbox.")

    @app.post("/outreach/run")
    def run_sim(campaign: int = Form(...), session: Session = Depends(session_dep)):
        outcomes = run_available(session, SimulatedMailbox())
        summary = ", ".join(outcomes) or "nothing waiting"
        return go(_outreach_path(campaign), f"Simulator: {summary}")

    @app.post("/outreach/reply")
    def reply(
        campaign: int = Form(...),
        pitch_id: int = Form(...),
        from_addr: str = Form(""),
        body: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        try:
            ops.campaign_pitch(session, campaign, pitch_id)
            message = ops.record_reply(session, pitch_id, body, from_addr)
        except ValueError as exc:
            return go(_outreach_path(campaign), str(exc))
        return go(_outreach_path(campaign), f"Reply filed as {message.intent}.")

    @app.post("/outreach/opt-out")
    def opt_out(campaign: int = Form(0), email: str = Form(...), session: Session = Depends(session_dep)):
        ops.suppress_email(session, email, "opt_out")
        return go(_outreach_path(campaign) if campaign else "/outreach", "Address suppressed for every artist.")

    @app.get("/reporting", response_class=HTMLResponse)
    def reporting(request: Request, campaign: int | None = None, notice: str = "", session: Session = Depends(session_dep)):
        return _legacy_campaign(request, session, campaign, notice, "results")

    @app.post("/reporting/placements")
    def place(
        campaign: int = Form(...),
        playlist_id: int = Form(...),
        evidence_type: str = Form(...),
        evidence_note: str = Form(""),
        first_known: str = Form(""),
        last_known: str = Form(""),
        session: Session = Depends(session_dep),
    ):
        current = session.get(Campaign, campaign)
        if current is None:
            return go("/reporting", "Campaign not found.")
        try:
            ops.campaign_playlist(session, current.id, playlist_id)
        except ValueError as exc:
            return go(_reporting_path(campaign), str(exc))
        ops.record_placement(
            session,
            track_id=current.track_id,
            playlist_id=playlist_id,
            campaign_id=current.id,
            evidence_type=evidence_type,
            evidence_note=evidence_note,
            first_known=parse_date(first_known),
            last_known=parse_date(last_known),
        )
        return go(_reporting_path(campaign), "Placement recorded.")

    @app.post("/reporting/import")
    async def import_metrics(
        campaign: int | None = Form(None),
        upload: UploadFile = File(...),
        session: Session = Depends(session_dep),
    ):
        text = (await upload.read()).decode("utf-8-sig")
        try:
            ops.import_metrics_csv(session, text, upload.filename or "")
        except ValueError as exc:
            return go(_reporting_path(campaign), str(exc))
        return go(_reporting_path(campaign), "Report imported. Unknown cells stayed unknown.")

    @app.get("/reporting/export/{artist_id}")
    def export_artist(artist_id: int, session: Session = Depends(session_dep)):
        artist = session.get(Artist, artist_id)
        if artist is None:
            return go("/reporting", "Artist not found.")
        payload = ops.export_artist_csv(session, artist_id, date.today())
        filename = f"{artist.name.lower().replace(' ', '-')}-report.csv"
        return Response(
            payload,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _legacy_campaign(request: Request, session: Session, campaign_id: int | None, notice: str, tab: str):
        if campaign_id is not None:
            found = session.get(Campaign, campaign_id)
            if found is None:
                return go("/", "Campaign not found.")
            target = f"/campaigns/{campaign_id}/{tab}" if tab != "overview" else f"/campaigns/{campaign_id}"
            if tab == "playlists":
                target = f"/campaigns/{campaign_id}/playlists"
            return go(target, notice) if notice else RedirectResponse(target, status_code=303)
        return TEMPLATES.TemplateResponse(
            request,
            "chooser.html",
            {"notice": notice, "campaigns": ops.campaign_list(session)},
        )

    return app


def _outreach_context(session: Session, campaign: Campaign, notice: str) -> dict:
    from sqlalchemy import select

    from connie.db.models import Message, Pitch, SendAttempt

    pitches = []
    messages = []
    attempts = []
    policy = ops.current_policy(session, campaign.id)
    lead_ids = [lead.id for lead in campaign.leads]
    if lead_ids:
        pitches = session.scalars(select(Pitch).where(Pitch.lead_id.in_(lead_ids)).order_by(Pitch.id.desc())).all()
        pitch_ids = [pitch.id for pitch in pitches]
        if pitch_ids:
            attempts = session.scalars(select(SendAttempt).where(SendAttempt.pitch_id.in_(pitch_ids))).all()
            messages = session.scalars(select(Message).where(Message.pitch_id.in_(pitch_ids)).order_by(Message.id.desc())).all()
    return {
        "notice": notice,
        "campaigns": [],
        "campaign": campaign,
        "policy": policy,
        "pitches": pitches,
        "attempts": attempts,
        "messages": messages,
        "voice": ops.current_voice(session),
        "scoped": False,
    }


def _placement_watch(session: Session, campaign: Campaign, notice: str) -> tuple[str, bool]:
    confirmed = submissions.watch_placements(session, campaign)
    if confirmed:
        notice = "Placement confirmed for " + ", ".join(confirmed) + "."
    watching = bool(submissions.awaiting_placement(session, campaign)) and submissions.can_check_placement()
    return notice, watching


def _outreach_path(campaign: int | None) -> str:
    return f"/campaigns/{campaign}/outreach" if campaign else "/outreach"


def _discovery_path(campaign: int | None) -> str:
    return f"/campaigns/{campaign}/playlists" if campaign else "/discovery"


def _reporting_path(campaign: int | None) -> str:
    return f"/campaigns/{campaign}/results" if campaign else "/reporting"
