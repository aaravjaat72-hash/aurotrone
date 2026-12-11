# Third-party notices — job-ledger

This plugin is original code written for Aurotrone, released under the MIT licence that
covers this repository (Hermes Agent, Copyright (c) 2025 Nous Research).

**No source code was copied from the repositories it was designed from.** Their behaviour
was read and reimplemented against the Hermes plugin surface; the provenance below is
recorded so the debt of ideas is visible and can be checked.

| Repository | Licence | What was taken |
|---|---|---|
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | MIT, Copyright (c) 2025 Nous Research | The base agent this plugin extends. The `pre_stop` stop gate follows the shape of the existing `pre_verify` gate (`agent/verify_hooks.py`, `hermes_cli/plugins.py` `get_pre_verify_continue_message`) in this same tree. |
| [mariagorskikh/open-instinct](https://github.com/mariagorskikh/open-instinct) | MIT, Copyright (c) 2026 Maria Gorskikh | Design only: one durable state directory, one queue per conversation, parked questions resumed by the owner's answer (`packages/core/src/{state,approvals,runtime}.ts`), skills loaded from a writable directory (`packages/server/src/skills.ts`). |
| [Merit-Systems/OpenInstinct](https://github.com/Merit-Systems/OpenInstinct) | MIT, Copyright (c) 2026 Merit Systems, Inc. | Design only: a workstream record with an explicit next step and conflict-safe revisions (`shared/workstreams/schema.ts`), scheduled-run leases (`db/services/scheduled-agent-run-leases.ts`), and a structured completion contract for a worker (`agent/subagents/browser-agent/lib/completion.ts`). |
| [samagra14/openinstinct](https://github.com/samagra14/openinstinct) | MIT, Copyright (c) 2026 OpenInstinct contributors | Design only: the shape of an always-on agent service with a health check and a resume command (`install.sh`, `config/AGENTS.md`). |

If any text from those repositories is later copied into this plugin, its copyright line and
permission notice must move into this file with the copied file named.
