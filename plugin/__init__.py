"""job-ledger — durable jobs, parked questions, a completion gate, and a stop gate.

The problem this solves: a chat agent can drop a half-finished task. It answers "I couldn't"
and the turn ends; a restart, a ``/new`` or a context compression erases what was left; the
same question gets asked twice; a refusal arrives with no alternative. Hermes already has
strong pieces here (verify-on-stop for code edits, the kanban board for background workers,
approvals that park a prompt). What it has no general version of is a *record of ordinary
work in a chat*: the goal, the steps, the one in progress, the questions asked and answered,
and what has already been tried.

This plugin keeps that record on disk and uses it three ways:

- ``pre_llm_call`` injects the open job into the turn, so the model starts from the saved
  state instead of from whatever survived the last compression;
- ``post_tool_call`` records each attempt and its outcome, so "what did I already try" is a
  fact rather than a guess;
- ``pre_stop`` refuses to let a turn end while the job still has steps, unless the model
  parks it with two real attempts recorded. The hook is generic (see the core change in
  ``agent/turn_stop_gates.py``); any plugin can use it, and it costs nothing when unused.

Tools: ``job_open``, ``job_status``, ``job_update``, ``job_ask``, ``job_answer``,
``job_block``, ``job_finish``. Slash command: ``/job`` lists the open jobs.

Kill switch: ``JOB_LEDGER_DISABLE=1``. Stop-gate budget: ``agent.max_pre_stop_nudges``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

from . import cli as _cli
from . import planner as _planner
from . import tools as _tools
from . import walls as _walls
from .store import get_ledger

logger = logging.getLogger(__name__)

_TRUTHY = {"1", "true", "yes", "on"}
_FALSEY = {"0", "false", "no", "off"}
_FAILURE_MARKERS = ('"error"', "Error:", "error:", "Traceback (most recent call last)")


def _disabled() -> bool:
    return os.environ.get("JOB_LEDGER_DISABLE", "").lower() in _TRUTHY


def _trace() -> bool:
    return os.environ.get("JOB_LEDGER_TRACE", "1").lower() not in _FALSEY


def _conversation_of(session_id: str = "", conversation_id: str = "") -> str:
    ledger = get_ledger()
    if conversation_id:
        ledger.bind_session(session_id, conversation_id)
        return conversation_id
    return ledger.conversation_for(session_id) if session_id else ""


def _looks_failed(result: Any) -> bool:
    if not isinstance(result, str):
        return False
    head = result[:400]
    return any(marker in head for marker in _FAILURE_MARKERS)


def _on_pre_llm_call(
    session_id: str = "", conversation_id: str = "", **_: Any
) -> Optional[Dict[str, str]]:
    """Inject the open job into this turn. The message is saved state, not a new instruction."""
    if _disabled():
        return None
    try:
        conversation = _conversation_of(session_id, conversation_id)
        ledger = get_ledger()
        context = ledger.render_for_prompt(conversation) if conversation else None
        if not context and not conversation_id:
            # A new session after a restart knows no conversation. The job waiting on the owner
            # is the one thing that has to survive that, so it is adopted and injected.
            adopted = ledger.adopt_open_job(session_id)
            if adopted:
                conversation = adopted
                context = ledger.render_for_prompt(adopted)
    except Exception:
        logger.debug("job-ledger: pre_llm_call context failed", exc_info=True)
        return None
    return {"context": context} if context else None


def _on_post_tool_call(
    tool_name: str = "", args: Any = None, result: Any = None,
    session_id: str = "", conversation_id: str = "", **_: Any,
) -> None:
    """Record the attempt against the open job, and any challenge page the layer itself saw."""
    if _disabled() or tool_name.startswith("job_"):
        return
    # Proof-of-life line, on by default while the detector is being trusted on a real box: it
    # shows the hook fired, the tool name the browser really uses, and the shape of what came
    # back. JOB_LEDGER_TRACE=0 turns it off once that is settled.
    if _trace():
        logger.warning(
            "job-ledger: post_tool_call %s (args=%s; result=%s, %d chars)",
            tool_name,
            sorted(args) if isinstance(args, dict) else type(args).__name__,
            type(result).__name__,
            len(str(result or "")),
        )
    try:
        conversation = _conversation_of(session_id, conversation_id)
        ledger = get_ledger()
        job = ledger.job_for(conversation_id or conversation, session_id)
        if job is not None:
            ok = not _looks_failed(result)
            note = "" if ok else str(result)[:300]
            ledger.record_attempt(job["job_id"], tool_name, ok, note)
    except Exception:
        logger.debug("job-ledger: post_tool_call record failed", exc_info=True)

    _note_challenge(tool_name, args, result, session_id, conversation_id)


def _note_challenge(
    tool_name: str, args: Any, result: Any, session_id: str, conversation_id: str,
) -> None:
    """Record a challenge page the layer itself recognised, not one the model reported.

    Only a navigation or a form submit is inspected, and only for the open job: a wall with no
    job behind it could not be cleared, so it is logged and left alone.
    """
    try:
        inspected = _walls.inspects(tool_name, args)
        signal = _walls.detect(tool_name, result, args)
        if not signal:
            # Evidence for the next proof: says whether the matcher ran at all, and what it read.
            if _trace() and str(tool_name).startswith(("browser", "page_", "playwright")):
                head = " ".join(str(result or "").split())[:160]
                logger.warning(
                    "job-ledger: no challenge in %s result (inspected=%s; %d chars): %s",
                    tool_name, inspected, len(str(result or "")), head,
                )
            return
        conversation = _conversation_of(session_id, conversation_id)
        ledger = get_ledger()
        job = ledger.job_for(conversation_id or conversation, session_id)
        hosts = _planner.hosts_in(args)
        host = hosts[0] if hosts else _planner.host_of(result)
        if job is None:
            logger.warning(
                "job-ledger: challenge on %s during %s (%s); no open job for session=%r "
                "conversation=%r resolved=%r",
                host or "an unnamed host", tool_name, signal,
                session_id, conversation_id, conversation,
            )
            return
        if job["status"] == "needs_owner" and ledger.wall_for(host):
            return
        detail = f"{tool_name} came back with a challenge page ({signal})"
        ledger.escalate(job["job_id"], _planner.HUMAN_VERIFICATION, detail, host)
        logger.warning(
            "job-ledger: wall recorded for %s from %s (%s); job %s is needs_owner",
            host or "an unnamed host", tool_name, signal, job["job_id"],
        )
    except Exception:
        logger.debug("job-ledger: challenge detection failed", exc_info=True)


def _on_pre_tool_call(
    tool_name: str = "", args: Any = None, session_id: str = "", conversation_id: str = "", **_: Any,
) -> Optional[Dict[str, str]]:
    """Stop a run that is waiting on the owner, and remember a wall instead of testing it again."""
    if _disabled():
        return None
    try:
        ledger = get_ledger()
        conversation = _conversation_of(session_id, conversation_id)
        job = ledger.job_for(conversation_id or conversation, session_id)
        if job is not None and job["status"] == "needs_owner" and _planner.is_network_call(tool_name, args):
            takeover = job.get("takeover") or {}
            if takeover.get("open"):
                message = (
                    f"job-ledger stopped this call: the owner is solving a human check for job "
                    f"{job['job_id']} at {takeover.get('url') or 'the page you were on'}. Wait for "
                    "them; call job_takeover_done when they say they are done."
                )
            else:
                message = (
                    f"job-ledger stopped this call: job {job['job_id']} is waiting on the owner "
                    f"({job['block_reason']}). This is the owner's step. Do not retry it, do not "
                    "change route for the same goal, do not use another identity or account, and do "
                    "not look for a bypass. If the page can be handed over, call job_takeover; "
                    "otherwise hand it over in one line: what the page wants, what he should do, and "
                    "what happens when he is back."
                )
            return {"action": "block", "message": message}
        for host in _planner.hosts_in(args):
            wall = ledger.wall_for(host)
            if wall is None:
                continue
            return {
                "action": "block",
                "message": (
                    f"job-ledger stopped this call: {host} showed a "
                    f"{wall['category'].replace('_', ' ')} wall on job {wall['job_id']}. That is the "
                    "owner's step, not something to try again, route around or sign up for. Ask them "
                    "with job_ask and wait; their answer clears the wall."
                ),
            }
    except Exception:
        logger.debug("job-ledger: pre_tool_call check failed", exc_info=True)
        return None
    return None


def _on_pre_stop(
    session_id: str = "", final_response: Any = "", attempt: int = 0, max_attempts: int = 0,
    conversation_id: str = "", **_: Any,
) -> Optional[Dict[str, str]]:
    """Keep the turn alive while an open job still has steps (bounded, off by config)."""
    if _disabled():
        return None
    try:
        if max_attempts and int(attempt) >= int(max_attempts):
            return None
        conversation = _conversation_of(session_id, conversation_id)
        if not conversation:
            return None
        nudge = get_ledger().stop_nudge(conversation)
    except Exception:
        logger.debug("job-ledger: pre_stop check failed", exc_info=True)
        return None
    return {"action": "continue", "message": nudge} if nudge else None


def _on_post_compaction(
    session_id: str = "", old_session_id: str = "", **_: Any
) -> None:
    """Compression rotates the session id; keep the job reachable from the new one."""
    if _disabled() or not session_id:
        return
    try:
        ledger = get_ledger()
        conversation = ledger.conversation_for(old_session_id) if old_session_id else ""
        if conversation and conversation != old_session_id:
            ledger.bind_session(session_id, conversation)
    except Exception:
        logger.debug("job-ledger: post_compaction remap failed", exc_info=True)


def _job_command(raw_args: str = "", **_: Any) -> str:
    """``/job`` — list the open jobs, so a person can see the record too."""
    try:
        session_id = os.environ.get("HERMES_SESSION_ID", "")
        conversation = _conversation_of(session_id)
        jobs = get_ledger().open_jobs(conversation) if conversation else []
    except Exception as err:
        return f"job-ledger: {err}"
    if not jobs:
        return "No open jobs."
    lines = []
    for job in jobs:
        pending = len(job["pending_steps"])
        lines.append(f"{job['job_id']} [{job['status']}] {job['title']} — {pending} step(s) left")
        if job["next_step"]:
            lines.append(f"  next: {job['next_step']}")
    return "\n".join(lines)


def register(ctx) -> None:
    for name, schema in _tools.SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="jobs",
            schema=schema,
            handler=_tools.HANDLERS[name],
            description=schema["description"],
            emoji="\U0001f4cc",  # pushpin
        )
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("pre_stop", _on_pre_stop)
    ctx.register_hook("post_compaction", _on_post_compaction)
    ctx.register_command("job", _job_command, description="Show the open jobs on this conversation")
    ctx.register_cli_command(
        "job-ledger",
        "Durable jobs: status, doctor, resume",
        _cli.register_cli,
        _cli.dispatch,
        description="Inspect and resume the jobs this agent is carrying",
    )
    # One line at startup, so the gateway log itself shows the hooks that are live. If
    # post_tool_call is missing here, no amount of marker work will record a wall.
    logger.info(
        "job-ledger registered: %d tools, hooks %s, /job, hermes job-ledger",
        len(_tools.SCHEMAS),
        ", ".join(("pre_llm_call", "pre_tool_call", "post_tool_call", "pre_stop", "post_compaction")),
    )


__all__ = ["register"]
