"""Append-only audit log stored in SQLite.

Records what happened, by whom and with what outcome. It intentionally avoids
storing message bodies or memory text: those live in their own tables, and the
audit log references them by id and payload hash. Blocked commands are
recorded by their first word and length only, because blocked input may be a
pasted personal message.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from avite.memory.database import Database, utc_now
from avite.memory.models import AuditEntry


class AuditLog:
    def __init__(self, db: Database) -> None:
        self.db = db

    def record(self, event: str, *, origin: str, outcome: str, details: Mapping[str, Any] | None = None) -> None:
        payload = json.dumps(dict(details or {}), ensure_ascii=False, sort_keys=True, default=str)
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO audit_log (ts, origin, event, outcome, details_json) VALUES (?, ?, ?, ?, ?)",
                (utc_now(), str(origin), event, outcome, payload),
            )

    def recent(self, limit: int = 20) -> list[AuditEntry]:
        rows = self.db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [
            AuditEntry(r["id"], r["ts"], r["origin"], r["event"], r["outcome"], json.loads(r["details_json"]))
            for r in reversed(rows)
        ]
