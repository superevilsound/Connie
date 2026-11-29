from pathlib import Path

from sqlalchemy import create_engine, inspect

from connie.cli import init_db


def test_alembic_upgrade_creates_the_schema(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(root)
    monkeypatch.setenv("CONNIE_DATABASE_URL", f"sqlite:///{tmp_path}/migrated.sqlite")
    init_db()
    engine = create_engine(f"sqlite:///{tmp_path}/migrated.sqlite")
    tables = set(inspect(engine).get_table_names())
    for name in (
        "artists",
        "tracks",
        "voice_guides",
        "comparisons",
        "playlists",
        "campaigns",
        "leads",
        "pitches",
        "send_attempts",
        "placements",
        "metric_snapshots",
        "jobs",
        "suppressions",
        "audit_events",
    ):
        assert name in tables
