"""``hermes quickstart`` — one screen: a model key, a phone number, done.

Three inputs and no account creation anywhere. The key is checked with one real call before
anything is saved, the free options are named before the prompt, and no step needs a card.
Everything is written through Hermes's own helpers so the result is exactly what
``hermes model`` would have written.

Interactive by default; ``--non-interactive --key ... --phone ...`` for scripts, with the
provider and model inferred from the key and the provider's model list.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import providers as _providers


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        home = os.environ.get("HERMES_HOME")
        return Path(home) if home else Path.home() / ".hermes"


def owner_file() -> Path:
    return hermes_home() / "plugin-data" / "quickstart" / "owner.json"


def save_owner(phone: str, provider: str, model: str) -> None:
    path = owner_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"phone": phone, "provider": provider, "model": model}, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_owner() -> Dict[str, Any]:
    try:
        return json.loads(owner_file().read_text(encoding="utf-8"))
    except Exception:
        return {}


# -- writing through Hermes -------------------------------------------------


def save_key(env_var: str, key: str) -> Tuple[bool, str]:
    """Put the key in .env with owner-only permissions, via Hermes's own writer."""
    try:
        from hermes_cli.config import save_env_value_secure  # type: ignore

        result = save_env_value_secure(env_var, key)
        return True, str(result.get("path") or ".env")
    except Exception:
        pass
    try:
        from hermes_cli.config import save_env_value  # type: ignore

        save_env_value(env_var, key)
        return True, ".env"
    except Exception as err:  # noqa: BLE001
        return False, f"{type(err).__name__}: {err}"


def save_model(model: str, provider_id: str, base_url: str = "", api_mode: str = "") -> Tuple[bool, str]:
    """Persist provider + model the way ``hermes model`` does, not by hand-writing YAML."""
    try:
        from hermes_cli.model_setup_flows_common import _persist_model  # type: ignore

        _persist_model(model, provider_id, base_url=base_url or None, api_mode=api_mode or None)
        return True, "config.yaml"
    except Exception as err:  # noqa: BLE001
        return False, f"{type(err).__name__}: {err}"


def provider_known(provider_id: str) -> bool:
    """Whether Hermes itself knows this provider id (so the model we write will resolve)."""
    try:
        from hermes_cli.auth import PROVIDER_REGISTRY  # type: ignore

        return provider_id in PROVIDER_REGISTRY
    except Exception:
        return True  # cannot check: do not block the person on our own import


# -- prompts ----------------------------------------------------------------


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("")
        raise SystemExit(1)


def _ask_secret(prompt: str) -> str:
    try:
        return getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("")
        raise SystemExit(1)


def _print_free_options() -> None:
    usable = _providers.usable()
    print("Free keys, no card:")
    for provider in usable:
        if "no card" in provider.free_hint:
            print(f"  {provider.label:<18} {provider.free_hint}")
    print("Paid keys work too, if you already have one:")
    for provider in usable:
        if "no card" not in provider.free_hint:
            print(f"  {provider.label:<18} {provider.cost_note}")
    skipped = [p for p in _providers.PROVIDERS if p not in usable]
    if skipped:
        print("Not a built-in provider here (add it with: hermes model -> custom): "
              + ", ".join(p.label for p in skipped))
    print("")


def _choose_key(args: argparse.Namespace) -> Tuple[str, _providers.Provider]:
    key = (args.key or "").strip()
    if not key:
        if args.non_interactive:
            print("--key is required with --non-interactive", file=sys.stderr)
            raise SystemExit(2)
        _print_free_options()
        print("Paste your model API key. It is stored in ~/.hermes/.env, readable only by you.")
        key = _ask_secret("key: ")
    provider = _providers.provider_by_id(args.provider) if args.provider else _providers.detect(key)
    if provider is None:
        named = ", ".join(p.id for p in _providers.PROVIDERS)
        print(
            "That key's shape does not match a provider I know (" + named + ").\n"
            "Pass --provider <id> if you are sure, or get a key from one of the links above.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return key, provider


def _check_key(provider: _providers.Provider, key: str, interactive: bool) -> Tuple[bool, str, list]:
    ok, message, models = _providers.probe(provider, key)
    if ok:
        print(f"  {provider.label}: {message}.")
        return True, message, models
    print(f"  {provider.label}: {message}.")
    if provider.free_hint:
        print(f"  {provider.free_hint}")
    if not interactive:
        return False, message, []
    again = _ask("Try another key? [y/N]: ").lower().startswith("y")
    if not again:
        return False, message, []
    return _check_key(provider, _ask_secret("key: "), interactive)


# -- the flow ---------------------------------------------------------------


def run(args: argparse.Namespace) -> int:
    print("quickstart: a model key, a phone number, done.")
    print("It does not create an account anywhere and it never asks for a card.\n")

    key, provider = _choose_key(args)
    if not _providers.known_here(provider):
        names = ", ".join(p.label for p in _providers.usable())
        print(
            f"Hermes does not list '{provider.id}' as a provider here, so a model written for it "
            f"would not resolve.\nSupported here: {names}.\nFor another provider: hermes model -> custom.",
            file=sys.stderr,
        )
        return 2

    if args.dry_run:
        print(f"would check {provider.label} with one request, then save {provider.env_var}")
    ok, message, models = _check_key(provider, key, interactive=not args.non_interactive)
    if not ok:
        print("\nNothing was saved. Fix the key and run again.", file=sys.stderr)
        return 1

    model = (args.model or "").strip() or _providers.pick_model(provider, models) or ""
    if not model:
        if args.non_interactive:
            print("--model is required when the provider returns no model list", file=sys.stderr)
            return 2
        model = _ask("model id: ")
    print(f"  model: {model}")

    phone_raw = (args.phone or "").strip()
    if not phone_raw:
        if args.non_interactive:
            print("--phone is required with --non-interactive", file=sys.stderr)
            raise SystemExit(2)
        print("\nYour phone number, with country code. It is how the agent knows it is you.")
        phone_raw = _ask("phone: ")
    phone_ok, phone = _providers.plain_phone(phone_raw)
    if not phone_ok:
        print(f"  {phone}", file=sys.stderr)
        return 2
    print(f"  phone: {phone}")

    if args.dry_run:
        print("\nWould write:")
        print(f"  .env            {provider.env_var}=<your key>")
        print(f"  config.yaml     model={model} provider={provider.id}")
        print(f"  owner.json      phone={phone}")
        return 0

    wrote_key, key_where = save_key(provider.env_var, key)
    if not wrote_key:
        print(f"Could not save the key: {key_where}", file=sys.stderr)
        return 1
    wrote_model, model_where = save_model(model, provider.id, provider.base_url, provider.api_mode)
    if not wrote_model:
        print(f"Could not save the model: {model_where}", file=sys.stderr)
        print("The key is saved. Finish with: hermes model", file=sys.stderr)
        return 1
    save_owner(phone, provider.id, model)

    print(f"\nSaved: key in {key_where}, model in {model_where}, owner in {owner_file()}")
    print("\nNext:")
    print("  1. start the agent:      hermes gateway install   (or: hermes gateway run)")
    print(f"  2. from {phone}, message the bot once and approve the pairing request")
    print("  3. check it is healthy:  hermes job-ledger doctor")
    print("\nNo account was created and no card was used.")
    return 0


def register_cli(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--key", default="", help="Model API key (omit to be prompted, hidden input)")
    parser.add_argument("--phone", default="", help="Owner phone number with country code, e.g. +12025550143")
    parser.add_argument("--provider", default="", help="Provider id, when the key's shape is ambiguous")
    parser.add_argument("--model", default="", help="Model id (default: the provider's own first match)")
    parser.add_argument("--non-interactive", action="store_true", help="No prompts; fails instead of asking")
    parser.add_argument("--dry-run", action="store_true", help="Check the key, write nothing")
    parser.set_defaults(func=dispatch)


def dispatch(args: argparse.Namespace) -> int:
    return run(args)


__all__ = ["register_cli", "dispatch", "run"]
