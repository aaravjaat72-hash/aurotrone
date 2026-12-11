# Third-party notices

This repository is MIT licensed (see `LICENSE`). The projects below are the work of other people.
Nothing here is copied source: the behaviour was read at the commits named, and reimplemented
against the Hermes plugin surface in Python. The provenance is recorded so the debt of ideas is
visible and checkable, and so anyone who later copies text from one of these projects knows where
the copyright line and permission notice have to go.

## Hermes Agent

- Repository: https://github.com/NousResearch/hermes-agent
- Commit the patch series was verified against: `2e0157dd930767521e3f9ed1a7f61a7b59a0576d`
- Licence line:

```
MIT License

Copyright (c) 2025 Nous Research

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

What was taken: the base agent this plugs into. Patch `0001` adds a `pre_stop` hook that follows
the shape of the existing `pre_verify` gate in that tree (`agent/verify_hooks.py`,
`hermes_cli/plugins.py::get_pre_verify_continue_message`). The patch is a diff against that code,
so the upstream copyright and licence cover the files it touches.

## mariagorskikh/open-instinct

- Repository: https://github.com/mariagorskikh/open-instinct
- Commit read: `2e5e71b`
- Licence line:

```
MIT License

Copyright (c) 2026 Maria Gorskikh
```

What was taken: design only, no code. Files read: `packages/core/src/state.ts`,
`packages/core/src/approvals.ts`, `packages/core/src/runtime.ts` (one durable state directory, one
queue per conversation, a parked question resumed by the owner's answer),
`packages/server/src/skills.ts` (skills loaded from a writable directory).

## Merit-Systems/OpenInstinct

- Repository: https://github.com/Merit-Systems/OpenInstinct
- Commit read: `d78cb0a`
- Licence line:

```
MIT License

Copyright (c) 2026 Merit Systems, Inc.
```

What was taken: design only, no code. Files read: `shared/workstreams/schema.ts` (a work record
with an explicit next step), `db/services/scheduled-agent-run-leases.ts` (a lease so one run owns
a scheduled job), `agent/subagents/browser-agent/lib/completion.ts` (a structured completion
contract). Note for anyone reusing that repository's code: its agent loop comes from a separate
framework dependency with its own licence, which this project does not vendor or depend on.

## samagra14/openinstinct

- Repository: https://github.com/samagra14/openinstinct
- Commit read: `bb810bc`
- Licence line:

```
MIT License

Copyright (c) 2026 OpenInstinct contributors
```

What was taken: design only, no code. Files read: `install.sh` and `config/AGENTS.md` (the shape
of an always-on agent service with a health check and a resume command).

## If text is ever copied in

The MIT terms above require the copyright notice and permission notice to travel with the copied
material. If any source or prompt text from these projects is copied into this repository later,
add its file path and the licence block above to this file in the same commit.

The same rule applies in the other direction: `plugin/THIRD_PARTY.md` records the same provenance
for the plugin on its own, so the plugin can be published separately without losing it.
