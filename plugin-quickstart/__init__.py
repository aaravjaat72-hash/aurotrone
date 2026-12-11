"""quickstart — one screen to a working agent: a model key, a phone number, done.

Easy sign-up, kept honest: the key is checked with one real call before it is saved, the free
options are named before the prompt, nothing asks for a card, and no account is created by the
agent anywhere in the path. Account creation by the agent is a hard stop in job-ledger; this
plugin is the human path that makes it unnecessary.

    hermes quickstart                      # three prompts
    hermes quickstart --dry-run            # check the key, write nothing
    hermes quickstart --non-interactive --key ... --phone ...

Writes only through Hermes's own helpers (``save_env_value_secure`` and the model-persist
path ``hermes model`` uses), plus ``plugin-data/quickstart/owner.json`` with mode 0600.
"""

from __future__ import annotations

import logging

from . import cli as _cli

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    ctx.register_cli_command(
        "quickstart",
        "One screen: model key, phone number, done",
        _cli.register_cli,
        _cli.dispatch,
        description="Set up a model key and the owner's phone number, with no account creation",
    )
    logger.debug("quickstart registered: hermes quickstart")


__all__ = ["register"]
