# Aurotrone

A behaviour layer for [Hermes Agent](https://github.com/NousResearch/hermes-agent). It makes an
agent finish what it starts: work is written down, a turn cannot end with steps left, a dead
approach is replaced by another one, and a step that needs a human is handed to the owner instead
of being retried or argued about.

Two plugins and one small core change. Nothing else. No hosted service, no database server, no
account, no paid dependency: state is one SQLite file next to the agent's home.

## What it does

| | |
|---|---|
| **Jobs survive** | `job_open` writes the goal, the steps and the next step to disk. A restart, a new chat or a context compression loses nothing: the open job is injected into the next turn. |
| **A turn cannot end early** | A `pre_stop` gate keeps the turn alive while the job still has pending steps, bounded so it cannot loop. This is the one change to the core, as a patch series. |
| **One approach failing is not the end** | `job_route` records each attempt, classifies the failure, and moves to the next route instead of repeating the one that just failed. |
| **Questions are asked once** | `job_ask` refuses a duplicate open question; the answer is stored on the job and injected from then on. |
| **Done means proven** | `job_finish` refuses while steps are pending and refuses without evidence: a file path, a URL, an output line, a confirmation. |
| **Stuck is a handoff, not a "no"** | `job_block` needs the approaches actually tried and turns them into options for the owner. |
| **A wall is recorded by the layer** | A verification, signup or login wall sets the job to `needs_owner`, writes the host to a `walls` table, and stops network calls to that host. Recorded from the tool result too, so it fires whether or not the model says anything. |
| **The owner takes the step** | `job_takeover` parks the job, holds its lease, and returns a handoff: the site, what the page wants, and the step it resumes from. |
| **Waiting is scheduled** | `job_wait` parks the job until a time and resumes it from the scheduler Hermes already has, rather than sleeping or polling. |
| **Sign-up is one screen** | `hermes quickstart` takes a model key and a phone number, checks the key against the provider, picks a model that can hold a conversation, and writes the config. `--dry-run` and `--non-interactive` included. |

## What it does not do

- **It needs an existing Hermes install.** This is a plugin and a patch series for that agent, not
  an agent on its own.
- **It does not create accounts.** Signing up for something is the owner's decision; the layer
  stops and hands it over.
- **It does not bypass verification walls.** No CAPTCHA solving, no extension, no stealth browser,
  no alternate identity, no disposable number or mail, and no workaround. It records the wall and
  gives it to the person in front of the machine.
- **It does not solve anything on the owner's behalf at a wall.** The takeover hands the step over
  and waits; it does not drive the page while the owner is on it.
- **It is not a hosted service.** There is no server to run and nothing to pay for. If the box has
  no systemd, the installer prints a keepalive loop instead of pretending a service exists.

## Install

```bash
tar xzf aurotrone.tar.gz && cd aurotrone
./install.sh --dry-run     # print the plan, change nothing
./install.sh               # plugins, enable, patch series, keepalive, doctor
```

`--no-patch` installs the plugins only. `INSTALL.md` has the by-hand steps, the rollback, and what
to check on a real box. Read it before the first run: the patch series touches four files of the
agent core.

## How it works

- **Hooks.** `pre_llm_call` injects the open job; `post_tool_call` records the attempt and reads
  the result for a challenge page; `pre_tool_call` stops a call to a host with a recorded wall;
  `pre_stop` keeps the turn alive; `post_compaction` keeps the job reachable when compression
  rotates the session id.
- **State.** One SQLite file: jobs, steps, routes, attempts, questions, walls, waits, claims, runs,
  takeovers and session aliases.
- **The one core change.** A generic `pre_stop` hook, so a plugin can keep a turn going. The
  `hermes_cli/plugins.py` surface and `agent/stop_hooks.py` are the whole of it; the rest of the
  series is the plugin and its tests.

## Tests

`tests/plugins/` and `tests/agent/test_stop_hooks.py` in the patch series: 118 tests, standard
library only. They cover the ledger, the planner and its hard stops, the scheduler bridge, the
CLI and doctor, the takeover, the challenge detector, quickstart, and the stop gate. Six smoke
scripts were used during development; the repository ships the unit tests.

## Layout

```
plugin/             job-ledger: jobs, routes, walls, takeover, scheduler bridge, doctor
plugin-quickstart/  hermes quickstart: key, phone, done
patches/            the patch series, in order, against a Hermes checkout
install.sh          one command: files, enable, patches, keepalive, doctor
INSTALL.md          by-hand install, rollback, what to check
THIRD_PARTY.md      attribution and provenance
LICENSE             MIT
```

## Licence

MIT. See `LICENSE`. Attribution for the projects this was designed from, with the exact copyright
lines, is in `THIRD_PARTY.md`.
