# Install

Two plugins and a patch series for an existing [Hermes Agent](https://github.com/NousResearch/hermes-agent)
checkout. The patch series was verified against upstream commit
`2e0157dd930767521e3f9ed1a7f61a7b59a0576d`: all eighteen patches apply in order to that tree, the
patched core compiles, and 118 tests pass on the result.

Patch `0001` is the only change to the agent core and touches four files: `agent/stop_hooks.py`
(new), `agent/turn_stop_gates.py`, `agent/turn_context.py`, `hermes_cli/plugins.py`. No patch
touches documentation trees, and none carries a compiled `__pycache__` file.

## What is in this repository

```
install.sh          one command: files, enable, patch series, keepalive, doctor
plugin/             job-ledger
plugin-quickstart/  quickstart (hermes quickstart: key, phone, done)
patches/            eighteen commits, applied in order
```

| Patch | What it is |
|---|---|
| `0001` | the only core change: a generic `pre_stop` stop gate, plus a new `agent/stop_hooks.py` and a test |
| `0002` | the job-ledger plugin: durable jobs, question parking, completion gate |
| `0003` | routes, replanning, hard stop at a human-verification wall |
| `0004` | park a job until a time and resume it from the existing scheduler |
| `0005` | installer, plain-words doctor, `hermes job-ledger resume` |
| `0006` | human takeover as the exit from a wall |
| `0007` | `hermes quickstart` |
| `0008` | the free key the owner already has first, "no card needed" on every hint |
| `0009` | no-systemd hosts: a keepalive loop instead of a unit; the takeover names the step |
| `0010` | every tool registers under its own name |
| `0011` | quickstart never picks a guard, embed or rerank id as the model |
| `0012` | the doctor checks what PID 1 is, so a healthy host is not called broken |
| `0013` | `job_block` records a real wall; a new session picks up the job waiting on the owner |
| `0014` | a challenge page is recorded from the tool result, without the model |
| `0015` | a stop reads as a handoff, not a refusal |
| `0016` | the recorder inspects `browser_exec` and logs what it sees |
| `0017` | every `browser_exec` output is scanned; the lecture is out of the injected text |
| `0018` | a call finds its job when the session and conversation ids do not line up |

## One command

```bash
tar xzf aurotrone.tar.gz && cd aurotrone
./install.sh --dry-run      # prints the plan, changes nothing
./install.sh                # files, enable, patches on a branch, keepalive, doctor
```

`--no-patch` installs the plugins only. It is safe to run twice. Where there is no user systemd it
prints a keepalive loop instead of pretending a service exists:

```bash
nohup sh -c 'while true; do hermes gateway run; sleep 5; done' >> ~/.hermes/gateway.log 2>&1 &
```

That survives a crash of the agent, not a reboot of the host.

## By hand

```bash
cd ~/.hermes/hermes-agent
git status                       # clean
git checkout -b aurotrone-job-ledger
for p in /path/to/patches/000*.patch; do git am "$p" || { git am --abort; break; }; done
# restart the gateway
```

## Verify

```bash
hermes plugins list              # job-ledger and quickstart listed
hermes job-ledger doctor         # plain words, one line per thing that can break
hermes quickstart --dry-run      # free key hints, then: key, phone, nothing written
```

Where PID 1 is not systemd, the doctor's gateway line reads like this, which is the healthy case:

```
[warn] Gateway: not running; no systemd on this box (PID 1 is not systemd), so nothing starts it at boot
       fix: nohup sh -c 'while true; do hermes gateway run; sleep 5; done' >> ~/.hermes/gateway.log 2>&1 &
```

It turns `[ok]` once that loop is running, and says `[fail]` only when systemd is PID 1 and the
unit really is missing.

In chat:

1. "Book the earliest slot tomorrow at the clinic; if the site fails, try the phone number on the
   page." Then `/job` shows a job with steps and a next step.
2. Restart the gateway, start a new chat with `/new`, say hello. The job comes back with its next
   step, and so does a job that is waiting on you: a new session adopts the one job parked on the
   owner, or a single open job. With two jobs parked it stays quiet rather than guess.
3. Ask something that needs a decision. It is recorded once, and the answer moves the job on.
4. "Stop trying" parks the job with what was tried, instead of dropping it.
5. Point it at a CAPTCHA and let it stop. Either way it stops, the wall has to be in the record:
   `sqlite3 ~/.hermes/plugin-data/job-ledger/jobs.db 'select * from walls'` names the host, the job
   shows `needs_owner`, and a later fetch of that host is refused. It tells you the site, the step
   and what to press; it does not retry, route around, sign up or look for a workaround. Say done
   and it resumes that step.

   The wall is recorded even if the agent never mentions it: the result of a navigation or a form
   action is inspected for a challenge page, and a match records the wall the same way. The log
   line names the marker that matched, so a false wall can be traced:

   ```
   job-ledger: wall recorded for book.example.com from browser_exec (cloudflare interstitial: 'cf-chl'); job job-1a2b is needs_owner
   ```

   A challenge widget on its own is not a wall, because a form can carry a recaptcha badge and
   still work; it needs a second signal in the same result, and the word "captcha" on its own
   never counts. On this Hermes version the browser is `browser_exec`, which answers
   `{"success": ..., "output": ...}`; every one of its results is scanned, and the scan reads the
   `output` field, because a navigation comes back empty and the page text arrives on the read
   call after it.

   While the detector is being trusted, every tool call logs one line
   (`job-ledger: post_tool_call browser_exec (args=['code', 'session']; result=str, 4120 chars)`),
   and a browser result that matched nothing logs the first 160 characters it scanned. Set
   `JOB_LEDGER_TRACE=0` to silence both. `register()` logs the hook names at startup, so the
   gateway log shows `post_tool_call` is live.
6. What the owner hears at that stop is a handoff: what the page wants, one line on what to do,
   and what happens when they are back. The instruction carries an example line in Hinglish
   ("Ye page verify maang raha hai. Tum ek baar kar do, phir main wahin se aage badhta hoon."),
   because that is the language it was built for. It is one string, `HANDOFF_VOICE` in
   `plugin/ledger.py`, if you want it in another language. The block itself does not change.
7. `hermes job-ledger resume` prints the open job and the line to continue it.
8. "Check the slot again in two minutes, then book it" parks the job with `job_wait`, one cron job
   fires, the run calls `job_resume`, and `job_run_end` releases the lease.

## Rollback

```bash
hermes plugins disable job-ledger; rm -rf ~/.hermes/plugins/job-ledger
hermes plugins disable quickstart; rm -rf ~/.hermes/plugins/quickstart
git checkout main && git branch -D aurotrone-job-ledger
```

`~/.hermes/plugin-data/job-ledger/jobs.db` is safe to delete; nothing else reads it.

## Known limits

- **It needs an existing Hermes install.** This is a plugin and a patch series, not an agent.
- **The takeover needs somewhere for the owner to work.** If the browser provider gives a URL, the
  handoff carries it. If it does not, the handoff is an instruction: the site, what the page asks,
  and the step it resumes from. No live-view server is bundled.
- **No boot survival without systemd.** The keepalive loop restarts a crashed gateway; it does not
  start one at boot.
- **The first real load is where imports are proven.** `hermes plugins list` names a plugin that
  failed to load, and `hermes job-ledger doctor` gives one plain line per thing that can break.
- **The challenge detector errs towards a false wall.** A page that looks like a challenge is
  treated as one, which costs the owner one page. The log line names the marker so a wrong rule can
  be narrowed.
