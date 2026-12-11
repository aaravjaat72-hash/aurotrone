# job-ledger

Durable jobs for ordinary chat work, so a task is not dropped, repeated or refused without
an alternative.

Hermes already keeps a lot of this: verify-on-stop for code edits, the kanban board for
background workers, approvals that park a prompt. What it had no general version of is a
record of *ordinary work in a conversation*: the goal, the steps, the one in progress, the
questions asked and whether they were answered, and what has already been tried. Without
that record, a restart, a `/new` or a context compression loses the thread, and the model
can answer "I couldn't" and end the turn.

## What it does

| Piece | Tool or hook | Effect |
|---|---|---|
| Durable job record | `job_open`, `job_update`, `job_status` | Goal, ordered steps, next step, attempts — in SQLite under `<hermes home>/plugin-data/job-ledger/`, so it survives a restart, `/new` and compression. |
| Parked question | `job_ask`, `job_answer` | A question waits for the owner instead of dying with the turn. Asking the same question again returns the first one instead of asking twice. |
| Blocker with options | `job_block` | Refused until at least two approaches are recorded with what happened, so the owner gets options instead of a plain no. |
| Completion gate | `job_finish` | Refused while steps are pending, and refused without evidence (a path, URL, output line or confirmation). |
| Turn continuation | `pre_stop` hook | While a job has steps left, the turn does not end: the model is nudged with the next step, bounded by `agent.max_pre_stop_nudges` (default 2). |
| Saved state in the turn | `pre_llm_call` hook | The open job is injected into each turn, so the model starts from the record, not from what survived compression. |
| Attempt log | `post_tool_call` hook | Every tool call and its outcome is recorded against the job. |
| Compression remap | `post_compaction` hook | Keeps the job reachable after the session id rotates. |
| Routes and replanning | `job_plan`, `job_route` | The approaches for a step, in order. A dead end marks that route failed and names the next one; a failure is classified (dead page, rate limit, transient, auth) so the next try is a different kind of try. |
| Hard stop | `job_escalate`, `pre_tool_call` guard | A human-verification or signup wall stops the job, remembers the host, and blocks further network calls at it until the owner answers. |
| Human takeover | `job_takeover`, `job_takeover_done` | The exit from a wall: park the live page for the owner, hold the lease so no other run takes the job, wait, and on their return resume from the step it was on. The wall stays on the record. |
| Waiting | `job_wait` | Parks a job until a time ("in 45m", an ISO time) and asks the existing Hermes scheduler for one fire that resumes it. No sleeping, no polling loop, no dropped task. |
| Scheduled resume | `job_resume`, `job_run_end` | The fired run takes the job's lease, binds itself to the job's conversation so the record is in context, and releases the lease when it ends. A second run cannot take a leased job. |
| Visibility | `/job` | Lists the open jobs for a person to read. |
| CLI | `hermes job-ledger status\|doctor\|resume` | Status of the open work, a plain-words doctor (will tasks keep running?), and the record plus the line that continues it. |
| One-command setup | `install.sh` | Copies the plugin, enables it, applies the patch series on a branch if a checkout is beside it, installs the gateway service, and runs the doctor. Idempotent, `--dry-run` available. |

## Doctor, resume and install

`hermes job-ledger doctor` answers one question in plain words: will the work keep running?
It checks the plugin files and that it is enabled, that the job store is writable, that the
gateway service is installed, active **and enabled at boot**, that the scheduler has ticked,
what is open, what is waiting on a person, and which sites recorded a wall. Each problem
comes with the command that fixes it, and the exit code is non-zero when something would
stop tasks from running.

`hermes job-ledger resume [id]` prints the record and the exact line to paste into the chat
to continue. It is a CLI verb, not `/resume`: Hermes already owns `/resume` for session
transcripts.

`install.sh` does the whole box in one command: files, enable, the patch series on a branch
(only when a checkout sits beside the script), the gateway service, linger, then the doctor.
No Docker, no new package, no paid service, and it is safe to run twice.

## Hard stops

A CAPTCHA, "verify you are human", Cloudflare/Turnstile challenge or a signup wall is **not**
a puzzle to solve. The job stops:

- `job_route` classifies the failure and, for a wall, marks the job `needs_owner` and records
  the host;
- the stop gate stops nudging, so the agent is not pushed towards another route;
- the turn's injected block carries a hard-stop banner: do not retry, do not switch routes for
  the same goal, do not use another identity, do not look for a bypass;
- `pre_tool_call` blocks network calls while the job waits, and blocks any later call to a
  host with a recorded wall, in any conversation;
- the wall clears only when the owner answers on that job (`job_clear_wall` refuses until
  then). Recorded walls stop blocking after 30 days.

### What he hears

The stop is a handoff, not a refusal. The message is what the page wants, one line on what he
should do, and what happens when he is back, in the way he talks to the agent (Hinglish by
default): *"Ye page verify maang raha hai. Tum ek baar kar do, phir main wahin se aage badhta
hoon."* The model never explains the rule, never argues about it and never says it cannot do
something. The block itself is unchanged: no bypass, no extension, no alternate identity.

### The exit from a wall: a human takeover

Stopping is only half of it; the job has to get moving again. `job_takeover` parks the live
page for the owner, holds the job's lease for two hours so no scheduled run takes it, and
returns the handoff text:

- with a live-view URL (the browser provider gave one): send the link, the owner finishes the
  check in the same session that holds the cookies, and nothing else on that host runs meanwhile;
- without one: no link is invented. The tool says so and tells the model to name the page and
  wait. A takeover that needs a live view needs a transport that has one.

When the owner says they are done, `job_takeover_done` clears that host's block for the job,
releases the lease and resumes from the step the job was on. The takeover row stays on the
record with what was asked and what they said.

The rule exists because a bot that "learns" to get past these walls will also sign up for
accounts nobody authorised. Signing up is the owner's decision, never a step the agent takes.

## Waiting and the scheduler

Hermes's cron already handles ticks, locks, missed runs, interrupted executions and delivery;
this plugin adds only the link from a job to a run:

- `job_wait` records the wait and asks `cron.jobs.create_job` for one fire (`repeat=1`). The
  prompt it writes is self-contained: goal, steps with done/TODO, the next step, open
  questions, open routes, and the instruction to call `job_resume` first.
- If the scheduler cannot be imported or refuses the schedule, the tool still parks the job and
  hands back the prompt and schedule to create with the built-in `cronjob` tool.
- `job_resume` takes a 15-minute lease, clears the wait, binds the run's session to the job's
  conversation (so the injected block appears in later turns of that run) and records the run.
- `job_run_end` records the outcome and releases the lease.

A waiting job is not nudged by the stop gate: waiting is a state, not a failure.

## Requirements

- Hermes with the `pre_stop` hook. That hook is a small generic addition to the stop gates
  (`agent/stop_gates`); without it the tools and the injection still work, but a turn can
  still end with steps left. Install the plugin alone and the behaviour degrades quietly.
- Nothing else: no API key, no network, no new package. Standard library SQLite only.

## Install

```bash
cp -r plugins/job-ledger ~/.hermes/plugins/
hermes plugins enable job-ledger
```

Restart Hermes (or the gateway). Check it loaded with `hermes plugins list`.

Config, all optional, in `config.yaml`:

```yaml
agent:
  max_pre_stop_nudges: 2     # 0 disables the stop gate, keeps everything else
plugins:
  entries:
    job-ledger:
      settings:
        max_stop_nudges: 2   # the plugin's own copy of the budget
```

Kill switch: `JOB_LEDGER_DISABLE=1` in the environment.

## Design notes

- The conversation, not the session, owns a job: compression rotates `session_id`, and
  `conversation_id` does not change. `session_alias` maps the segments.
- The record is a hint to the model, never an authorization. It cannot spend money, send a
  message or widen a permission.
- Everything is bounded: 40 steps, 200-char titles, 1600-char prompt injection, six recent
  attempts in the injection, two nudges per turn.
- Every refusal is written for the model to act on: it says what is missing and what to do
  next, never just "no".

## Tests

`tests/plugins/test_job_ledger_plugin.py` covers the ledger state machine, the question
dedupe, the two-attempt blocker, the completion gate, the prompt rendering and the hook
wiring.
