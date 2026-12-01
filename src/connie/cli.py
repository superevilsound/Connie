from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

from connie.config import bind_host, bind_port, database_url, load_env_file, project_root
from connie.db.session import create_schema, make_engine, make_session_factory, session_scope
from connie.mail.simulator import SimulatedMailbox
from connie.services.operations import seed_pilot
from connie.worker.loop import run_available


def init_db() -> None:
    root = project_root()
    Path(root / "data").mkdir(exist_ok=True)
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url())
    command.upgrade(cfg, "head")


def main() -> None:
    load_env_file()
    parser = argparse.ArgumentParser(prog="connie", description="Local Super Evil promotion desk")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="Create the local SQLite database")
    sub.add_parser("seed", help="Add Elzera, String Garden, and the focus track")
    sub.add_parser("serve", help="Run the localhost operator UI")
    monitor = sub.add_parser("refresh-playlists", help="Refresh live Cyanite targets and check submitted songs")
    monitor.add_argument("--watch", action="store_true", help="Repeat every 24 hours while the Mac is awake")
    worker = sub.add_parser("worker", help="Send approved simulated mail")
    worker.add_argument("--once", action="store_true", help="Process the queue and exit")
    worker.add_argument("--uncertain", action="store_true", help="Simulate an ambiguous provider accept")
    args = parser.parse_args()

    if args.command == "init-db":
        init_db()
        print(f"Database ready at {database_url()}")
        return
    if args.command == "seed":
        _ensure_schema()
        factory = make_session_factory(make_engine(database_url()))
        with session_scope(factory) as session:
            artist = seed_pilot(session)
            print(f"Seeded {artist.name}")
        return
    if args.command == "refresh-playlists":
        import time
        from connie.services.submissions import refresh_all

        _ensure_schema()
        factory = make_session_factory(make_engine(database_url()))
        while True:
            for issue in refresh_all(factory):
                print(issue, flush=True)
            if not args.watch:
                return
            time.sleep(86400)
    if args.command == "worker":
        _ensure_schema()
        factory = make_session_factory(make_engine(database_url()))
        transport = SimulatedMailbox(mode="uncertain" if args.uncertain else "confirmed")
        with session_scope(factory) as session:
            outcomes = run_available(session, transport)
        print("worker:", ", ".join(outcomes) or "queue empty")
        return
    if args.command == "serve":
        _ensure_schema()
        uvicorn.run(
            "connie.web.app:create_app",
            host=bind_host(),
            port=bind_port(),
            reload=False,
            factory=True,
        )


def _ensure_schema() -> None:
    url = database_url()
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(url)
    create_schema(engine)


if __name__ == "__main__":
    main()
