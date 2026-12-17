"""Engine, sessions and the read-only rule for approved profiles (spec 10.2, NFR-08).

PostgreSQL 16 in production (``alembic upgrade head``). SQLite works for
local development and tests; ``init_db`` creates the schema and triggers there.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from ..config import data_root
from .models import Base

# An approved profile may only change status to superseded; superseded and
# their camera rows never change again. Deleting either is refused.
PG_TRIGGERS = [
    """
CREATE OR REPLACE FUNCTION vrcs_profile_readonly() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status IN ('approved', 'superseded') THEN
      RAISE EXCEPTION 'profile % is %, and read-only', OLD.rig_version, OLD.status;
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status = 'superseded'
     OR (OLD.status = 'approved' AND NOT (
          NEW.status = 'superseded'
          AND NEW.rig_version = OLD.rig_version
          AND NEW.approved_by IS NOT DISTINCT FROM OLD.approved_by
          AND NEW.approved_at IS NOT DISTINCT FROM OLD.approved_at
          AND NEW.mean_reproj_px IS NOT DISTINCT FROM OLD.mean_reproj_px
          AND NEW.parent_id IS NOT DISTINCT FROM OLD.parent_id)) THEN
    RAISE EXCEPTION 'profile % is %, and read-only; edits must create a new version', OLD.rig_version, OLD.status;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
""",
    "DROP TRIGGER IF EXISTS profiles_readonly ON profiles;",
    "CREATE TRIGGER profiles_readonly BEFORE UPDATE OR DELETE ON profiles FOR EACH ROW EXECUTE FUNCTION vrcs_profile_readonly();",
    """
CREATE OR REPLACE FUNCTION vrcs_calibration_readonly() RETURNS trigger AS $$
DECLARE st text;
BEGIN
  SELECT status INTO st FROM profiles WHERE id = OLD.profile_id;
  IF st IN ('approved', 'superseded') THEN
    RAISE EXCEPTION 'camera calibration belongs to a % profile and is read-only', st;
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
""",
    "DROP TRIGGER IF EXISTS camera_calibrations_readonly ON camera_calibrations;",
    "CREATE TRIGGER camera_calibrations_readonly BEFORE UPDATE OR DELETE ON camera_calibrations FOR EACH ROW EXECUTE FUNCTION vrcs_calibration_readonly();",
    # Exactly one approved rig profile at a time (spec 9.5).
    "CREATE UNIQUE INDEX IF NOT EXISTS one_active_rig_profile ON profiles (kind) WHERE status = 'approved' AND kind = 'rig';",
]

SQLITE_TRIGGERS = [
    "DROP TRIGGER IF EXISTS profiles_readonly_upd;",
    """
CREATE TRIGGER profiles_readonly_upd BEFORE UPDATE ON profiles
WHEN OLD.status = 'superseded'
  OR (OLD.status = 'approved' AND NOT (
        NEW.status = 'superseded'
        AND NEW.rig_version IS OLD.rig_version
        AND NEW.approved_by IS OLD.approved_by
        AND NEW.approved_at IS OLD.approved_at
        AND NEW.mean_reproj_px IS OLD.mean_reproj_px
        AND NEW.parent_id IS OLD.parent_id))
BEGIN SELECT RAISE(ABORT, 'approved profile is read-only; edits must create a new version'); END;
""",
    "DROP TRIGGER IF EXISTS profiles_readonly_del;",
    """
CREATE TRIGGER profiles_readonly_del BEFORE DELETE ON profiles
WHEN OLD.status IN ('approved', 'superseded')
BEGIN SELECT RAISE(ABORT, 'approved profile is read-only'); END;
""",
    "DROP TRIGGER IF EXISTS camcal_readonly_upd;",
    """
CREATE TRIGGER camcal_readonly_upd BEFORE UPDATE ON camera_calibrations
WHEN (SELECT status FROM profiles WHERE id = OLD.profile_id) IN ('approved', 'superseded')
BEGIN SELECT RAISE(ABORT, 'camera calibration of an approved profile is read-only'); END;
""",
    "DROP TRIGGER IF EXISTS camcal_readonly_del;",
    """
CREATE TRIGGER camcal_readonly_del BEFORE DELETE ON camera_calibrations
WHEN (SELECT status FROM profiles WHERE id = OLD.profile_id) IN ('approved', 'superseded')
BEGIN SELECT RAISE(ABORT, 'camera calibration of an approved profile is read-only'); END;
""",
    "CREATE UNIQUE INDEX IF NOT EXISTS one_active_rig_profile ON profiles (kind) WHERE status = 'approved' AND kind = 'rig';",
]


def database_url() -> str:
    url = os.environ.get("VRCS_DATABASE_URL")
    if url:
        return url
    p = data_root() / "vrcs_dev.sqlite3"
    return f"sqlite:///{p.as_posix()}"


def make_engine(url: Optional[str] = None) -> Engine:
    url = url or database_url()
    kw = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(url, **kw)
    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _rec):  # type: ignore[no-untyped-def]
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return eng


def install_triggers(eng: Engine) -> None:
    stmts = PG_TRIGGERS if eng.dialect.name == "postgresql" else SQLITE_TRIGGERS
    with eng.begin() as conn:
        for s in stmts:
            conn.execute(text(s))


def init_db(eng: Engine) -> None:
    """Create missing tables and (re)install triggers. Production runs Alembic instead."""
    Base.metadata.create_all(eng)
    install_triggers(eng)


class Database:
    def __init__(self, url: Optional[str] = None, create: bool = True) -> None:
        self.engine = make_engine(url)
        if create:
            init_db(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    @contextmanager
    def session(self) -> Iterator[OrmSession]:
        s = self.SessionLocal()
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    def has_tables(self) -> bool:
        return inspect(self.engine).has_table("profiles")
