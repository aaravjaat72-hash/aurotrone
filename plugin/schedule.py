"""The bridge to Hermes's scheduler: turn a waiting job into a one-shot cron run.

Hermes already has the scheduler — ticks, locks, missed-run handling, interrupted-execution
recovery, delivery. Nothing here duplicates it. What was missing is the link in the other
direction: a scheduled run starts in a fresh session with no chat context, so it could not
resume a *job*. This module builds the self-contained prompt, normalises the wait, and asks
the existing scheduler for one fire.

Pure functions for the parsing and the prompt (testable), one guarded import for the create.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

_DURATION = re.compile(r"^\s*in\s+(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\s*$", re.I)
_ISO = re.compile(r"^\s*(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?)\s*$")
_UNIT = {"m": "m", "min": "m", "mins": "m", "minute": "m", "minutes": "m",
         "h": "h", "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
         "d": "d", "day": "d", "days": "d"}


def cron_schedule_for(wait: str) -> Optional[str]:
    """A schedule string the cron tool accepts, or None when the wait cannot be read.

    Durations become ``in 45m`` (the scheduler resolves them against its own clock), an
    absolute local time stays as it is.
    """
    text = str(wait or "").strip()
    if not text:
        return None
    match = _DURATION.match(text)
    if match:
        amount, unit = int(match.group(1)), _UNIT[match.group(2).lower()]
        if amount <= 0:
            return None
        return f"in {amount}{unit}"
    match = _ISO.match(text)
    if match:
        return match.group(1).replace(" ", "T")
    return None


def build_resume_prompt(job: Dict[str, Any]) -> str:
    """The self-contained prompt for the scheduled run that resumes this job."""
    lines = [
        f"[Resume saved job {job['job_id']}] {job['title']}",
        "",
        f"Goal: {job['goal']}",
    ]
    steps = job.get("steps") or []
    if steps:
        marks = "; ".join(
            f"{s['seq']}. {'done' if s['status'] == 'done' else 'TODO'} {s['text']}" for s in steps[:40]
        )
        lines.append(f"Steps: {marks}")
    if job.get("next_step"):
        lines.append(f"Next step: {job['next_step']}")
    open_questions = [q for q in (job.get("questions") or []) if not q.get("answered")]
    for question in open_questions:
        lines.append(f"Waiting on the owner ({question['id']}): {question['text']} — do not ask it again.")
    routes = [r for r in (job.get("routes") or []) if r.get("status") != "worked"]
    if routes:
        lines.append("Routes still open: " + ", ".join(r["name"] for r in routes[:8]))
    lines += [
        "",
        f"First call job_resume with job_id \"{job['job_id']}\". It returns the full record and takes "
        "the job's lease; if it says another run is working this job, reply with one line and stop.",
        "Then continue from the next step. Do not repeat steps marked done, do not ask a question "
        "that already has an answer, and if a page asks for a human check, stop and tell the owner "
        "with job_escalate instead of finding another way.",
    ]
    return "\n".join(lines)


def create_one_shot(prompt: str, schedule: str, name: str = "") -> Tuple[bool, str]:
    """Ask Hermes's scheduler for one fire. (ok, cron job id or error text).

    Guarded on purpose: a plugin must keep working if the scheduler module moves, so a failed
    import returns the reason instead of raising.
    """
    try:
        from cron.jobs import create_job  # type: ignore
    except Exception as err:  # noqa: BLE001 - any import problem degrades to the fallback
        return False, f"scheduler unavailable ({type(err).__name__}: {err})"
    try:
        job = create_job(prompt=prompt, schedule=schedule, name=name or None, repeat=1)
    except Exception as err:  # noqa: BLE001 - a bad schedule must not take the turn down
        return False, f"scheduler refused the job ({type(err).__name__}: {err})"
    if isinstance(job, dict):
        job_id = str(job.get("id") or job.get("job_id") or "")
        return (True, job_id) if job_id else (True, "created")
    return True, "created"


__all__ = ["cron_schedule_for", "build_resume_prompt", "create_one_shot"]
