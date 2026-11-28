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
    status          TEXT NOT NULL DEFAULT 'pending',   -- pending | queued | in_progress | done
    attempts        INTEGER NOT NULL DEFAULT 0,        -- calls the vendor placed on attempts_day
    attempts_day    TEXT,                              -- IST date the attempts count belongs to
    next_attempt_at TEXT NOT NULL,
    last_outcome    TEXT,
    lease_until     TEXT,                              -- claim expiry for queued / in_progress
    claim           INTEGER NOT NULL DEFAULT 0         -- fencing token: +1 on every claim
);
CREATE TABLE call_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    borrower_id INTEGER NOT NULL,
    attempt_no  INTEGER NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    outcome     TEXT
);
-- Shared trunk budget: one row per call start the vendor will count, shared by
-- every pod. On Postgres: same table, guarded by SELECT ... FOR UPDATE on the
-- trunk row (or Redis INCR/ZSET at higher volume).
-- The trunk channel count reads only live calls, never the whole book.
CREATE INDEX ix_borrowers_live ON borrowers (lease_until) WHERE status = 'in_progress';
CREATE INDEX ix_borrowers_due ON borrowers (status, next_attempt_at);
CREATE TABLE trunk_starts (
    ts TEXT NOT NULL
);
CREATE TABLE trunk_state (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    blocked_until TEXT,
    paused        INTEGER NOT NULL DEFAULT 0   -- ops kill switch, obeyed by every pod
);
INSERT INTO trunk_state (id, blocked_until, paused) VALUES (1, NULL, 0);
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
    lease_until: Optional[str] = None
    attempts_day: Optional[str] = None
    claim: int = 0

    def attempts_on(self, day) -> int:
        return self.attempts if self.attempts_day == str(day) else 0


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

    # ---- claims (the only way a borrower leaves 'pending') ---------------
    # Every transition is a single conditional UPDATE, i.e. compare-and-set.
    # On Postgres these become `UPDATE ... WHERE status = ... RETURNING` (or
    # SELECT ... FOR UPDATE SKIP LOCKED), which is safe across many pods.
    _RECLAIMABLE = ("(status = 'pending' AND next_attempt_at <= :now"
                    "  AND (attempts < :max OR attempts_day IS NULL OR attempts_day <> :today))"
                    " OR (status IN ('queued', 'in_progress') AND lease_until < :now)")

    async def claim_due(self, now: datetime, max_attempts: int, limit: int,
                        lease_until: datetime) -> List[Borrower]:
        """Atomically move up to `limit` due borrowers to 'queued' and return them.

        Also re-claims borrowers whose lease expired (pod killed mid-call), so a
        crash strands a borrower for at most one lease, never for the day.
        """
        await self._rt()
        p = {"now": now.isoformat(), "max": max_attempts, "lim": limit, "lease": lease_until.isoformat(),
             "today": now.date().isoformat()}
        rows = self.db.execute(
            "UPDATE borrowers SET status = 'queued', lease_until = :lease, claim = claim + 1 WHERE id IN ("
            f" SELECT id FROM borrowers WHERE {self._RECLAIMABLE}"
            " ORDER BY next_attempt_at, id LIMIT :lim) RETURNING *",
            p,
        ).fetchall()
        self.db.commit()
        return sorted((Borrower(**dict(r)) for r in rows), key=lambda b: (b.next_attempt_at, b.id))

    TRUNK_FULL = "trunk_full"

    async def start_call(self, borrower_id: int, lease_until: datetime,
                         now: Optional[datetime] = None, channel_cap: Optional[int] = None):
        """queued -> in_progress, compare-and-set.

        Returns the Borrower on success, None if someone else owns it or it is
        closed, or Store.TRUNK_FULL if `channel_cap` live calls already exist.

        With `channel_cap`, the trunk's channel count is derived from the leases
        themselves (rows in_progress with an unexpired lease), checked in the
        same statement as the claim. Every pod sees one count, and a crashed
        pod's channels free themselves when its leases expire.
        """
        await self._rt()
        if channel_cap is None:
            row = self.db.execute(
                "UPDATE borrowers SET status = 'in_progress', lease_until = ?, claim = claim + 1"
                " WHERE id = ? AND status = 'queued' RETURNING *",
                (lease_until.isoformat(), borrower_id),
            ).fetchone()
        else:
            row = self.db.execute(
                "UPDATE borrowers SET status = 'in_progress', lease_until = :lease, claim = claim + 1"
                " WHERE id = :id AND status = 'queued' AND ("
                "  SELECT COUNT(*) FROM borrowers WHERE status = 'in_progress' AND lease_until > :now"
                " ) < :cap RETURNING *",
                {"lease": lease_until.isoformat(), "id": borrower_id,
                 "now": (now or self.clock.now()).isoformat(), "cap": channel_cap},
            ).fetchone()
        self.db.commit()
        if row:
            return Borrower(**dict(row))
        if channel_cap is not None:
            st = self.db.execute("SELECT status FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()
            if st and st[0] == "queued":
                return self.TRUNK_FULL
        return None

    async def try_take_start(self, now: datetime, limit: int, window_s: float) -> float:
        """Shared sliding-window start budget for the trunk.

        Returns 0 if a start was taken, else sim-seconds to wait before retrying.
        """
        await self._rt()
        nowi = now.isoformat()
        blocked = self.db.execute("SELECT blocked_until FROM trunk_state WHERE id = 1").fetchone()[0]
        if blocked and blocked > nowi:
            return (datetime.fromisoformat(blocked) - now).total_seconds()
        cutoff = datetime.fromtimestamp(now.timestamp() - window_s, now.tzinfo).isoformat()
        self.db.execute("DELETE FROM trunk_starts WHERE ts <= ?", (cutoff,))
        n, oldest = self.db.execute("SELECT COUNT(*), MIN(ts) FROM trunk_starts").fetchone()
        if n < limit:
            self.db.execute("INSERT INTO trunk_starts (ts) VALUES (?)", (nowi,))
            self.db.commit()
            return 0.0
        self.db.commit()
        return max(window_s - (now - datetime.fromisoformat(oldest)).total_seconds(), 0.05)

    async def set_paused(self, paused: bool) -> None:
        """Ops kill switch: `UPDATE trunk_state SET paused = 1` on RDS. New calls stop
        on every pod within pause_check_s; calls already in progress finish."""
        await self._rt()
        self.db.execute("UPDATE trunk_state SET paused = ? WHERE id = 1", (1 if paused else 0,))
        self.db.commit()

    async def is_paused(self) -> bool:
        await self._rt()
        return bool(self.db.execute("SELECT paused FROM trunk_state WHERE id = 1").fetchone()[0])

    async def block_starts(self, until: datetime) -> None:
        """A 429 from the vendor pauses starts for every pod, not just the one that saw it."""
        await self._rt()
        self.db.execute(
            "UPDATE trunk_state SET blocked_until = ? WHERE id = 1"
            " AND (blocked_until IS NULL OR blocked_until < ?)",
            (until.isoformat(), until.isoformat()),
        )
        self.db.commit()

    # Writes by the call owner are fenced: they apply only if `claim` still
    # matches, so a pod that froze past its lease (and was replaced) cannot
    # overwrite the new owner's state. `claim=None` skips the fence (tests/tools).
    @staticmethod
    def _fence(claim: Optional[int]):
        return ("", ()) if claim is None else (" AND claim = ?", (claim,))

    async def record_placed(self, borrower_id: int, claim: Optional[int] = None, day=None) -> int:
        """Count an attempt only once the vendor has placed the call. The count is
        per IST day: the first attempt on a new day starts again at 1."""
        await self._rt()
        d = str(day or self.clock.now().date())
        f, fa = self._fence(claim)
        row = self.db.execute(
            "UPDATE borrowers SET attempts = CASE WHEN attempts_day = ? THEN attempts + 1 ELSE 1 END,"
            " attempts_day = ? WHERE id = ?" + f + " RETURNING attempts",
            (d, d, borrower_id) + fa,
        ).fetchone()
        self.db.commit()
        return row[0] if row else 0

    async def release(self, borrower_id: int, at: datetime, outcome: Optional[str],
                      from_status: str = "in_progress", claim: Optional[int] = None) -> bool:
        """Hand a claimed borrower back to the pool (retry later or next window)."""
        await self._rt()
        f, fa = self._fence(claim)
        cur = self.db.execute(
            "UPDATE borrowers SET status = 'pending', next_attempt_at = ?,"
            " last_outcome = COALESCE(?, last_outcome), lease_until = NULL"
            " WHERE id = ? AND status = ?" + f,
            (at.isoformat(), outcome, borrower_id, from_status) + fa,
        )
        self.db.commit()
        return cur.rowcount == 1

    # ---- writes --------------------------------------------------------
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

    async def close(self, borrower_id: int, outcome: str, claim: Optional[int] = None) -> None:
        await self._rt()
        f, fa = self._fence(claim)
        self.db.execute(
            "UPDATE borrowers SET status = 'done', last_outcome = ?, lease_until = NULL"
            " WHERE id = ? AND status = 'in_progress'" + f,
            (outcome, borrower_id) + fa,
        )
        self.db.commit()

    # ---- reporting (sync, used by sim only) ----------------------------
    def snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM borrowers").fetchall()]

    def attempts_snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM call_attempts").fetchall()]
