"""Audit entries must fit their columns: PostgreSQL rejects over-long values, SQLite does not."""
from __future__ import annotations

from vrcs.db import models as m
from vrcs.db import repository as repo
from vrcs.db.session import Database


def test_long_audit_target_is_clipped(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'a.sqlite3').as_posix()}")
    all_cams = ",".join(f"CAM_{i:02d}" for i in range(1, 17))  # 111 characters
    with db.session() as s:
        repo.audit(s, None, "record_start", "cameras", all_cams, None, {"camera_ids": all_cams.split(",")})
    with db.session() as s:
        row = s.query(m.AuditLog).one()
        assert len(row.entity_id) <= 64 and row.entity_id.endswith("...")
        assert len(row.after["camera_ids"]) == 16  # the full list is kept in the details
