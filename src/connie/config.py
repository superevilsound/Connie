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


def load_env_file() -> None:
    path = project_root() / ".env"
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def database_url() -> str:
    return os.environ.get("CONNIE_DATABASE_URL", "sqlite:///data/connie.sqlite")


def bind_host() -> str:
    return "127.0.0.1"


def bind_port() -> int:
    return int(os.environ.get("CONNIE_PORT", "8000"))
