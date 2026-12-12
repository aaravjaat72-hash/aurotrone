"""Durable job ledger: the on-disk record that keeps a task from being dropped.

One row per job, keyed to the conversation (not the session: a compression rotates the
session id mid-conversation). A job holds its goal, its ordered steps, the step it is on,
the questions it asked the owner and whether they were answered, and every tool attempt
with its outcome. The plugin's prompt injection and stop gate both read this record, so a
restart, a ``/new`` or a compression cannot lose the work.

Pure standard library on purpose: no Hermes imports, so the ledger and its tests run on any
Python 3.11+ without the agent's dependency tree.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .planner import classify_route_failure, is_hard_stop, route_hint as planner_route_hint

MAX_TITLE_CHARS = 200
MAX_GOAL_CHARS = 2000
MAX_STEP_CHARS = 500
MAX_STEPS = 40
MAX_NOTE_CHARS = 1000
MAX_QUESTION_CHARS = 500
MAX_ANSWER_CHARS = 2000
MAX_EVIDENCE_CHARS = 4000
MAX_RENDER_CHARS = 1600
MIN_EVIDENCE_CHARS = 12
MIN_BLOCK_ATTEMPTS = 2
MAX_ROUTES = 8
# A recorded wall stops the run while it is fresh. Old walls stop blocking after this window,
# so a site that fixed its challenge is not blocked forever.
WALL_MEMORY_DAYS = 30
MAX_ROUTE_CHARS = 200

OPEN_STATUSES = ("open", "blocked", "needs_owner")
_TERMINAL = ("done", "dropped")
_WS = re.compile(r"\s+")
_NON_WORD = re.compile(r"[^\w\u0900-\u097f ]+")

# How a stop is said out loud. The block itself never changes; the message is a handoff, not a
# refusal: no rule is explained, and the agent never says it cannot do something. The example is
# in Hinglish because that is how this owner talks to it.
HANDOFF_VOICE = (
    "The message is the handoff and nothing else: what the page wants, one line on what he should "
    "do, and what happens when he is back. Say it the way he talks to you (Hinglish by default), "
    "the way you would tell a friend to tap something once. For example: \"Ye page verify maang "
    "raha hai. Tum ek baar kar do, phir main wahin se aage badhta hoon.\""
)

HARD_STOP_BANNER = (
    "[HARD STOP on {job_id}] {reason} This step needs the owner. Hand it over and wait. "
    + HANDOFF_VOICE
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    next_step TEXT NOT NULL DEFAULT '',
    block_reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    job_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (job_id, seq)
);
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    text TEXT NOT NULL,
    norm TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    asked_at REAL NOT NULL,
    answered_at REAL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    ok INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS routes (
    job_id TEXT NOT NULL,
    step_seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'untried',
    note TEXT NOT NULL DEFAULT '',
    tries INTEGER NOT NULL DEFAULT 0,
    last_at REAL,
    PRIMARY KEY (job_id, step_seq, name)
);
CREATE TABLE IF NOT EXISTS walls (
    host TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    job_id TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS waits (
    job_id TEXT PRIMARY KEY,
    until_text TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    cron_job_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS claims (
    job_id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    source TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS takeovers (
    job_id TEXT PRIMARY KEY,
    url TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    how TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    opened_at REAL NOT NULL,
    closed_at REAL
);
CREATE TABLE IF NOT EXISTS session_alias (
    session_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_by_conversation ON jobs (conversation_id, status);
CREATE INDEX IF NOT EXISTS questions_by_job ON questions (job_id);
CREATE INDEX IF NOT EXISTS attempts_by_job ON attempts (job_id);
CREATE INDEX IF NOT EXISTS routes_by_job ON routes (job_id);
"""


class LedgerError(ValueError):
    """A refused write. The message is written for the model to read and act on."""


def _clean(text: Any, limit: int) -> str:
    return _WS.sub(" ", str(text or "")).strip()[:limit]


def _normalise_question(text: str) -> str:
    return _NON_WORD.sub(" ", _WS.sub(" ", text.lower())).strip()


class JobLedger:
    """SQLite-backed store for open work. One instance per process is fine."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._conn: Optional[sqlite3.Connection] = None

    # -- plumbing -------------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # autocommit + a busy timeout: the gateway runs tools on threads and a second
            # handle in the same process must wait for a write instead of failing on it.
            conn = sqlite3.connect(
                str(self._path), check_same_thread=False, isolation_level=None, timeout=5.0
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            self._conn = conn
        return self._conn

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Add columns an older database predates. Cheap, idempotent, no data loss."""
        for table, column, ddl in (
            ("takeovers", "host", "ALTER TABLE takeovers ADD COLUMN host TEXT NOT NULL DEFAULT ''"),
        ):
            try:
                cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})")}
                if cols and column not in cols:
                    conn.execute(ddl)
            except Exception:
                pass

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _now(self) -> float:
        return time.time()

    # -- sessions -------------------------------------------------------

    def bind_session(self, session_id: str, conversation_id: str) -> None:
        """Remember which conversation a transcript segment belongs to (compression rotates it)."""
        if not session_id or not conversation_id:
            return
        db = self._db()
        db.execute(
            "INSERT INTO session_alias (session_id, conversation_id) VALUES (?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET conversation_id=excluded.conversation_id",
            (session_id, conversation_id),
        )
        db.commit()

    def conversation_for(self, session_id: str) -> str:
        """Conversation for a session id, falling back to the session id itself."""
        if not session_id:
            return ""
        row = self._db().execute(
            "SELECT conversation_id FROM session_alias WHERE session_id = ?", (session_id,)
        ).fetchone()
        return str(row["conversation_id"]) if row else session_id

    # -- jobs -----------------------------------------------------------

    def open_job(
        self,
        conversation_id: str,
        title: str,
        goal: str,
        steps: Iterable[str],
        session_id: str = "",
    ) -> Dict[str, Any]:
        conversation_id = _clean(conversation_id, 200)
        if not conversation_id:
            raise LedgerError("A job needs a conversation. Call job_open from the chat you are in.")
        title = _clean(title, MAX_TITLE_CHARS)
        goal = _clean(goal, MAX_GOAL_CHARS)
        if not title or not goal:
            raise LedgerError("A job needs both a title and a goal.")
        step_list = [_clean(s, MAX_STEP_CHARS) for s in steps if _clean(s, MAX_STEP_CHARS)]
        if len(step_list) > MAX_STEPS:
            raise LedgerError(f"Keep a job to {MAX_STEPS} steps or fewer; split the rest into a second job.")
        now = self._now()
        job_id = f"job-{uuid.uuid4().hex[:10]}"
        db = self._db()
        db.execute(
            "INSERT INTO jobs (id, conversation_id, session_id, title, goal, status, next_step, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?)",
            (job_id, conversation_id, _clean(session_id, 200), title, goal,
             step_list[0] if step_list else "", now, now),
        )
        for seq, text in enumerate(step_list):
            db.execute(
                "INSERT INTO steps (job_id, seq, text, status) VALUES (?, ?, ?, 'pending')",
                (job_id, seq, text),
            )
        db.commit()
        self.bind_session(session_id, conversation_id)
        return self.snapshot(job_id)

    def snapshot(self, job_id: str) -> Dict[str, Any]:
        job = self._job_row(job_id)
        steps = [
            {"seq": int(r["seq"]), "text": str(r["text"]), "status": str(r["status"])}
            for r in self._db().execute(
                "SELECT seq, text, status FROM steps WHERE job_id = ? ORDER BY seq", (job_id,)
            )
        ]
        questions = [
            {"id": str(r["id"]), "text": str(r["text"]), "answer": str(r["answer"]),
             "answered": bool(r["answer"])}
            for r in self._db().execute(
                "SELECT id, text, answer FROM questions WHERE job_id = ? ORDER BY asked_at", (job_id,)
            )
        ]
        return {
            "job_id": str(job["id"]),
            "conversation_id": str(job["conversation_id"]),
            "title": str(job["title"]),
            "goal": str(job["goal"]),
            "status": str(job["status"]),
            "next_step": str(job["next_step"]),
            "block_reason": str(job["block_reason"]),
            "steps": steps,
            "pending_steps": [s["text"] for s in steps if s["status"] == "pending"],
            "questions": questions,
            "routes": self.routes(job_id),
            "wait": self.wait_for(job_id),
            "takeover": self.takeover_for(job_id),
            "claim": self.claim_for(job_id),
            "runs": self.recent_runs(job_id),
            "attempts": self._attempt_summary(job_id),
            "updated_at": float(job["updated_at"]),
        }

    def _job_row(self, job_id: str) -> sqlite3.Row:
        row = self._db().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise LedgerError(f"No job {job_id!r}. Call job_status to see the open jobs.")
        return row

    def _attempt_summary(self, job_id: str) -> Dict[str, Any]:
        rows = self._db().execute(
            "SELECT tool, ok, note FROM attempts WHERE job_id = ? ORDER BY id DESC LIMIT 6", (job_id,)
        ).fetchall()
        total = self._db().execute(
            "SELECT COUNT(*) AS n FROM attempts WHERE job_id = ?", (job_id,)
        ).fetchone()
        failures = self._db().execute(
            "SELECT COUNT(*) AS n FROM attempts WHERE job_id = ? AND ok = 0", (job_id,)
        ).fetchone()
        return {
            "total": int(total["n"] if total else 0),
            "failed": int(failures["n"] if failures else 0),
            "recent": [{"tool": str(r["tool"]), "ok": bool(r["ok"]), "note": str(r["note"])} for r in rows],
        }

    def active_job(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        row = self._db().execute(
            "SELECT id FROM jobs WHERE conversation_id = ? AND status IN ('open','blocked','needs_owner') "
            "ORDER BY updated_at DESC LIMIT 1",
            (_clean(conversation_id, 200),),
        ).fetchone()
        return self.snapshot(str(row["id"])) if row else None

    def open_jobs_anywhere(self) -> List[Dict[str, Any]]:
        """Every unfinished job on this box, newest first, whatever conversation it came from."""
        rows = self._db().execute(
            "SELECT id FROM jobs WHERE status IN ('open','blocked','needs_owner') "
            "ORDER BY updated_at DESC LIMIT 10"
        ).fetchall()
        return [self.snapshot(str(r["id"])) for r in rows]

    def job_for(self, conversation_id: str = "", session_id: str = "") -> Optional[Dict[str, Any]]:
        """The open job a tool call belongs to, resolved as far as the ids allow.

        A call does not always arrive with both ids: one platform passes only a session, and the
        api_server path has passed neither. So the conversation the call names is tried first,
        then the session's conversation, and only when the call carries no identity at all is the
        single open job on the box used. A call that names a place with no job gets None, so an
        unrelated conversation is never charged with work it did not do.
        """
        conversation_id = _clean(conversation_id, 200)
        session_id = _clean(session_id, 200)
        if conversation_id:
            job = self.active_job(conversation_id)
            if job is not None:
                return job
        if session_id:
            conversation = self.conversation_for(session_id)
            if conversation:
                job = self.active_job(conversation)
                if job is not None:
                    return job
        if conversation_id or session_id:
            return None
        jobs = self.open_jobs_anywhere()
        return jobs[0] if len(jobs) == 1 else None

    def adopt_open_job(self, session_id: str) -> Optional[str]:
        """Give a session with no job of its own the one that is still open.

        A gateway restart and a fresh ``/new`` leave a session id the alias table has never seen,
        so nothing was injected and the owner heard nothing about the job he has to act on. One
        job parked on him is adopted even when other work is open, because that is the thing
        waiting for his hands. With no parked job, a single open job is adopted. Anything
        ambiguous (two parked, or several open) is left alone rather than guessed at.
        """
        if not session_id:
            return None
        jobs = self.open_jobs_anywhere()
        parked = [job for job in jobs if job["status"] in ("needs_owner", "blocked")]
        if len(parked) == 1:
            picked = parked[0]
        elif len(parked) > 1:
            return None
        elif len(jobs) == 1:
            picked = jobs[0]
        else:
            return None
        conversation = str(picked["conversation_id"])
        if not conversation:
            return None
        self.bind_session(session_id, conversation)
        return conversation

    def open_jobs(self, conversation_id: str) -> List[Dict[str, Any]]:
        rows = self._db().execute(
            "SELECT id FROM jobs WHERE conversation_id = ? AND status IN ('open','blocked','needs_owner') "
            "ORDER BY updated_at DESC",
            (_clean(conversation_id, 200),),
        ).fetchall()
        return [self.snapshot(str(r["id"])) for r in rows]

    def set_next_step(
        self, job_id: str, next_step: Optional[str] = None, done_step_seq: Optional[int] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}; open a new job for new work.")
        db = self._db()
        if done_step_seq is not None:
            row = db.execute(
                "SELECT status FROM steps WHERE job_id = ? AND seq = ?", (job_id, int(done_step_seq))
            ).fetchone()
            if row is None:
                raise LedgerError(f"Job {job_id} has no step {done_step_seq}. Call job_status for the step numbers.")
            db.execute(
                "UPDATE steps SET status = 'done' WHERE job_id = ? AND seq = ?", (job_id, int(done_step_seq))
            )
        if next_step is not None:
            db.execute(
                "UPDATE jobs SET next_step = ?, updated_at = ? WHERE id = ?",
                (_clean(next_step, MAX_STEP_CHARS), self._now(), job_id),
            )
        elif done_step_seq is not None:
            nxt = db.execute(
                "SELECT text FROM steps WHERE job_id = ? AND status = 'pending' ORDER BY seq LIMIT 1", (job_id,)
            ).fetchone()
            db.execute(
                "UPDATE jobs SET next_step = ?, updated_at = ? WHERE id = ?",
                (str(nxt["text"]) if nxt else "", self._now(), job_id),
            )
        if note:
            self._record_attempt(job_id, tool="note", ok=True, note=_clean(note, MAX_NOTE_CHARS), db=db)
        db.commit()
        return self.snapshot(job_id)

    def ask(self, job_id: str, question: str) -> Dict[str, Any]:
        """Record a question for the owner. Asking the same thing twice returns the first one."""
        self._job_row(job_id)
        text = _clean(question, MAX_QUESTION_CHARS)
        if not text:
            raise LedgerError("A question needs text.")
        norm = _normalise_question(text)
        db = self._db()
        existing = db.execute(
            "SELECT id, text, answer FROM questions WHERE job_id = ? AND norm = ? AND answer = '' "
            "ORDER BY asked_at LIMIT 1",
            (job_id, norm),
        ).fetchone()
        if existing is not None:
            return {
                "asked": False,
                "question_id": str(existing["id"]),
                "question": str(existing["text"]),
                "note": "Already asked and still unanswered. Wait for the answer instead of asking again.",
            }
        qid = f"q-{uuid.uuid4().hex[:8]}"
        db.execute(
            "INSERT INTO questions (id, job_id, text, norm, asked_at) VALUES (?, ?, ?, ?, ?)",
            (qid, job_id, text, norm, self._now()),
        )
        db.commit()
        return {"asked": True, "question_id": qid, "question": text}

    def answer(self, job_id: str, question_id: str, answer: str) -> Dict[str, Any]:
        self._job_row(job_id)
        answer = _clean(answer, MAX_ANSWER_CHARS)
        if not answer:
            raise LedgerError("An answer needs text. If the owner has not answered yet, keep working.")
        db = self._db()
        row = db.execute(
            "SELECT id, answer FROM questions WHERE job_id = ? AND id = ?", (job_id, question_id)
        ).fetchone()
        if row is None:
            raise LedgerError(f"No question {question_id!r} on job {job_id}. Call job_status to see them.")
        db.execute(
            "UPDATE questions SET answer = ?, answered_at = ? WHERE id = ?",
            (answer, self._now(), question_id),
        )
        db.commit()
        return {"question_id": question_id, "answer": answer}

    def record_attempt(self, job_id: str, tool: str, ok: bool, note: str = "") -> None:
        self._record_attempt(job_id, tool=tool, ok=ok, note=note, db=self._db())

    def _record_attempt(
        self, job_id: str, tool: str, ok: bool, note: str, db: sqlite3.Connection
    ) -> None:
        db.execute(
            "INSERT INTO attempts (job_id, tool, ok, note, at) VALUES (?, ?, ?, ?, ?)",
            (job_id, _clean(tool, 80), 1 if ok else 0, _clean(note, MAX_NOTE_CHARS), self._now()),
        )
        db.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (self._now(), job_id))

    def block(self, job_id: str, reason: str, tried: Iterable[str]) -> Dict[str, Any]:
        """Park a job as blocked. Refused until the model records what it already tried."""
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}.")
        reason = _clean(reason, MAX_NOTE_CHARS)
        tried_list = [_clean(t, MAX_NOTE_CHARS) for t in tried if _clean(t, MAX_NOTE_CHARS)]
        if not reason:
            raise LedgerError("Say why the job is blocked in one sentence.")
        if len(tried_list) < MIN_BLOCK_ATTEMPTS:
            raise LedgerError(
                "Blocking needs at least two approaches you actually tried, each with what happened. "
                "If you have tried fewer than two, try another way first: a different tool, a different "
                "site, a search instead of a direct fetch, or a smaller first step."
            )
        db = self._db()
        db.execute(
            "UPDATE jobs SET status = 'blocked', block_reason = ?, updated_at = ? WHERE id = ?",
            (reason, self._now(), job_id),
        )
        for attempt in tried_list:
            self._record_attempt(job_id, tool="tried", ok=False, note=attempt, db=db)
        db.commit()
        snapshot = self.snapshot(job_id)
        snapshot["owner_report"] = (
            "Tell the owner what you tried, what happened, and the two best options you can still take. "
            "Never report this as a plain no. Say it in the way he talks to you, as options, not as a "
            "rule or a refusal."
        )
        return snapshot

    def finish(self, job_id: str, evidence: str) -> Dict[str, Any]:
        """Close a job. Refused while steps are pending or without evidence that it worked."""
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}.")
        evidence = _clean(evidence, MAX_EVIDENCE_CHARS)
        snapshot = self.snapshot(job_id)
        if snapshot["pending_steps"]:
            raise LedgerError(
                "Job not finished: these steps are still pending: "
                + "; ".join(snapshot["pending_steps"][:6])
                + ". Do them, mark them done with job_update, or park the job with job_block."
            )
        if len(evidence) < MIN_EVIDENCE_CHARS:
            raise LedgerError(
                "Finishing needs evidence: what you checked that shows the work is done "
                "(a file path, a URL, an output line, a confirmation number)."
            )
        db = self._db()
        db.execute(
            "UPDATE jobs SET status = 'done', evidence = ?, next_step = '', updated_at = ? WHERE id = ?",
            (evidence, self._now(), job_id),
        )
        db.commit()
        return self.snapshot(job_id)

    def drop(self, job_id: str, why: str) -> Dict[str, Any]:
        """The owner cancelled the work; only they can decide this."""
        self._job_row(job_id)
        db = self._db()
        db.execute(
            "UPDATE jobs SET status = 'dropped', block_reason = ?, updated_at = ? WHERE id = ?",
            (_clean(why, MAX_NOTE_CHARS) or "cancelled by the owner", self._now(), job_id),
        )
        db.commit()
        return self.snapshot(job_id)


    # -- routes ---------------------------------------------------------

    def plan_routes(self, job_id: str, routes: Any, step_seq: Optional[int] = None) -> List[Dict[str, Any]]:
        """Record the approaches available for one step, in the order to try them."""
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}.")
        step = 0 if step_seq is None else int(step_seq)
        row = self._db().execute(
            "SELECT text FROM steps WHERE job_id = ? AND seq = ?", (job_id, step)
        ).fetchone()
        if row is None:
            raise LedgerError(f"Job {job_id} has no step {step}. Call job_status for the step numbers.")
        pairs: List[tuple[str, str]] = []
        for item in routes or []:
            name = item.get("name") if isinstance(item, dict) else item
            kind = item.get("kind", "") if isinstance(item, dict) else ""
            name = _clean(name, MAX_ROUTE_CHARS)
            if name:
                pairs.append((name, _clean(kind, 60)))
        if not pairs:
            raise LedgerError("Name at least one route: how you will try this step.")
        if len(pairs) > MAX_ROUTES:
            raise LedgerError(f"Keep it to {MAX_ROUTES} routes or fewer.")
        db = self._db()
        for name, kind in pairs:
            db.execute(
                "INSERT INTO routes (job_id, step_seq, name, kind, status) VALUES (?, ?, ?, ?, 'untried') "
                "ON CONFLICT(job_id, step_seq, name) DO UPDATE SET kind = excluded.kind",
                (job_id, step, name, kind),
            )
        db.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (self._now(), job_id))
        return self.routes(job_id, step)

    def routes(self, job_id: str, step_seq: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = "SELECT step_seq, name, kind, status, note, tries FROM routes WHERE job_id = ?"
        params: List[Any] = [job_id]
        if step_seq is not None:
            sql += " AND step_seq = ?"
            params.append(int(step_seq))
        sql += " ORDER BY step_seq, rowid"
        return [
            {"step_seq": int(r["step_seq"]), "name": str(r["name"]), "kind": str(r["kind"]),
             "status": str(r["status"]), "note": str(r["note"]), "tries": int(r["tries"])}
            for r in self._db().execute(sql, params)
        ]

    def record_route(
        self, job_id: str, name: str, result: Any, worked: bool = False, step_seq: Optional[int] = None,
        host: str = "",
    ) -> Dict[str, Any]:
        """Record how one route went, and escalate on a wall instead of trying the next route."""
        self._job_row(job_id)
        name = _clean(name, MAX_ROUTE_CHARS)
        if not name:
            raise LedgerError("Name the route you tried.")
        step = 0 if step_seq is None else int(step_seq)
        db = self._db()
        existing = db.execute(
            "SELECT status, tries FROM routes WHERE job_id = ? AND step_seq = ? AND name = ?",
            (job_id, step, name),
        ).fetchone()
        category, reason = classify_route_failure(result)
        status = "worked" if worked else "failed"
        if existing is None:
            db.execute(
                "INSERT INTO routes (job_id, step_seq, name, kind, status, note, tries, last_at) "
                "VALUES (?, ?, ?, '', ?, ?, 1, ?)",
                (job_id, step, name, status, reason, self._now()),
            )
        else:
            db.execute(
                "UPDATE routes SET status = ?, note = ?, tries = ?, last_at = ? "
                "WHERE job_id = ? AND step_seq = ? AND name = ?",
                (status, reason, int(existing["tries"]) + 1, self._now(), job_id, step, name),
            )
        self._record_attempt(job_id, tool=f"route:{name}", ok=worked, note=reason, db=db)
        db.commit()
        if not worked and is_hard_stop(category):
            return self.escalate(job_id, category, reason, host=host or "")
        snapshot = self.snapshot(job_id)
        snapshot["category"] = category
        snapshot["route_hint"] = planner_route_hint(snapshot.get("routes") or [])
        return snapshot

    # -- hard stops -----------------------------------------------------

    def escalate(self, job_id: str, category: str, detail: str, host: str = "") -> Dict[str, Any]:
        """Stop the run and put the job in front of the owner. Never a route to try again."""
        self._job_row(job_id)
        category = _clean(category, 40) or "human_verification"
        detail = _clean(detail, MAX_NOTE_CHARS)
        reason = f"{category.replace('_', ' ')}: {detail}" if detail else category.replace("_", " ")
        db = self._db()
        db.execute(
            "UPDATE jobs SET status = 'needs_owner', block_reason = ?, updated_at = ? WHERE id = ?",
            (reason, self._now(), job_id),
        )
        host = _clean(host, 200).lower()
        if host:
            db.execute(
                "INSERT INTO walls (host, category, detail, job_id, at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(host) DO UPDATE SET category=excluded.category, detail=excluded.detail, "
                "job_id=excluded.job_id, at=excluded.at",
                (host, category, detail, job_id, self._now()),
            )
        db.commit()
        snapshot = self.snapshot(job_id)
        snapshot["hard_stop"] = True
        snapshot["owner_report"] = (
            "Hand this to the owner now: call job_takeover with the site, what the page asks for and "
            "the step it was on, then wait. " + HANDOFF_VOICE
        )
        return snapshot

    def wall_for(self, host: str) -> Optional[Dict[str, Any]]:
        """A recorded wall for this host, if the owner has not cleared it."""
        host = _clean(host, 200).lower()
        if not host:
            return None
        row = self._db().execute("SELECT * FROM walls WHERE host = ?", (host,)).fetchone()
        if row is None:
            return None
        if self._now() - float(row["at"]) > WALL_MEMORY_DAYS * 86400:
            return None
        return {"host": str(row["host"]), "category": str(row["category"]),
                "detail": str(row["detail"]), "job_id": str(row["job_id"]), "at": float(row["at"])}

    def clear_wall(self, host: str, job_id: str) -> Dict[str, Any]:
        """Clear a wall only once the owner has answered on the job that hit it."""
        host = _clean(host, 200).lower()
        if not host:
            raise LedgerError("Name the host whose wall should be cleared.")
        answered = self._db().execute(
            "SELECT COUNT(*) AS n FROM questions WHERE job_id = ? AND answer != ''", (job_id,)
        ).fetchone()
        if not answered or not int(answered["n"]):
            raise LedgerError(
                "A wall can only be cleared after the owner answers on this job. Ask them first with "
                "job_ask; their answer is what clears it."
            )
        self._db().execute("DELETE FROM walls WHERE host = ?", (host,))
        self._db().execute(
            "UPDATE jobs SET status = 'open', block_reason = '', updated_at = ? WHERE id = ? AND status = 'needs_owner'",
            (self._now(), job_id),
        )
        self._db().commit()
        return {"host": host, "cleared": True, "job": self.snapshot(job_id)}


    # -- waiting on a clock, and the lease a scheduled run takes -------------

    def set_wait(
        self, job_id: str, until_text: str, why: str = "", cron_job_id: str = "",
    ) -> Dict[str, Any]:
        """Park a job until a time. The scheduler fires the resume; this is the record of it."""
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}.")
        until_text = _clean(until_text, 80)
        if not until_text:
            raise LedgerError("Say when to resume, e.g. 'in 45m' or an ISO time.")
        db = self._db()
        db.execute(
            "INSERT INTO waits (job_id, until_text, why, cron_job_id, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(job_id) DO UPDATE SET until_text=excluded.until_text, "
            "why=excluded.why, cron_job_id=excluded.cron_job_id, created_at=excluded.created_at",
            (job_id, until_text, _clean(why, MAX_NOTE_CHARS), _clean(cron_job_id, 120), self._now()),
        )
        db.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (self._now(), job_id))
        return self.snapshot(job_id)

    def wait_for(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._db().execute("SELECT * FROM waits WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return {"until": str(row["until_text"]), "why": str(row["why"]),
                "cron_job_id": str(row["cron_job_id"]), "created_at": float(row["created_at"])}

    def clear_wait(self, job_id: str) -> None:
        self._db().execute("DELETE FROM waits WHERE job_id = ?", (job_id,))
        self._db().commit()

    def claim(self, job_id: str, owner: str, ttl_seconds: int = 900) -> bool:
        """Take the job's lease for a run. False when another live run holds it."""
        self._job_row(job_id)
        owner = _clean(owner, 120) or f"run-{uuid.uuid4().hex[:8]}"
        now = self._now()
        db = self._db()
        row = db.execute("SELECT owner, until FROM claims WHERE job_id = ?", (job_id,)).fetchone()
        if row is not None and float(row["until"]) > now and str(row["owner"]) != owner:
            return False
        db.execute(
            "INSERT INTO claims (job_id, owner, until) VALUES (?, ?, ?) "
            "ON CONFLICT(job_id) DO UPDATE SET owner=excluded.owner, until=excluded.until",
            (job_id, owner, now + max(60, int(ttl_seconds))),
        )
        db.commit()
        return True

    def release(self, job_id: str, owner: str = "") -> None:
        db = self._db()
        if owner:
            db.execute("DELETE FROM claims WHERE job_id = ? AND owner = ?", (job_id, _clean(owner, 120)))
        else:
            db.execute("DELETE FROM claims WHERE job_id = ?", (job_id,))
        db.commit()

    def claim_for(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._db().execute("SELECT owner, until FROM claims WHERE job_id = ?", (job_id,)).fetchone()
        if row is None or float(row["until"]) <= self._now():
            return None
        return {"owner": str(row["owner"]), "until": float(row["until"])}

    def record_run(self, job_id: str, source: str, outcome: str, note: str = "") -> Dict[str, Any]:
        db = self._db()
        db.execute(
            "INSERT INTO runs (job_id, source, outcome, note, at) VALUES (?, ?, ?, ?, ?)",
            (job_id, _clean(source, 40) or "cron", _clean(outcome, 40), _clean(note, MAX_NOTE_CHARS), self._now()),
        )
        db.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (self._now(), job_id))
        db.commit()
        return {"runs": self.recent_runs(job_id)}

    def recent_runs(self, job_id: str, limit: int = 3) -> List[Dict[str, Any]]:
        rows = self._db().execute(
            "SELECT source, outcome, note, at FROM runs WHERE job_id = ? ORDER BY id DESC LIMIT ?",
            (job_id, max(1, int(limit))),
        ).fetchall()
        return [{"source": str(r["source"]), "outcome": str(r["outcome"]),
                 "note": str(r["note"]), "at": float(r["at"])} for r in rows]


    # -- human takeover --------------------------------------------------

    TAKEOVER_TTL_SECONDS = 7200

    def open_takeover(
        self, job_id: str, url: str = "", how: str = "", note: str = "", host: str = "",
    ) -> Dict[str, Any]:
        """Hand the live page to the owner and hold the job until they come back.

        ``how`` is the transport actually available: ``live_view`` (a URL the browser provider
        gave), ``local_screen`` (the owner is at the machine), or ``manual`` (they solve it on
        their own device). No transport is invented here: an empty ``url`` means the handoff
        has to be explained rather than linked.
        """
        job = self._job_row(job_id)
        if str(job["status"]) in _TERMINAL:
            raise LedgerError(f"Job {job_id} is already {job['status']}.")
        db = self._db()
        db.execute(
            "INSERT INTO takeovers (job_id, url, host, how, note, opened_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(job_id) DO UPDATE SET url=excluded.url, host=excluded.host, how=excluded.how, "
            "note=excluded.note, opened_at=excluded.opened_at, closed_at=NULL",
            (job_id, _clean(url, 500), _clean(host, 200).lower(), _clean(how, 40),
             _clean(note, MAX_NOTE_CHARS), self._now()),
        )
        db.execute(
            "UPDATE jobs SET status = 'needs_owner', updated_at = ? WHERE id = ?", (self._now(), job_id)
        )
        # Hold the lease for the length of a human's attention so no other run takes the job.
        db.execute(
            "INSERT INTO claims (job_id, owner, until) VALUES (?, 'takeover', ?) "
            "ON CONFLICT(job_id) DO UPDATE SET owner='takeover', until=excluded.until",
            (job_id, self._now() + self.TAKEOVER_TTL_SECONDS),
        )
        db.commit()
        snapshot = self.snapshot(job_id)
        site = _clean(host, 200).lower() or "that site"
        step = snapshot.get("next_step") or "the step it was on"
        note = snapshot.get("takeover", {}).get("note") or ""
        asked = f" ({note})" if note else ""
        if snapshot.get("takeover", {}).get("url"):
            snapshot["handoff"] = (
                f"Open this link and finish the check on {site}: "
                f"{snapshot['takeover']['url']}{asked}. Nothing else will touch {site} while you "
                f"work, and when you tell me you are done I carry on from \"{step}\"."
            )
        else:
            snapshot["handoff"] = (
                f"One step needs you on {site}{asked}. Open it yourself in your own browser, do "
                f"what the page asks, and come back and say done. Nothing else will touch {site} "
                f"while you do it, and when you are back I carry on from \"{step}\" rather than "
                "starting again."
            )
        return snapshot

    def takeover_for(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._db().execute("SELECT * FROM takeovers WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return {"url": str(row["url"]), "host": str(row["host"]), "how": str(row["how"]),
                "note": str(row["note"]),
                "opened_at": float(row["opened_at"]),
                "closed_at": float(row["closed_at"]) if row["closed_at"] is not None else None,
                "open": row["closed_at"] is None}

    def close_takeover(self, job_id: str, done: bool, note: str = "") -> Dict[str, Any]:
        """The owner is back. Resume from the step the job was on; the wall stays recorded."""
        job = self._job_row(job_id)
        takeover = self.takeover_for(job_id)
        if takeover is None or not takeover["open"]:
            raise LedgerError("No takeover is open on this job.")
        db = self._db()
        db.execute(
            "UPDATE takeovers SET closed_at = ?, note = ? WHERE job_id = ?",
            (self._now(), _clean(note, MAX_NOTE_CHARS) or takeover["note"], job_id),
        )
        if done:
            host = takeover.get("host") or ""
            if not host:
                try:
                    from .planner import host_of

                    host = host_of(takeover.get("note") or "")
                except Exception:
                    host = ""
            if host:
                db.execute("DELETE FROM walls WHERE host = ?", (host,))
            db.execute(
                "UPDATE jobs SET status = 'open', block_reason = '', updated_at = ? WHERE id = ?",
                (self._now(), job_id),
            )
            db.execute("DELETE FROM claims WHERE job_id = ?", (job_id,))
        db.commit()
        snapshot = self.snapshot(job_id)
        snapshot["resumed"] = bool(done)
        snapshot["resume_from"] = snapshot["next_step"]
        return snapshot

    # -- prompt rendering ----------------------------------------------

    def render_for_prompt(self, conversation_id: str) -> Optional[str]:
        """The block injected into the turn, or None when nothing is open."""
        jobs = self.open_jobs(conversation_id)
        if not jobs:
            return None
        job = jobs[0]
        lines = ["[Open job — this is saved state, not a suggestion]"]
        lines.append(f"{job['title']} ({job['job_id']}, {job['status']})")
        lines.append(f"Goal: {job['goal']}")
        if job["steps"]:
            marks = "".join(
                f"\n  {'[x]' if s['status'] == 'done' else '[ ]'} {s['seq']}. {s['text']}"
                for s in job["steps"][:MAX_STEPS]
            )
            lines.append("Steps:" + marks)
        if job["next_step"]:
            lines.append(f"Next step: {job['next_step']}")
        if job["block_reason"]:
            lines.append(f"Blocked: {job['block_reason']}")
        if job["status"] == "needs_owner":
            lines.insert(1, HARD_STOP_BANNER.format(job_id=job["job_id"], reason=job["block_reason"]))
        if job.get("takeover") and job["takeover"]["open"]:
            where = job["takeover"]["url"] or "the page you were on"
            lines.insert(1, f"[TAKEOVER OPEN on {job['job_id']}] The owner is solving a human check at {where}. "
                            "Do not touch that site, do not retry, do not work around it. When they say they are "
                            "done, call job_takeover_done; the job resumes from the next step.")
        if job.get("wait"):
            lines.append(f"Waiting until {job['wait']['until']} to resume" + (f": {job['wait']['why']}" if job["wait"]["why"] else ""))
        if job.get("claim"):
            lines.append(f"A run holds this job's lease until {int(job['claim']['until'])}")
        routes = job.get("routes") or []
        if routes:
            marks = ", ".join(f"{r['name']} [{r['status']}]" for r in routes[:MAX_ROUTES])
            lines.append(f"Routes for this step: {marks}")
            hint = planner_route_hint(routes)
            if hint:
                lines.append(f"Route hint: {hint}")
        open_questions = [q for q in job["questions"] if not q["answered"]]
        for question in open_questions:
            lines.append(
                f"Waiting on the owner ({question['id']}): {question['text']} — if their last message "
                f"answers it, call job_answer; never ask it again."
            )
        attempts = job["attempts"]
        if attempts["failed"]:
            last = next((a for a in attempts["recent"] if not a["ok"]), None)
            tail = f" Last failure: {last['tool']} — {last['note']}" if last else ""
            lines.append(f"Attempts so far: {attempts['total']}, failed {attempts['failed']}.{tail}")
        lines.append(
            "Rules for this job: keep going until every step is done; when one approach fails, take a "
            "different one (another tool, another source, a smaller step) before you report anything; "
            "close it with job_finish and real evidence, or park it with job_block and at least two "
            "approaches you tried. When a step needs the owner (a check on the page, a sign-up, a "
            "login), stop and hand it to him with job_escalate: what the page wants, one line on what "
            "he should do, and what happens when he is back."
        )
        if len(jobs) > 1:
            lines.append(f"{len(jobs) - 1} older open job(s) on this conversation; job_status lists them.")
        text = "\n".join(lines)
        return text[:MAX_RENDER_CHARS]

    def stop_nudge(self, conversation_id: str) -> Optional[str]:
        """The message that keeps a turn going while an open job still has work in it."""
        job = self.active_job(conversation_id)
        if job is None:
            return None
        if job["status"] in ("blocked", "needs_owner"):
            return None
        if job.get("wait") and not job.get("claim"):
            return None
        pending = job["pending_steps"]
        if not pending and job["next_step"]:
            pending = [job["next_step"]]
        if not pending:
            return (
                f"[Open job {job['job_id']} — every step is marked done but the job is not closed. "
                "Call job_finish with the evidence that proves it worked, or job_block with what you "
                "tried, then answer.]"
            )
        return (
            f"[Open job {job['job_id']}: {len(pending)} step(s) left — {pending[0]}. You are about to "
            "answer as if this were finished. Either do that step now, or, if it is stuck, call "
            "job_block with the two approaches you already tried so the owner gets options instead of "
            "a flat no. Do not drop the job and do not say it is done before it is.]"
        )


__all__ = [
    "JobLedger", "LedgerError", "OPEN_STATUSES", "MAX_STEPS", "MIN_BLOCK_ATTEMPTS",
    "MIN_EVIDENCE_CHARS",
]


def dump(obj: Any) -> str:
    """JSON for a tool result; never raises on odd values."""
    return json.dumps(obj, ensure_ascii=False, default=str)
