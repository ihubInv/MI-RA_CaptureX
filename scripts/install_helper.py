"""Helper for scripts/install.ps1 (MI-RA CaptureX installer). Runs inside the project's .venv.

Secrets come in through environment variables, never on the command line:
  MIRA_DB            sqlite | postgres
  MIRA_PG_HOST, MIRA_PG_PORT, MIRA_PG_DB, MIRA_PG_USER, MIRA_PG_PASSWORD
  MIRA_ADMIN_NAME, MIRA_ADMIN_PASSWORD

Commands:
  env       write vrcs/.env (only if it does not exist yet)
  pg        check the PostgreSQL login and create the database if missing
  init-db   create the tables, register the boards and cameras.yaml
  admin     create the admin login (skipped if that name exists)
  check     final self-check (imports, ffmpeg, MediaMTX, database)
"""

from __future__ import annotations

import os
import secrets
import shutil
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"


def ok(msg: str) -> None:
    print(f"   [OK] {msg}")


def fail(msg: str, code: int = 1) -> None:
    print(f"   [X] {msg}")
    sys.exit(code)


def pg_params() -> dict:
    return {
        "host": os.environ.get("MIRA_PG_HOST", "localhost"),
        "port": int(os.environ.get("MIRA_PG_PORT", "5432")),
        "dbname": os.environ.get("MIRA_PG_DB", "mira_capturex"),
        "user": os.environ.get("MIRA_PG_USER", "postgres"),
        "password": os.environ.get("MIRA_PG_PASSWORD", ""),
    }


def cmd_env() -> None:
    if ENV.exists():
        ok(".env already exists - kept as it is")
        return
    lines = [
        "# MI-RA CaptureX settings for this PC (written by install.bat). Keep this file private.",
        f"VRCS_JWT_SECRET={secrets.token_hex(32)}",
    ]
    if os.environ.get("MIRA_DB") == "postgres":
        p = pg_params()
        url = f"postgresql+psycopg2://{quote(p['user'], safe='')}:{quote(p['password'], safe='')}@{p['host']}:{p['port']}/{quote(p['dbname'], safe='')}"
        lines.append(f"VRCS_DATABASE_URL={url}")
    else:
        lines.append("# No VRCS_DATABASE_URL: the database is a SQLite file (vrcs_dev.sqlite3) in this folder.")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok(".env written")


def cmd_pg() -> None:
    try:
        import psycopg2
        from psycopg2 import sql
    except ImportError:
        fail("psycopg2 is not installed in .venv")
    p = pg_params()
    try:
        con = psycopg2.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"], dbname="postgres", connect_timeout=5)
    except Exception as e:  # noqa: BLE001
        msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        fail(f"cannot log in to PostgreSQL at {p['host']}:{p['port']} as {p['user']}: {msg}")
    con.autocommit = True
    cur = con.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (p["dbname"],))
    if cur.fetchone():
        ok(f"database {p['dbname']} already exists")
    else:
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(p["dbname"])))
        ok(f"database {p['dbname']} created")
    con.close()


def cmd_init_db() -> None:
    import argparse

    from vrcs.cli import cmd_init_db as init

    init(argparse.Namespace())
    ok("tables, boards and cameras ready")


def cmd_admin() -> None:
    from sqlalchemy import select

    from vrcs.db import models as m
    from vrcs.db import repository as repo
    from vrcs.db.session import Database

    name = os.environ.get("MIRA_ADMIN_NAME", "").strip()
    pw = os.environ.get("MIRA_ADMIN_PASSWORD", "")
    if not name or len(pw) < 6:
        fail("admin name is empty or password shorter than 6 characters")
    with Database().session() as s:
        if s.scalar(select(m.User).where(m.User.name == name)):
            ok(f"user {name} already exists - password not changed")
            return
        repo.create_user(s, name, "admin", pw)
    ok(f"admin login {name} created")


def cmd_check() -> None:
    bad = 0
    try:
        import cv2  # noqa: F401
        import fastapi  # noqa: F401
        import numpy  # noqa: F401

        import vrcs  # noqa: F401

        ok("Python packages")
    except Exception as e:  # noqa: BLE001
        print(f"   [X] Python packages: {e}")
        bad += 1
    ff = shutil.which("ffmpeg") or (r"C:\ffmpeg\ffmpeg.exe" if Path(r"C:\ffmpeg\ffmpeg.exe").exists() else None)
    if ff:
        ok(f"ffmpeg: {ff}")
    else:
        print("   [!] ffmpeg not found - live capture and take extraction will not work")
        bad += 1
    mtx = ROOT / "tools" / "mediamtx" / "mediamtx.exe"
    if mtx.exists():
        ok("MediaMTX (live view)")
    else:
        print("   [!] tools\\mediamtx\\mediamtx.exe missing - Live view will not work")
        bad += 1
    if (ROOT / "frontend" / "dist" / "index.html").exists():
        ok("dashboard built")
    else:
        print("   [X] dashboard not built (frontend\\dist)")
        bad += 1
    try:
        from sqlalchemy import func, select

        from vrcs.db import models as m
        from vrcs.db.session import Database

        db = Database()
        with db.session() as s:
            n = s.scalar(select(func.count()).select_from(m.User))
        kind = "PostgreSQL" if str(db.engine.url).startswith("postgresql") else "SQLite"
        ok(f"database ({kind}), {n} login(s)")
    except Exception as e:  # noqa: BLE001
        print(f"   [X] database: {str(e).splitlines()[0]}")
        bad += 1
    sys.exit(1 if bad else 0)


def main() -> None:
    cmds = {"env": cmd_env, "pg": cmd_pg, "init-db": cmd_init_db, "admin": cmd_admin, "check": cmd_check}
    if len(sys.argv) != 2 or sys.argv[1] not in cmds:
        fail("usage: install_helper.py " + "|".join(cmds), 2)
    cmds[sys.argv[1]]()


if __name__ == "__main__":
    main()
