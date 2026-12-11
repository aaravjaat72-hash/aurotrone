"""Recognising a challenge page in the result of a navigation or a form submit.

The model noticing a wall is not the same as the layer enforcing one. This module reads the
result of a navigation, click, type or submit and answers whether the page was a challenge, and
which marker said so, so the wall can be recorded even when the model never says the word.

Precision beats recall here. A false wall costs the owner one page; a missed wall can cost him an
account. So the rules are narrow on purpose:

- Only a navigation or form action is inspected. Reading a page is not a wall.
- A page-blocking interstitial marker is enough on its own.
- A challenge widget on its own is not: a form can carry a recaptcha badge and still work, so a
  widget needs a second signal from the same result.
- The word "captcha" by itself never counts, and neither does a page that merely mentions one.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Tuple

# Tools whose result is a page the agent just navigated to or submitted. Reads, snapshots,
# screenshots and tab management are deliberately absent: they cannot hit a wall.
_NAVIGATION_WORDS = (
    "navigate", "goto", "go_to", "open", "click", "type", "press", "submit", "fill",
    "select", "check", "hover",
)
_NOT_NAVIGATION_WORDS = (
    "snapshot", "screenshot", "read", "get_text", "get_html", "text", "wait", "close",
    "tab", "console", "network", "download", "pdf",
)

# A page that is only a challenge. One hit is enough.
INTERSTITIAL: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("cloudflare interstitial", (
        "cf-chl", "challenge-platform", "cf_chl_opt", "checking your browser before accessing",
        "just a moment...", "attention required! | cloudflare",
        "enable javascript and cookies to continue",
    )),
    ("human check page", (
        "verify you are human", "please verify you are a human", "are you a robot",
        "complete the security check", "confirm you are human", "human verification",
    )),
    ("perimeterx", ("px-captcha", "access to this page has been denied")),
    ("datadome", ("geo.captcha-delivery.com", "datadome captcha")),
    ("arkose", ("arkoselabs", "funcaptcha", "press and hold")),
    ("unusual traffic", (
        "unusual traffic from your computer network", "our systems have detected unusual traffic",
        "automated queries", "automated requests",
    )),
    ("turnstile challenge", ("cf-turnstile", "challenge-running", "challenge-stage")),
)

# A challenge widget embedded in a page. Not enough alone.
WIDGET_MARKERS = (
    "g-recaptcha", "recaptcha/api2/anchor", "recaptcha/enterprise", "hcaptcha.com/1/api.js",
    "h-captcha", "cf-turnstile", "turnstile.render", "arkose", "funcaptcha", "i'm not a robot",
    "not a robot",
)

# What has to sit beside a widget marker for it to mean "this submit was blocked".
WIDGET_CONTEXT = (
    "submit", "verify", "robot", "human", "continue", "sign in", "log in", "challenge",
    "blocked", "denied",
)

_SPACE = re.compile(r"\s+")
MAX_INSPECT_CHARS = 400_000


# Hermes drives the web through one tool, ``browser_exec``, which takes Python for the
# browser-use helpers. There is no browser_navigate or browser_click to match on, so for that
# tool the decision comes from the code: an action that loads or submits a page is inspected, a
# read is not.
_EXEC_TOOL_NAMES = ("browser_exec", "browser-use", "browser_use")
_ACTION_CALLS = (
    "goto(", ".goto", "click(", ".click", "fill(", ".fill", "type(", ".type", "press(",
    ".press", "submit(", ".submit", "new_tab(", "new_page(", "goto_url", "visit(", "act(",
)
_READ_CALLS = (
    "get_text", "snapshot", "screenshot", "get_html", "read_page", "content(", "get_content",
    "evaluate(", "extract(",
)


def _exec_code(args: Any) -> str:
    if isinstance(args, dict):
        for key in ("code", "script", "python"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def inspects(tool_name: str, args: Any = None) -> bool:
    """Whether this tool's result is a page the agent navigated to or submitted.

    ``browser_exec`` is always inspected, whatever its code did. Its navigation results carry an
    empty ``output`` while the page text arrives on the next call, so gating on the code judged
    the one result that could never match and skipped the one that could.
    """
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    if name in _EXEC_TOOL_NAMES or name.endswith("_exec"):
        return True
    if not name.startswith(("browser_", "browser-", "playwright_", "page_")):
        return False
    if any(word in name for word in _NOT_NAVIGATION_WORDS):
        return False
    return any(word in name for word in _NAVIGATION_WORDS)


def _text_of(result: Any) -> str:
    """The page text a tool returned. ``browser_exec`` answers {"success": ..., "output": ...}."""
    if isinstance(result, str):
        return result[:MAX_INSPECT_CHARS]
    if isinstance(result, bytes):
        return result[:MAX_INSPECT_CHARS].decode("utf-8", "replace")
    if isinstance(result, dict):
        output = result.get("output")
        if isinstance(output, str) and output.strip():
            return output[:MAX_INSPECT_CHARS]
        parts = []
        for key, value in result.items():
            if key == "success":
                continue
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, (list, tuple)):
                parts.extend(str(item) for item in value if isinstance(item, str))
        return "\n".join(parts)[:MAX_INSPECT_CHARS]
    return str(result or "")[:MAX_INSPECT_CHARS]


def detect(tool_name: str, result: Any, args: Any = None) -> Optional[str]:
    """The matched marker, in a form a person can read, or None when this was not a challenge.

    The returned string names the signal and the text that matched, so a false wall can be traced
    in the log and the marker narrowed instead of argued about.
    """
    if not inspects(tool_name, args):
        return None
    text = _SPACE.sub(" ", _text_of(result)).lower()
    if not text.strip():
        return None
    # Our own guard messages mention challenges; never treat one as a fresh wall.
    if "job-ledger stopped this call" in text:
        return None
    for label, needles in INTERSTITIAL:
        for needle in needles:
            if needle in text:
                return f"{label}: {needle!r}"
    widget = next((marker for marker in WIDGET_MARKERS if marker in text), None)
    if widget:
        context = next((word for word in WIDGET_CONTEXT if word in text), None)
        if context:
            return f"challenge widget on a form: {widget!r} with {context!r}"
    return None


__all__ = ["detect", "inspects", "INTERSTITIAL", "WIDGET_MARKERS", "WIDGET_CONTEXT"]
