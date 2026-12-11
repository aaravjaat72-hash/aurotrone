"""Provider knowledge for quickstart: which key is which, is it alive, and what is free.

One table, five providers, each with the probe that proves a key works and a plain statement
of what it costs. Nothing here writes config; the CLI does that through Hermes's own helpers.

Rules this file keeps:

- A key is identified by its shape, then confirmed by a real call. Nothing is trusted because
  it looks right.
- A provider that needs credit says so, with the free alternative named in the same line.
  No card is ever asked for here.
- Nothing creates an account. Every hint points at the provider's own key page, which the
  person opens themselves.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

TIMEOUT_SECONDS = 12
_USER_AGENT = "hermes-quickstart/1.0"


@dataclass(frozen=True)
class Provider:
    id: str                      # Hermes provider id, checked against PROVIDER_REGISTRY at runtime
    label: str
    env_var: str                 # where the key goes in .env
    prefixes: Tuple[str, ...]    # key shapes, most specific first
    probe_url: str               # one GET that proves the key
    probe_headers: Tuple[Tuple[str, str], ...] = ()
    probe_query: str = ""        # appended as ?key=... when the API takes the key in the URL
    models_path: Tuple[str, ...] = ()   # where model ids live in the probe response
    free_hint: str = ""
    cost_note: str = ""
    base_url: str = ""
    api_mode: str = ""
    prefer_model: Tuple[str, ...] = field(default_factory=tuple)  # substrings, in order


PROVIDERS: Tuple[Provider, ...] = (
    Provider(
        id="nvidia",
        label="NVIDIA NIM",
        env_var="NVIDIA_API_KEY",
        prefixes=("nvapi-",),
        probe_url="https://integrate.api.nvidia.com/v1/models",
        probe_headers=(("Authorization", "Bearer {key}"),),
        models_path=("data",),
        free_hint="free API key, no card needed: https://build.nvidia.com",
        cost_note="free credits to start; a card is needed after they run out",
        base_url="https://integrate.api.nvidia.com/v1",
        api_mode="chat_completions",
        prefer_model=("llama", "qwen"),
    ),
    Provider(
        id="openrouter",
        label="OpenRouter",
        env_var="OPENROUTER_API_KEY",
        prefixes=("sk-or-",),
        probe_url="https://openrouter.ai/api/v1/key",
        probe_headers=(("Authorization", "Bearer {key}"),),
        models_path=(),
        free_hint="free models, no card needed: https://openrouter.ai/keys",
        cost_note="free models cost nothing; paid models need credit on the account",
        base_url="https://openrouter.ai/api/v1",
        api_mode="chat_completions",
        prefer_model=(":free",),
    ),
    Provider(
        id="gemini",
        label="Google AI Studio",
        env_var="GEMINI_API_KEY",
        prefixes=("AIza",),
        probe_url="https://generativelanguage.googleapis.com/v1beta/models",
        probe_query="key",
        models_path=("models",),
        free_hint="free tier, no card needed: https://aistudio.google.com/apikey",
        cost_note="free tier covers ordinary use; heavy use hits a rate limit, not a bill",
        prefer_model=("flash",),
    ),
    Provider(
        id="groq",
        label="Groq",
        env_var="GROQ_API_KEY",
        prefixes=("gsk_",),
        probe_url="https://api.groq.com/openai/v1/models",
        probe_headers=(("Authorization", "Bearer {key}"),),
        models_path=("data",),
        free_hint="free tier, no card needed: https://console.groq.com/keys",
        cost_note="free tier with rate limits; no card needed to start",
        base_url="https://api.groq.com/openai/v1",
        api_mode="chat_completions",
        prefer_model=("llama", "qwen", "mixtral"),
    ),
    Provider(
        id="huggingface",
        label="Hugging Face",
        env_var="HF_TOKEN",
        prefixes=("hf_",),
        probe_url="https://router.huggingface.co/v1/models",
        probe_headers=(("Authorization", "Bearer {key}"),),
        models_path=("data",),
        free_hint="free monthly credits, no card needed: https://huggingface.co/settings/tokens",
        cost_note="free tier with monthly credits; no card to start",
        base_url="https://router.huggingface.co/v1",
        api_mode="chat_completions",
        prefer_model=("qwen", "llama"),
    ),
    Provider(
        id="anthropic",
        label="Anthropic",
        env_var="ANTHROPIC_API_KEY",
        prefixes=("sk-ant-",),
        probe_url="https://api.anthropic.com/v1/models",
        probe_headers=(("x-api-key", "{key}"), ("anthropic-version", "2023-06-01")),
        models_path=("data",),
        free_hint="this one needs credit on the account; the free path is Google AI Studio or Groq",
        cost_note="paid per token; a card is required on the account",
        prefer_model=("sonnet", "haiku"),
    ),
    Provider(
        id="openai-api",
        label="OpenAI",
        env_var="OPENAI_API_KEY",
        prefixes=("sk-proj-", "sk-"),
        probe_url="https://api.openai.com/v1/models",
        probe_headers=(("Authorization", "Bearer {key}"),),
        models_path=("data",),
        free_hint="this one needs credit on the account; the free path is Google AI Studio or Groq",
        cost_note="paid per token; a card is required on the account",
        prefer_model=("gpt-4o-mini", "gpt-4o"),
    ),
)


def detect(key: str) -> Optional[Provider]:
    """The provider a key's shape points at, most specific prefix first."""
    value = (key or "").strip()
    if not value:
        return None
    for provider in PROVIDERS:
        if any(value.startswith(prefix) for prefix in provider.prefixes):
            return provider
    return None


def provider_by_id(provider_id: str) -> Optional[Provider]:
    wanted = (provider_id or "").strip().lower()
    for provider in PROVIDERS:
        if provider.id == wanted:
            return provider
    return None


def known_here(provider: "Provider") -> bool:
    """Whether Hermes itself knows this provider id, so what we write will resolve.

    OpenRouter is special-cased inside Hermes (it is not in PROVIDER_REGISTRY), so it counts
    as known. When the registry cannot be imported we do not block the person on our own
    import failing.
    """
    if provider.id == "openrouter":
        return True
    try:
        from hermes_cli.auth import PROVIDER_REGISTRY  # type: ignore

        return provider.id in PROVIDER_REGISTRY
    except Exception:
        return True


def usable() -> List[Provider]:
    return [p for p in PROVIDERS if known_here(p)]


def free_options() -> List[Provider]:
    """Providers with a no-card path, in table order: the one the owner already has first."""
    return [p for p in usable() if "no card" in p.free_hint]


def _request(provider: Provider, key: str) -> urllib.request.Request:
    url = provider.probe_url
    if provider.probe_query:
        url = f"{url}?{provider.probe_query}={urllib.parse.quote(key)}"
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    for name, template in provider.probe_headers:
        headers[name] = template.format(key=key)
    return urllib.request.Request(url, headers=headers, method="GET")


def _explain_http_error(code: int) -> str:
    if code in (401, 403):
        return "the key was rejected (wrong key, revoked, or not for this provider)"
    if code == 429:
        return "the key works but is rate limited right now"
    if code == 402:
        return "the key works but the account has no credit"
    if code >= 500:
        return f"the provider is having trouble ({code}); try again in a minute"
    return f"the provider answered {code}"


def probe(provider: Provider, key: str, opener: Any = None) -> Tuple[bool, str, List[str]]:
    """(ok, plain-words message, model ids). Never raises; the message is what a person reads."""
    opener = opener or urllib.request.urlopen
    try:
        with opener(_request(provider, key), timeout=TIMEOUT_SECONDS) as response:
            raw = response.read(200_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return False, _explain_http_error(int(err.code)), []
    except urllib.error.URLError as err:
        return False, f"this machine could not reach {provider.label} ({err.reason})", []
    except Exception as err:  # noqa: BLE001 - any transport problem is the same answer
        return False, f"this machine could not reach {provider.label} ({type(err).__name__})", []
    models: List[str] = []
    try:
        data = json.loads(raw)
        node: Any = data
        for part in provider.models_path:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    ident = item.get("id") or item.get("name") or ""
                    if isinstance(ident, str) and ident:
                        models.append(ident.replace("models/", "", 1))
    except Exception:
        models = []
    return True, "the key works", models


# Ids that answer one narrow question and cannot hold a conversation: safety classifiers,
# embedding models, rerankers. Picking one gives a config that looks fine and answers nothing.
NOT_A_CHAT_MODEL = ("guard", "embed", "rerank", "classifier", "moderation", "reward-model")


def usable_model(model: str) -> bool:
    """False for the ids in NOT_A_CHAT_MODEL."""
    low = model.lower()
    return not any(part in low for part in NOT_A_CHAT_MODEL)


def pick_model(provider: Provider, models: List[str]) -> Optional[str]:
    """The first usable model whose id matches this provider's preference, else the first usable one.

    Usable means it can hold a conversation: guard, nemoguard, embed and rerank ids are skipped
    before any preference match, so a llama-family classifier never wins on the family name.
    Returns None when the provider offered nothing usable, so the caller asks instead of
    writing a config that cannot answer.
    """
    usable = [model for model in models if usable_model(model)]
    if not usable:
        return None
    for needle in provider.prefer_model:
        for model in usable:
            if needle in model:
                return model
    for model in usable:
        if "instruct" in model.lower() or "chat" in model.lower():
            return model
    return usable[0]


def plain_phone(value: str) -> Tuple[bool, str]:
    """A phone number we can recognise: + and 8 to 15 digits. Returns (ok, cleaned-or-reason)."""
    cleaned = "".join(ch for ch in str(value or "").strip() if ch.isdigit() or ch == "+")
    digits = cleaned.lstrip("+")
    if not cleaned.startswith("+"):
        return False, "start with + and the country code, e.g. +12025550143"
    if not digits.isdigit() or not 8 <= len(digits) <= 15:
        return False, "that does not look like a full number; use + and the country code"
    return True, cleaned


__all__ = ["Provider", "PROVIDERS", "detect", "provider_by_id", "free_options", "usable",
           "known_here", "probe", "pick_model", "plain_phone", "usable_model"]
