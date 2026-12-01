from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from connie.db.models import Base


def make_engine(url: str) -> Engine:
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        if not url.startswith("sqlite"):
            return
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin_immediate(connection) -> None:
        if url.startswith("sqlite"):
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    if engine.dialect.name != "sqlite":
        return
    additions = {
        "tracks": [
            ("artwork_url", "TEXT DEFAULT ''"),
            ("analysis", "TEXT DEFAULT '{}'"),
            ("analysis_notice", "TEXT DEFAULT ''"),
        ],
        "playlists": [
            ("source", "TEXT DEFAULT 'manual'"),
            ("follower_count", "INTEGER"),
            ("listener_count", "INTEGER"),
            ("selected", "INTEGER DEFAULT 0"),
            ("unverified", "INTEGER DEFAULT 0"),
            ("contact_candidates", "TEXT DEFAULT '[]'"),
            ("owner_id", "TEXT DEFAULT ''"),
        ],
        "cyanite_playlist_matches": [
            ("overlap_count", "INTEGER"),
            ("overlap_titles", "TEXT DEFAULT '[]'"),
        ],
        "submission_routes": [("fee", "TEXT DEFAULT 'unknown'")],
        "placements": [("lineup_status", "TEXT DEFAULT 'unchecked'")],
        "leads": [("selected", "INTEGER DEFAULT 0")],
    }
    with engine.connect() as connection:
        for table, columns in additions.items():
            rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").all()
            names = {row[1] for row in rows}
            for column, ddl in columns:
                if column not in names:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        connection.commit()


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
