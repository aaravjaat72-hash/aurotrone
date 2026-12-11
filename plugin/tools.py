"""The model-facing tools: open, update, ask, answer, block and finish a job.

Every handler returns a JSON string and never raises (the plugin contract): a refusal comes
back as ``{"error": ...}`` with a sentence the model can act on. The interesting rules live
in :mod:`ledger`; this module is the thin, forgiving shell around them.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import planner as _planner
from . import schedule as _schedule
from .ledger import LedgerError, dump
from .store import get_ledger


def _conversation(kwargs: Dict[str, Any]) -> str:
    """Prefer the conversation id (stable across compression); fall back to the session."""
    conversation_id = str(kwargs.get("conversation_id") or "").strip()
    session_id = str(kwargs.get("session_id") or "").strip()
    ledger = get_ledger()
    if conversation_id:
        ledger.bind_session(session_id, conversation_id)
        return conversation_id
    return ledger.conversation_for(session_id) if session_id else ""


def _job_id(args: Dict[str, Any], conversation_id: str) -> str:
    explicit = str(args.get("job_id") or "").strip()
    if explicit:
        return explicit
    job = get_ledger().active_job(conversation_id)
    if job is None:
        raise LedgerError("No open job on this conversation. Call job_open first.")
    return job["job_id"]


def _steps(raw: Any) -> List[str]:
    if isinstance(raw, str):
        return [part for part in raw.split("\n") if part.strip()]
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item).strip()]
    return []


def _fail(message: str, **extra: Any) -> str:
    payload: Dict[str, Any] = {"error": message}
    payload.update(extra)
    return dump(payload)


def job_open(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    if not conversation_id:
        return _fail("No conversation id reached the tool. Call job_open from inside the chat.")
    try:
        job = get_ledger().open_job(
            conversation_id=conversation_id,
            title=str(args.get("title") or ""),
            goal=str(args.get("goal") or ""),
            steps=_steps(args.get("steps")),
            session_id=str(kwargs.get("session_id") or ""),
        )
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job, "note": "Saved. This job survives restarts; update it as you go."})


def job_status(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    ledger = get_ledger()
    explicit = str(args.get("job_id") or "").strip()
    try:
        if explicit:
            return dump({"job": ledger.snapshot(explicit)})
        jobs = ledger.open_jobs(conversation_id)
    except LedgerError as err:
        return _fail(str(err))
    if not jobs:
        return dump({"jobs": [], "note": "No open jobs on this conversation."})
    return dump({"jobs": jobs})


def job_update(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        done = args.get("done_step_seq")
        job = get_ledger().set_next_step(
            job_id,
            next_step=args.get("next_step") if args.get("next_step") is not None else None,
            done_step_seq=int(done) if done is not None else None,
            note=str(args.get("note") or ""),
        )
    except (LedgerError, TypeError, ValueError) as err:
        return _fail(str(err))
    return dump({"job": job})


def job_ask(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        result = get_ledger().ask(job_id, str(args.get("question") or ""))
    except LedgerError as err:
        return _fail(str(err))
    return dump(result)


def job_answer(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        result = get_ledger().answer(
            job_id, str(args.get("question_id") or ""), str(args.get("answer") or "")
        )
    except LedgerError as err:
        return _fail(str(err))
    return dump(result)


def job_block(args: Dict[str, Any], **kwargs: Any) -> str:
    """Park a job. A reason that names a verification, signup or auth wall is not a plain block.

    The model recognising a wall is not the layer enforcing it: if the reason reads like a wall
    it goes down the same path job_route and job_escalate use, so the wall is recorded against
    the host, the job becomes needs_owner and the host is stopped for every later call.
    """
    conversation_id = _conversation(kwargs)
    tried = args.get("tried")
    if isinstance(tried, str):
        tried = [line for line in tried.split("\n") if line.strip()]
    reason = str(args.get("reason") or "")
    try:
        job_id = _job_id(args, conversation_id)
        ledger = get_ledger()
        category = _planner.classify_failure(reason)
        if category in _WALL_CATEGORIES:
            host = str(args.get("host") or "") or _planner.host_of(reason)
            job = ledger.escalate(job_id, category, reason, host)
            for attempt in tried or []:
                ledger.record_attempt(job_id, "tried", False, str(attempt))
            job["wall"] = {"host": host, "category": category}
            job["routed"] = "wall"
        else:
            job = ledger.block(job_id, reason, tried or [])
            job["routed"] = "blocked"
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job, "owner_report": job.get("owner_report", "")})


def job_finish(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        job = get_ledger().finish(job_id, str(args.get("evidence") or ""))
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job, "note": "Closed with evidence. Answer the owner with the result."})


def job_plan(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        routes = get_ledger().plan_routes(job_id, args.get("routes"), args.get("step_seq"))
    except (LedgerError, TypeError, ValueError) as err:
        return _fail(str(err))
    return dump({"routes": routes, "note": "Try them in this order; record each with job_route."})


def job_route(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        job = get_ledger().record_route(
            job_id,
            str(args.get("route") or ""),
            args.get("result") or args.get("error") or "",
            worked=bool(args.get("worked")),
            step_seq=args.get("step_seq"),
            host=str(args.get("host") or ""),
        )
    except (LedgerError, TypeError, ValueError) as err:
        return _fail(str(err))
    return dump({"job": job, "hard_stop": bool(job.get("hard_stop")),
                 "owner_report": job.get("owner_report", "")})


def job_escalate(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        job = get_ledger().escalate(
            job_id, str(args.get("kind") or "human_verification"),
            str(args.get("detail") or ""), host=str(args.get("host") or ""),
        )
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job, "owner_report": job.get("owner_report", "")})


def job_clear_wall(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        result = get_ledger().clear_wall(str(args.get("host") or ""), job_id)
    except LedgerError as err:
        return _fail(str(err))
    return dump(result)


def job_wait(args: Dict[str, Any], **kwargs: Any) -> str:
    """Park the job until a time, and ask the scheduler for the one fire that resumes it."""
    conversation_id = _conversation(kwargs)
    ledger = get_ledger()
    try:
        job_id = _job_id(args, conversation_id)
        until = str(args.get("until") or "")
        schedule_text = _schedule.cron_schedule_for(until)
        if schedule_text is None:
            return _fail(
                "I could not read that time. Use a duration like 'in 45m' or an ISO time like "
                "'2026-12-12T09:00:00'."
            )
        job = ledger.snapshot(job_id)
        prompt = _schedule.build_resume_prompt(job)
        ok, detail = _schedule.create_one_shot(
            prompt, schedule_text, name=f"job {job_id}: {job['title']}"[:80]
        )
        job = ledger.set_wait(job_id, until, str(args.get("why") or ""), detail if ok else "")
    except LedgerError as err:
        return _fail(str(err))
    if ok:
        return dump({"job": job, "scheduled": True, "cron_job_id": detail,
                     "note": "Parked. The scheduler will resume this job; do not keep trying now."})
    return dump({
        "job": job,
        "scheduled": False,
        "scheduler_error": detail,
        "prompt": prompt,
        "schedule": schedule_text,
        "note": "The scheduler could not take it. Create the one-shot yourself with the cronjob "
                "tool using this prompt and schedule, then stop working the job.",
    })


def job_resume(args: Dict[str, Any], **kwargs: Any) -> str:
    """A scheduled run picks the job up: take the lease, bind the conversation, return the record."""
    conversation_id = _conversation(kwargs)
    ledger = get_ledger()
    owner = str(kwargs.get("session_id") or "") or "scheduled-run"
    try:
        job_id = _job_id(args, conversation_id)
        if not ledger.claim(job_id, owner, ttl_seconds=int(args.get("lease_seconds") or 900)):
            return dump({
                "claimed": False,
                "note": "Another run holds this job's lease. Do not work it; reply with one line and stop.",
            })
        job = ledger.snapshot(job_id)
        ledger.bind_session(str(kwargs.get("session_id") or ""), job["conversation_id"])
        ledger.clear_wait(job_id)
        ledger.record_run(job_id, source="cron", outcome="started", note=str(args.get("why") or ""))
        job = ledger.snapshot(job_id)
    except LedgerError as err:
        return _fail(str(err))
    return dump({"claimed": True, "job": job,
                 "note": "Lease taken. Continue from the next step; close it with job_finish or park it."})


def job_run_end(args: Dict[str, Any], **kwargs: Any) -> str:
    conversation_id = _conversation(kwargs)
    ledger = get_ledger()
    owner = str(kwargs.get("session_id") or "") or "scheduled-run"
    try:
        job_id = _job_id(args, conversation_id)
        ledger.record_run(job_id, source=str(args.get("source") or "cron"),
                          outcome=str(args.get("outcome") or "finished"),
                          note=str(args.get("note") or ""))
        ledger.release(job_id, owner)
    except LedgerError as err:
        return _fail(str(err))
    return dump({"released": True})


def job_takeover(args: Dict[str, Any], **kwargs: Any) -> str:
    """Hand the live page to the owner, hold the job, and wait."""
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        job = get_ledger().open_takeover(
            job_id,
            url=str(args.get("url") or ""),
            how=str(args.get("how") or ""),
            note=str(args.get("note") or ""),
            host=str(args.get("host") or ""),
        )
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job, "handoff": job.get("handoff", "")})


def job_takeover_done(args: Dict[str, Any], **kwargs: Any) -> str:
    """The owner is back: clear the wall for this job and continue from the step it was on."""
    conversation_id = _conversation(kwargs)
    try:
        job_id = _job_id(args, conversation_id)
        job = get_ledger().close_takeover(
            job_id, done=bool(args.get("done", True)), note=str(args.get("note") or "")
        )
    except LedgerError as err:
        return _fail(str(err))
    return dump({"job": job,
                 "note": "Resume from the next step; do not repeat steps already done."})


def _schema(name: str, description: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    parameters: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        parameters["required"] = required
    return {"name": name, "description": description, "parameters": parameters}


_JOB_ID = {"type": "string", "description": "Job id from job_open or job_status. Omit for the open job on this conversation."}

SCHEMAS: Dict[str, Dict[str, Any]] = {
    "job_open": _schema(
        "job_open",
        "Start a durable job: the work this conversation must finish. Use it for any task that "
        "takes more than one step, so the work survives a restart and is never quietly dropped. "
        "List the steps you intend to take; you can add detail as you go.",
        {
            "title": {"type": "string", "description": "Short name for the work, e.g. 'Book the 7pm table'."},
            "goal": {"type": "string", "description": "What finished looks like, in one or two sentences."},
            "steps": {
                "type": "array", "items": {"type": "string"},
                "description": "Ordered steps. The first becomes the next step.",
            },
        },
        ["title", "goal"],
    ),
    "job_status": _schema(
        "job_status",
        "Read the open jobs on this conversation: steps done and pending, the next step, questions "
        "waiting on the owner, and the recent tool attempts with their outcomes.",
        {"job_id": _JOB_ID},
        [],
    ),
    "job_update": _schema(
        "job_update",
        "Record progress: mark a step done, set the next step, or leave a note about what you learned. "
        "Call it after each meaningful step so a restart resumes in the right place.",
        {
            "job_id": _JOB_ID,
            "done_step_seq": {"type": "integer", "description": "Step number to mark done."},
            "next_step": {"type": "string", "description": "What happens next. Defaults to the first pending step."},
            "note": {"type": "string", "description": "One line on what you learned or what failed."},
        },
        [],
    ),
    "job_ask": _schema(
        "job_ask",
        "Record a question you need the owner to answer, so the job waits for it instead of dying. "
        "Asking the same question twice returns the first one instead of asking again.",
        {
            "job_id": _JOB_ID,
            "question": {"type": "string", "description": "The question, in the owner's language."},
        },
        ["question"],
    ),
    "job_answer": _schema(
        "job_answer",
        "Store the owner's answer to a question you asked, so it is never asked again.",
        {
            "job_id": _JOB_ID,
            "question_id": {"type": "string", "description": "Question id from job_ask or job_status."},
            "answer": {"type": "string", "description": "What the owner said."},
        },
        ["question_id", "answer"],
    ),
    "job_block": _schema(
        "job_block",
        "Park a job that is stuck, with the approaches you actually tried and what happened. "
        "Use it only after trying another way; it exists so the owner gets options instead of a "
        "dead end. If the reason is a verification check, a signup or a login wall, this records the "
        "wall against the host and puts the job in front of the owner, so say plainly what the page "
        "asked for.",
        {
            "job_id": _JOB_ID,
            "reason": {"type": "string", "description": "What stopped it, in one sentence."},
            "tried": {
                "type": "array", "items": {"type": "string"},
                "description": "Each approach and what happened when you tried it. Two or more unless a wall stopped you.",
            },
            "host": {"type": "string", "description": "Optional: the site that showed the wall."},
        },
        ["reason"],
    ),
    "job_finish": _schema(
        "job_finish",
        "Close a job as done. Only closes when the steps are done and there is evidence: a file path, URL, "
        "output line or confirmation that shows it worked.",
        {
            "job_id": _JOB_ID,
            "evidence": {"type": "string", "description": "What you checked that proves the work is done."},
        },
        ["evidence"],
    ),
}

# Reasons that are a wall in front of a person, not a dead end: a check only a human can pass, a
# signup the agent must not perform, or a login it has no credentials for.
_WALL_CATEGORIES = (
    _planner.HUMAN_VERIFICATION, _planner.SIGNUP_REQUIRED, _planner.AUTH_REQUIRED,
)

HANDLERS = {
    "job_open": job_open,
    "job_status": job_status,
    "job_update": job_update,
    "job_ask": job_ask,
    "job_answer": job_answer,
    "job_block": job_block,
    "job_finish": job_finish,
}

SCHEMAS["job_plan"] = _schema(
    "job_plan",
    "List the approaches available for a step, in the order you will try them: site A, then the "
    "API, then the phone number. Record each attempt with job_route so the next try is a "
    "different one, not the same one again.",
    {
        "job_id": _JOB_ID,
        "step_seq": {"type": "integer", "description": "Step number the routes belong to. Defaults to 0."},
        "routes": {
            "type": "array",
            "items": {"type": "object", "properties": {
                "name": {"type": "string", "description": "The approach, e.g. 'clinic site form'."},
                "kind": {"type": "string", "description": "Optional: web, api, phone, email, app."},
            }, "required": ["name"]},
            "description": "Approaches in the order to try them.",
        },
    },
    ["routes"],
)

SCHEMAS["job_route"] = _schema(
    "job_route",
    "Record how one route went. A dead end moves the plan to the next route. A human-verification "
    "or signup wall stops the job and puts it in front of the owner: never retry it, never look for "
    "a bypass, never create an account. Hand it over in one line: what the page wants, what he "
    "should do, what happens when he is back.",
    {
        "job_id": _JOB_ID,
        "route": {"type": "string", "description": "The route name from job_plan."},
        "result": {"type": "string", "description": "What happened: the error, the page text, the outcome."},
        "worked": {"type": "boolean", "description": "True when this route got the step done."},
        "step_seq": {"type": "integer", "description": "Step number. Defaults to 0."},
        "host": {"type": "string", "description": "Host of the page, when a wall was hit."},
    },
    ["route"],
)

SCHEMAS["job_escalate"] = _schema(
    "job_escalate",
    "Stop the job and hand it to the owner: a human-verification wall, a signup wall, or a decision "
    "that is theirs to make. Use it instead of trying another way around the same wall. The message "
    "is the handoff: what the page wants, what he should do, what happens next, in his language.",
    {
        "job_id": _JOB_ID,
        "kind": {"type": "string", "description": "human_verification, signup_required, auth_required, owner_decision."},
        "detail": {"type": "string", "description": "What the page or system asked for, exactly."},
        "host": {"type": "string", "description": "Host of the page, so the wall is remembered."},
    },
    ["kind", "detail"],
)

SCHEMAS["job_clear_wall"] = _schema(
    "job_clear_wall",
    "Clear a recorded wall for a host, after the owner has answered on this job. Clears only once "
    "there is an answer from them.",
    {
        "job_id": _JOB_ID,
        "host": {"type": "string", "description": "Host whose wall should be cleared."},
    },
    ["host"],
)

HANDLERS["job_plan"] = job_plan
HANDLERS["job_route"] = job_route
HANDLERS["job_escalate"] = job_escalate
HANDLERS["job_clear_wall"] = job_clear_wall

SCHEMAS["job_wait"] = _schema(
    "job_wait",
    "Park the job until a time and let the scheduler resume it: a retry after a cooldown, a "
    "booking window that opens tomorrow, a reply you are waiting for. Use it instead of sleeping, "
    "polling in a loop, or ending the task.",
    {
        "job_id": _JOB_ID,
        "until": {"type": "string", "description": "When to resume: 'in 45m', 'in 2h', or an ISO time."},
        "why": {"type": "string", "description": "One line on what happens then."},
    },
    ["until"],
)

SCHEMAS["job_resume"] = _schema(
    "job_resume",
    "Pick up a saved job at the start of a scheduled run: takes the job's lease and returns the "
    "full record. Only takes a job no other run is holding.",
    {
        "job_id": {"type": "string", "description": "Job id from the resume prompt."},
        "lease_seconds": {"type": "integer", "description": "How long this run holds the job. Default 900."},
    },
    ["job_id"],
)

SCHEMAS["job_run_end"] = _schema(
    "job_run_end",
    "Close out a scheduled run: record how it ended and release the job's lease.",
    {
        "job_id": _JOB_ID,
        "outcome": {"type": "string", "description": "finished, blocked, waiting or failed."},
        "note": {"type": "string", "description": "One line on what happened."},
    },
    [],
)

HANDLERS["job_wait"] = job_wait
HANDLERS["job_resume"] = job_resume
HANDLERS["job_run_end"] = job_run_end

SCHEMAS["job_takeover"] = _schema(
    "job_takeover",
    "Hand a human-verification or signup wall to the owner: park the live page for them, hold the "
    "job, and wait. Say it as a handoff in his language: what the page wants, one line on what to "
    "do, what happens when he is back.",
    {
        "job_id": _JOB_ID,
        "url": {"type": "string", "description": "Live-view URL if the browser gave one. Omit when there is none."},
        "host": {"type": "string", "description": "The site that showed the wall, so the job can clear it on return."},
        "how": {"type": "string", "description": "live_view, local_screen, or manual."},
        "note": {"type": "string", "description": "What the page asks for, and which page it is."},
    },
    [],
)

SCHEMAS["job_takeover_done"] = _schema(
    "job_takeover_done",
    "The owner says they finished the human step: clear that wall for this job and resume from the "
    "next step. Call it only when they say they are done.",
    {
        "job_id": _JOB_ID,
        "done": {"type": "boolean", "description": "True when they finished it, false when they gave up."},
        "note": {"type": "string", "description": "What they said, in one line."},
    },
    [],
)

HANDLERS["job_takeover"] = job_takeover
HANDLERS["job_takeover_done"] = job_takeover_done


__all__ = ["SCHEMAS", "HANDLERS", "job_open", "job_status", "job_update", "job_ask",
           "job_answer", "job_block", "job_finish", "job_plan", "job_route", "job_escalate",
           "job_clear_wall", "job_wait", "job_resume", "job_run_end", "job_takeover", "job_takeover_done"]
