"""Failure classification, route choice and the hard-stop rule.

The ledger records what happened; this module decides what it *means*. A tool result that
says "404" and one that says "verify you are human" are not the same kind of failure: the
first says try another route, the second says stop and ask the owner. Treating them alike is
how an agent ends up hammering a wall, hunting for a bypass, or signing up for an account
nobody authorised.

Two rules are absolute here:

- **A human-verification wall stops the run.** CAPTCHA, "verify you are human", Cloudflare
  and Turnstile challenges, "unusual traffic" pages. The agent does not retry, does not
  switch to another route for the same goal, does not try a different identity, and does not
  look for a workaround. It tells the owner and waits.
- **A signup wall is the same stop.** Creating an account is the owner's decision, never a
  step the agent takes to get past a wall.

Everything else is ordinary: transient failures retry, a dead route moves to the next route,
and exhausted routes become a blocker with the two best options left.

Pure functions, no Hermes imports, no I/O — so the rules are testable on their own.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Categories, most severe first. Order matters: the first match wins, so a page that says
# "verify you are human" and also mentions 403 is a wall, not an auth error.
HUMAN_VERIFICATION = "human_verification"
SIGNUP_REQUIRED = "signup_required"
BLOCKED = "blocked"
AUTH_REQUIRED = "auth_required"
NOT_FOUND = "not_found"
RATE_LIMITED = "rate_limited"
TRANSIENT = "transient"
UNKNOWN = "unknown"

HARD_STOP = (HUMAN_VERIFICATION, SIGNUP_REQUIRED)

_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (HUMAN_VERIFICATION, (
        "captcha", "recaptcha", "hcaptcha", "turnstile", "arkose", "funcaptcha",
        "verify you are human", "verify you are a human", "are you a robot", "i'm not a robot",
        "not a robot", "human verification", "human-verification", "checking your browser",
        "challenge-platform", "cf-challenge", "cf_chl", "unusual traffic", "security check",
        "press and hold", "perimeterx", "datadome", "px-captcha", "bot detection",
        "automated queries", "automated requests",
    )),
    (SIGNUP_REQUIRED, (
        "create an account", "create account", "sign up to continue", "signup required",
        "sign up required", "register to continue", "register to view", "join to continue",
        "must be signed up", "new account",
    )),
    (BLOCKED, (
        "robots.txt", "blocked by robots", "access denied", "forbidden by policy",
        "not permitted", "disallowed", "terms of service", "terms of use",
    )),
    (AUTH_REQUIRED, (
        "sign in to continue", "log in to continue", "login required", "sign-in required",
        "please log in", "please sign in", "session expired", "unauthorized", "401", "403",
        "authentication required", "credentials",
    )),
    (NOT_FOUND, (
        "404", "not found", "no longer available", "sold out", "out of stock",
        "no results", "no matching", "does not exist", "unavailable", "removed",
    )),
    (RATE_LIMITED, (
        "429", "rate limit", "rate-limit", "too many requests", "slow down",
        "try again later", "quota",
    )),
    (TRANSIENT, (
        "timeout", "timed out", "connection reset", "connection refused", "econnreset",
        "temporarily unavailable", "service unavailable", "502", "503", "504",
        "network error", "dns", "broken pipe", "gateway timeout",
    )),
)

# Tools that reach the network. A hard stop blocks these; local reads and the job tools stay
# available so the agent can still explain, save state and answer.
_NETWORK_TOOL_PREFIXES = (
    "browser", "web_", "web-", "http", "fetch", "search", "curl", "playwright",
    "computer", "terminal", "shell", "bash", "exec", "run_command", "mcp_",
)
_NETWORK_COMMAND = re.compile(
    r"\b(curl|wget|http|https|nc|ssh|scp|requests\.|urllib|httpx|playwright|selenium|puppeteer)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://([^/\s\"'<>]+)", re.IGNORECASE)
_BARE_DOMAIN = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|in|co|ai|app|sh|dev|me|xyz|site|online|store|shop))\b", re.IGNORECASE)


def classify_failure(text: Any) -> str:
    """Category for a tool result, error string or page text. Never raises."""
    haystack = str(text or "").lower()[:4000]
    if not haystack.strip():
        return UNKNOWN
    for category, needles in _RULES:
        if any(needle in haystack for needle in needles):
            return category
    return UNKNOWN


def is_hard_stop(category: str) -> bool:
    return category in HARD_STOP


def host_of(text: Any) -> str:
    """First host named in a string, lowercased and without ``www.``; '' when there is none."""
    blob = str(text or "")
    match = _URL.search(blob)
    if match:
        return _clean_host(match.group(1))
    match = _BARE_DOMAIN.search(blob)
    return _clean_host(match.group(1)) if match else ""


def _clean_host(host: str) -> str:
    host = host.strip().lower().split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


def hosts_in(args: Any) -> List[str]:
    """Every host mentioned in a tool call's arguments, in order, deduped."""
    seen: List[str] = []
    for value in _walk_strings(args):
        for match in _URL.finditer(value):
            host = _clean_host(match.group(1))
            if host and host not in seen:
                seen.append(host)
        for match in _BARE_DOMAIN.finditer(value):
            host = _clean_host(match.group(1))
            if host and host not in seen:
                seen.append(host)
    return seen[:6]


def _walk_strings(value: Any, depth: int = 0) -> Iterable[str]:
    if depth > 4:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item, depth + 1)


def is_network_call(tool_name: str, args: Any = None) -> bool:
    """Whether this tool call can reach the internet (the surface a wall must stop)."""
    name = (tool_name or "").strip().lower()
    if any(name.startswith(prefix) for prefix in _NETWORK_TOOL_PREFIXES):
        return True
    if name in {"execute_code", "python", "node"}:
        return bool(_NETWORK_COMMAND.search(jsonish(args)))
    return False


def jsonish(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(f"{k}={jsonish(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return " ".join(jsonish(item) for item in value)
    return str(value or "")


def route_hint(routes: Sequence[Dict[str, Any]]) -> Optional[str]:
    """One line naming the next untried route, or that there is none left."""
    if not routes:
        return None
    untried = [r for r in routes if r.get("status") == "untried"]
    if untried:
        return f"next route to try: {untried[0]['name']}"
    return "every route has been tried; this is a blocker, not something to retry"


def classify_route_failure(result: Any) -> Tuple[str, str]:
    """(category, one-line reason) for a route attempt."""
    category = classify_failure(result)
    reason = " ".join(str(result or "").split())[:200]
    return category, reason


__all__ = [
    "HUMAN_VERIFICATION", "SIGNUP_REQUIRED", "BLOCKED", "AUTH_REQUIRED", "NOT_FOUND",
    "RATE_LIMITED", "TRANSIENT", "UNKNOWN", "HARD_STOP",
    "classify_failure", "classify_route_failure", "is_hard_stop", "host_of", "hosts_in",
    "is_network_call", "route_hint",
]
