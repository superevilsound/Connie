from datetime import date

from fastapi.testclient import TestClient

from connie.services import operations as ops
from connie.web.app import create_app


def test_operator_screens_render(tmp_path):
    url = f"sqlite:///{tmp_path}/web.sqlite"
    app = create_app(url)
    factory = app.state.session_factory
    session = factory()
    artist = ops.seed_pilot(session)
    session.commit()
    track_id = artist.releases[0].tracks[0].id
    session.close()

    client = TestClient(app)
    roster = client.get("/")
    assert roster.status_code == 200
    assert "Elzera" in roster.text
    assert "String Garden" in roster.text
    assert "6n3DnARRFaXveC5nY7cpkh" in roster.text

    voice = client.post(
        "/roster/voice",
        data={
            "tone": "Human and specific.",
            "guidance": "Write like the label.",
            "phrases_to_avoid": "guaranteed streams",
            "approved_by": "operator",
        },
        follow_redirects=False,
    )
    assert voice.status_code == 303

    track = client.get(f"/tracks/{track_id}")
    assert track.status_code == 200
    assert "1000000" in track.text or "1,000,000" in track.text

    started = client.post(
        f"/tracks/{track_id}/campaigns",
        data={"platform": "spotify", "name": "Elzera focus", "target_date": "2027-05-28", "baseline_listens": "1000", "tracked_spend_cents": "0"},
        follow_redirects=True,
    )
    assert started.status_code == 200
    assert "Elzera focus" in started.text
    assert "1000000" in started.text or "1,000,000" in started.text

    for path in ("/discovery", "/outreach", "/reporting"):
        page = client.get(path)
        assert page.status_code == 200
        assert "Choose a promotion" in page.text

    assert date(2027, 5, 28)
