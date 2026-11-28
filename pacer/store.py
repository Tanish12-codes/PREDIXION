"""Borrower + call-attempt store.

Production uses Postgres (RDS). The simulator uses SQLite in-memory with an
artificial await on every call to model network round-trips to the DB.
Timestamps are stored as ISO-8601 strings in IST.
"""
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from .clock import SimClock

DB_ROUNDTRIP_S = 0.02  # sim seconds per query (~20 ms)

SCHEMA = """
CREATE TABLE borrowers (
    id              INTEGER PRIMARY KEY,
    lender_id       TEXT NOT NULL,
    name            TEXT NOT NULL,
    phone           TEXT NOT NULL,
    amount_due      INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',   -- pending | in_progress | done
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_outcome    TEXT
);
CREATE TABLE call_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    borrower_id INTEGER NOT NULL,
    attempt_no  INTEGER NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    outcome     TEXT
);
"""


@dataclass
class Borrower:
    id: int
    lender_id: str
    name: str
    phone: str
    amount_due: int
    status: str
    attempts: int
    next_attempt_at: str
    last_outcome: Optional[str]


class Store:
    def __init__(self, clock: SimClock):
        self.clock = clock
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    async def _rt(self):
        await self.clock.sleep(DB_ROUNDTRIP_S)

    # ---- seeding -------------------------------------------------------
    def seed(self, rows: List[dict]) -> None:
        self.db.executemany(
            "INSERT INTO borrowers (id, lender_id, name, phone, amount_due, next_attempt_at)"
            " VALUES (:id, :lender_id, :name, :phone, :amount_due, :next_attempt_at)",
            rows,
        )
        self.db.commit()

    # ---- reads ---------------------------------------------------------
    async def get(self, borrower_id: int) -> Borrower:
        await self._rt()
        row = self.db.execute("SELECT * FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()
        return Borrower(**dict(row))

    async def fetch_due(self, now: datetime, max_attempts: int, limit: int) -> List[Borrower]:
        await self._rt()
        rows = self.db.execute(
            "SELECT * FROM borrowers WHERE status = 'pending' AND next_attempt_at <= ?"
            " AND attempts < ? ORDER BY next_attempt_at, id LIMIT ?",
            (now.isoformat(), max_attempts, limit),
        ).fetchall()
        return [Borrower(**dict(r)) for r in rows]

    # ---- writes --------------------------------------------------------
    async def mark_in_progress(self, borrower_id: int) -> None:
        await self._rt()
        self.db.execute("UPDATE borrowers SET status = 'in_progress' WHERE id = ?", (borrower_id,))
        self.db.commit()

    async def increment_attempts(self, borrower_id: int) -> int:
        await self._rt()
        self.db.execute("UPDATE borrowers SET attempts = attempts + 1 WHERE id = ?", (borrower_id,))
        self.db.commit()
        return self.db.execute("SELECT attempts FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()[0]

    async def insert_attempt(self, borrower_id: int, attempt_no: int, started_at: datetime) -> int:
        await self._rt()
        cur = self.db.execute(
            "INSERT INTO call_attempts (borrower_id, attempt_no, started_at) VALUES (?, ?, ?)",
            (borrower_id, attempt_no, started_at.isoformat()),
        )
        self.db.commit()
        return cur.lastrowid

    async def finish_attempt(self, attempt_id: int, ended_at: datetime, outcome: str) -> None:
        await self._rt()
        self.db.execute(
            "UPDATE call_attempts SET ended_at = ?, outcome = ? WHERE id = ?",
            (ended_at.isoformat(), outcome, attempt_id),
        )
        self.db.commit()

    async def schedule_retry(self, borrower_id: int, at: datetime, outcome: str) -> None:
        await self._rt()
        self.db.execute(
            "UPDATE borrowers SET status = 'pending', next_attempt_at = ?, last_outcome = ? WHERE id = ?",
            (at.isoformat(), outcome, borrower_id),
        )
        self.db.commit()

    async def close(self, borrower_id: int, outcome: str) -> None:
        await self._rt()
        self.db.execute(
            "UPDATE borrowers SET status = 'done', last_outcome = ? WHERE id = ?",
            (outcome, borrower_id),
        )
        self.db.commit()

    # ---- reporting (sync, used by sim only) ----------------------------
    def snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM borrowers").fetchall()]

    def attempts_snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM call_attempts").fetchall()]
