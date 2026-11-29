from __future__ import annotations

import os
from pathlib import Path


def project_root() -> Path:
    cwd = Path.cwd()
    if (cwd / "alembic.ini").exists():
        return cwd
    for parent in Path(__file__).resolve().parents:
        if (parent / "alembic.ini").exists():
            return parent
    return cwd


def database_url() -> str:
    return os.environ.get("CONNIE_DATABASE_URL", "sqlite:///data/connie.sqlite")


def bind_host() -> str:
    return "127.0.0.1"


def bind_port() -> int:
    return int(os.environ.get("CONNIE_PORT", "8000"))
