"""``hermes job-ledger ...`` — status, a plain-words doctor, and resume.

Three verbs, all about one question: will the work I handed over still be running, and if not,
what exactly is broken? The doctor checks the small number of things that actually stop this
stack on a self-hosted box, and every line says what to do about it.

The job-resume verb is a CLI command, not a ``/resume`` slash command: Hermes already owns
``/resume`` for session transcripts. ``/job`` is the in-chat view.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from .store import get_ledger, ledger_path

OK = "ok"
WARN = "warn"
FAIL = "fail"

_LEVEL_ORDER = {OK: 0, WARN: 1, FAIL: 2}


@dataclass
class Check:
    level: str
    title: str
    detail: str
    fix: str = ""


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        home = os.environ.get("HERMES_HOME")
        return Path(home) if home else Path.home() / ".hermes"


# -- individual checks ---------------------------------------------------


def check_plugin_enabled(home: Path) -> Check:
    installed = home / "plugins" / "job-ledger" / "plugin.yaml"
    if not installed.exists():
        return Check(FAIL, "Plugin files", f"not found at {installed}",
                     "copy the plugin directory into ~/.hermes/plugins/job-ledger")
    config = home / "config.yaml"
    enabled: Optional[List[str]] = None
    try:
        import hermes_yaml as yaml  # type: ignore

        data = yaml.safe_load(config.read_text(encoding="utf-8")) if config.exists() else {}
        plugins = (data or {}).get("plugins") or {}
        raw = plugins.get("enabled") if isinstance(plugins, dict) else None
        if isinstance(raw, list):
            enabled = [str(item) for item in raw]
    except Exception:
        enabled = None
    if enabled is not None and "job-ledger" not in enabled and "*" not in enabled:
        return Check(FAIL, "Plugin enabled", "installed but not in plugins.enabled",
                     "hermes plugins enable job-ledger")
    return Check(OK, "Plugin enabled", "installed" + ("" if enabled is None else ", enabled"))


def check_ledger(home: Path) -> Check:
    path = ledger_path()
    try:
        ledger = get_ledger()
        ledger.bind_session("doctor-probe", "doctor-probe")
        ledger.conversation_for("doctor-probe")
    except Exception as err:  # noqa: BLE001 - the reason is the message
        return Check(FAIL, "Job store", f"cannot use {path}: {type(err).__name__}: {err}",
                     "check the disk is writable and not full; delete the file to start fresh")
    return Check(OK, "Job store", str(path))


KEEPALIVE = ("nohup sh -c 'while true; do hermes gateway run; sleep 5; done' "
             ">> ~/.hermes/gateway.log 2>&1 &")


def pid1_is_systemd() -> bool:
    """True when systemd is PID 1, which is the only case where a user unit can run."""
    try:
        return Path("/proc/1/comm").read_text(encoding="utf-8").strip() == "systemd"
    except Exception:
        return bool(shutil.which("systemctl")) and _systemd_user_available()


def keepalive_running() -> bool:
    """True when a hermes gateway process is up, however it was started."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except Exception:
            continue
        if "hermes" in cmd and "gateway" in cmd and "run" in cmd:
            return True
    return False


def check_service(home: Path) -> Check:
    unit = home.parent / ".config" / "systemd" / "user" / "hermes-gateway.service"
    if not pid1_is_systemd():
        # No systemd as PID 1 (tini in a container, for example): there is no unit to install and
        # no boot hook, so the question is only whether the keepalive loop is up right now.
        note = "no systemd on this box (PID 1 is not systemd), so nothing starts it at boot"
        if keepalive_running():
            return Check(OK, "Gateway", "running under a keepalive loop; " + note)
        return Check(WARN, "Gateway", "not running; " + note, KEEPALIVE)
    if not shutil.which("systemctl") or not _systemd_user_available():
        return Check(WARN, "Gateway", "systemctl is here but no user bus answers; " + KEEPALIVE)
    if not unit.exists():
        return Check(FAIL, "Gateway service", "hermes-gateway.service is not installed",
                     "hermes gateway install")
    state = _systemctl("is-active")
    boot = _systemctl("is-enabled")
    if state != "active":
        return Check(FAIL, "Gateway service", f"installed but {state or 'unknown'}",
                     "systemctl --user restart hermes-gateway")
    if boot not in ("enabled", "static"):
        return Check(WARN, "Gateway service", f"running now, but {boot or 'not enabled'} at boot",
                     "systemctl --user enable hermes-gateway (and: loginctl enable-linger $USER)")
    return Check(OK, "Gateway service", "active and starts at boot")


def _systemd_user_available() -> bool:
    try:
        out = subprocess.run(["systemctl", "--user", "is-system-running"],
                             capture_output=True, text=True, timeout=5, check=False)
        return out.returncode == 0 or (out.stdout or "").strip() in ("degraded", "starting")
    except Exception:
        return False


def _systemctl(verb: str) -> str:
    try:
        out = subprocess.run(
            ["systemctl", "--user", verb, "hermes-gateway"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return (out.stdout or out.stderr or "").strip().splitlines()[0] if (out.stdout or out.stderr) else ""
    except Exception:
        return ""


def check_scheduler(home: Path) -> Check:
    jobs_file = home / "cron" / "jobs.json"
    if not jobs_file.exists():
        return Check(OK, "Scheduler", "no scheduled jobs yet (nothing has been parked)")
    age = max(0, int(time.time() - jobs_file.stat().st_mtime))
    try:
        jobs = json.loads(jobs_file.read_text(encoding="utf-8"))
        count = len(jobs) if isinstance(jobs, list) else len((jobs or {}).get("jobs") or [])
    except Exception:
        count = 0
    human = f"{age // 3600}h ago" if age >= 3600 else f"{age // 60}m ago"
    if age > 7 * 86400 and count:
        return Check(WARN, "Scheduler", f"{count} job(s), last change {human}",
                     "if you expected a run by now: hermes cron list")
    return Check(OK, "Scheduler", f"{count} job(s), last change {human}")


def check_work(home: Path) -> List[Check]:
    checks: List[Check] = []
    try:
        ledger = get_ledger()
        rows = ledger._db().execute(  # noqa: SLF001 - the doctor reads the store directly
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        ).fetchall()
        counts = {str(r["status"]): int(r["n"]) for r in rows}
    except Exception:
        return checks
    open_n = counts.get("open", 0) + counts.get("blocked", 0) + counts.get("needs_owner", 0)
    if open_n:
        checks.append(Check(OK, "Open work", f"{open_n} job(s) still open",
                            "hermes job-ledger status for the list"))
    if counts.get("needs_owner"):
        checks.append(Check(WARN, "Waiting on you",
                            f"{counts['needs_owner']} job(s) stopped for a human step",
                            "hermes job-ledger status, then answer in chat"))
    return checks


def check_walls(home: Path) -> Check:
    try:
        rows = get_ledger()._db().execute("SELECT host, category FROM walls").fetchall()  # noqa: SLF001
    except Exception:
        return Check(OK, "Walls", "none recorded")
    if not rows:
        return Check(OK, "Walls", "none recorded")
    hosts = ", ".join(f"{r['host']} ({str(r['category']).replace('_', ' ')})" for r in rows[:4])
    return Check(WARN, "Walls", f"{len(rows)} site(s) asked for a human check: {hosts}",
                 "answer the question in chat to clear one")


CHECKS: tuple[Callable[[Path], object], ...] = (
    check_plugin_enabled, check_ledger, check_service, check_scheduler, check_walls,
)


def run_checks(home: Optional[Path] = None) -> List[Check]:
    home = home or hermes_home()
    checks: List[Check] = []
    for check in CHECKS:
        try:
            result = check(home)
        except Exception as err:  # noqa: BLE001 - a broken check is a finding, not a crash
            checks.append(Check(FAIL, check.__name__, f"the check itself failed: {err}", ""))
            continue
        if isinstance(result, list):
            checks.extend(result)
        else:
            checks.append(result)  # type: ignore[arg-type]
    checks.extend(check_work(home))
    return checks


def overall(checks: List[Check]) -> str:
    level = OK
    for check in checks:
        if _LEVEL_ORDER.get(check.level, 0) > _LEVEL_ORDER[level]:
            level = check.level
    return level


def format_report(checks: List[Check]) -> str:
    """Plain lines: what is fine, what is broken, and the command that fixes it."""
    marks = {OK: "[ok]  ", WARN: "[warn]", FAIL: "[fail]"}
    lines = []
    for check in checks:
        lines.append(f"{marks.get(check.level, '[?]   ')} {check.title}: {check.detail}")
        if check.fix and check.level != OK:
            lines.append(f"        fix: {check.fix}")
    worst = overall(checks)
    summary = {
        OK: "Everything needed for tasks to keep running is in place.",
        WARN: "It will run, with the warnings above.",
        FAIL: "Something above stops tasks from running. Fix that line first.",
    }[worst]
    lines += ["", summary]
    return "\n".join(lines)


# -- verbs ---------------------------------------------------------------


def _cmd_status(args: argparse.Namespace) -> int:
    ledger = get_ledger()
    rows = ledger._db().execute(  # noqa: SLF001
        "SELECT id, title, status, next_step, updated_at FROM jobs "
        "WHERE status IN ('open','blocked','needs_owner') ORDER BY updated_at DESC LIMIT 50"
    ).fetchall()
    if not rows:
        print("No open jobs.")
        return 0
    for row in rows:
        job = ledger.snapshot(str(row["id"]))
        extra = []
        if job.get("wait"):
            extra.append(f"waiting until {job['wait']['until']}")
        if job.get("claim"):
            extra.append("a run holds it")
        if job["pending_steps"]:
            extra.append(f"{len(job['pending_steps'])} step(s) left")
        print(f"{job['job_id']}  [{job['status']}]  {job['title']}")
        if job["next_step"]:
            print(f"    next: {job['next_step']}")
        if job.get("block_reason"):
            print(f"    why:  {job['block_reason']}")
        if extra:
            print(f"    {', '.join(extra)}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks = run_checks()
    print(format_report(checks))
    return 0 if overall(checks) != FAIL else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    ledger = get_ledger()
    job_id = str(args.job_id or "").strip()
    if not job_id:
        rows = ledger._db().execute(  # noqa: SLF001
            "SELECT id FROM jobs WHERE status IN ('open','blocked','needs_owner') "
            "ORDER BY updated_at DESC LIMIT 1"
        ).fetchall()
        if not rows:
            print("No open job to resume.")
            return 1
        job_id = str(rows[0]["id"])
    try:
        job = ledger.snapshot(job_id)
    except Exception as err:  # noqa: BLE001
        print(f"No job {job_id}: {err}", file=sys.stderr)
        return 1
    print(f"{job['title']}  [{job['status']}]  {job['job_id']}")
    print(f"goal: {job['goal']}")
    for step in job["steps"]:
        print(f"  {'[x]' if step['status'] == 'done' else '[ ]'} {step['seq']}. {step['text']}")
    if job["next_step"]:
        print(f"next: {job['next_step']}")
    for question in job["questions"]:
        state = f"answered: {question['answer']}" if question["answered"] else "waiting on you"
        print(f"question {question['id']}: {question['text']} ({state})")
    print("")
    print(f'Paste this into the chat to continue: Continue job {job["job_id"]}')
    return 0


def register_cli(parser: argparse.ArgumentParser) -> None:
    """Wire up ``hermes job-ledger ...``."""
    subs = parser.add_subparsers(dest="job_ledger_command", required=False)
    subs.add_parser("status", help="Open jobs, with the next step and anything waiting")
    subs.add_parser("doctor", help="Plain-words check: will tasks keep running?")
    p_resume = subs.add_parser("resume", help="Show a job and the line that continues it")
    p_resume.add_argument("job_id", nargs="?", default=None, help="Job id (default: the most recent)")
    parser.set_defaults(func=dispatch)


def dispatch(args: argparse.Namespace) -> int:
    sub = getattr(args, "job_ledger_command", None)
    handler = {None: _cmd_status, "status": _cmd_status, "doctor": _cmd_doctor,
               "resume": _cmd_resume}.get(sub)
    if handler is None:
        print(f"unknown subcommand: {sub}", file=sys.stderr)
        return 2
    return handler(args)


__all__ = ["register_cli", "dispatch", "run_checks", "format_report", "overall", "Check"]
