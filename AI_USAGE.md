# AI usage

> Drafted by Claude from the session log at my request. The facts come from the log; the reflection is mine.

## Tooling
- **Model:** Claude Opus 5.5
- **Harness:** Claude Code CLI on WSL2, starting in plan mode
- **IDE:** VS Code (Pylance, SonarQube)
- **Config:** no `CLAUDE.md` or `AGENTS.md`; no MCPs used
- **Time:** about 3h40m in total: ~2h in the agent session (20:22–22:26, per the transcript) and ~1h40m outside it. Breakdown: pre-plan 30m, planning 30m, build 32m, review 1h, testing 38m, docs 30m. *(Side note: after the main session, a separate branched session was used only to polish and review the repo: docs, transcript and one test fix, no new features.)*

## Process
- **Plan first:** [`docs/PLAN.md`](docs/PLAN.md) (decisions, data model, API, failure handling, cuts). I answered every open question before any code was written.
- **Build:** one step at a time, each tested and committed.
- **Transcript:** [`docs/transcripts/session-main-2026-12-13.md`](docs/transcripts/session-main-2026-12-13.md) (main session, redacted).
- **Not in the transcript:** a short follow-up session branched from it after 22:26 made doc fixes and strengthened one test. Its commits are every commit from `0249979` (22:29) onward; that branch's transcript isn't included.

**Key prompts** (my words, trimmed; full text in the transcript):
1. `let's use fastapi, orm sqlalchemy / let's plan this`
2. `write it as an md doc first`
3. `don't support CIDRs just hostnames and IPv4s`
4. `add requirement that db and the api service needs to be available outside like dbweaver ...`
5. `what happens if a pod breaks mid run?`
6. `we need to also setup a test server ... this server needs to change open ports for tests`
7. `before we start cross match with port-assessment md file`
8. `build in order but test and report back and commit changes as we go`
9. `keep the api synchronous like fastapi`
10. `we don't need ports as a list inside the table we just need to know the scan type`

## Where the AI was wrong
1. **Added CIDR support nobody asked for.** The spec says "a set of IP addresses". I spotted it in the plan and had it removed.
2. **Stored the port list in every scan row.** It added `scans.ports` (an array of up to 4,266 ports per scan), when knowing the scan type (`quick` / `deep`) is enough. I pointed it out and it was dropped in migration `0002`.
3. **Assumed "top 5000 ports" without checking the data.** nmap only ranks 4,259 ports, which the generator script revealed.
4. **A race it said didn't exist, then a deadlock in its fix.** The plan claimed "close the scan when no targets remain" was race-free. Two workers finishing the last two targets together would have left the scan stuck forever. Its first fix (`FOR UPDATE` on the scan row) deadlocked against Postgres's foreign-key lock. Fixed with `FOR NO KEY UPDATE`, and a test reproduces the race deterministically. *How it was noticed:* by the AI itself, during step 4 (21:09–21:13). It departed from its own plan, wrote a test reproducing the race, and its worker test (`test_worker_scans_every_kind_of_target`) then hit the deadlock. I reviewed the fix afterwards.

## Verification
- **Tests:** 91 automated, on real Postgres. They cover the API, the queue (concurrent claims, lease expiry, fencing), the race, and the full scan → change → rescan → diff flow.
- **In kind:** `make up` and `make demo` (the diff was exact), access to `/docs` and DBeaver, a 403 for a public IP, and migration `0002`.
- **Chaos test:** I killed a worker mid-scan. Another worker took over after 53s and the scan completed.
- **My part:**
  - Outside the agent session, I tested everything manually: every API endpoint via `/docs`, running scans end to end, and the Postgres tables in DBeaver.
  - I reviewed the plan and every step, made all design calls, rejected 6 tool calls and interrupted 5 times. In total I sent 52 messages.

## Reflection
- **My ideas:** the stack, planning first, IPv4/hostname only, host access, scanning every IP of a hostname, the two scan modes, the controllable test server, the spec cross-check, the cuts, the sync API, storing only the scan type.
- **The AI's ideas:** the Postgres `SKIP LOCKED` queue, leases and fencing, `INT[]` for ports, problem+json errors, the IP allowlist, the infra ports, the headless test Service.
- **What I can't fully explain:** I can explain most of the repo, but not fully parts like testtarget. I know it's set up to test the API and the port probes, but I didn't spend much time on it. I haven't deep dived into the async code, but I know it claims pending targets in batches and a pool of probers works through the ports. I also can't fully explain the race-condition fix (item 4 under where the AI was wrong). This includes Postgres lock-mode details (why `NO KEY UPDATE` avoids the deadlock) and the worker's task-cancellation paths.
- **What I wouldn't trust it with:** concurrency and locking, scope and time estimates, assumptions about external data, security boundaries, and its own tests.
- **What one-shot would need:** a spec that settles target types, hostname rules, port profiles, diff pairing and sync vs async, plus failure-mode acceptance tests, a defined test target, details of the local environment, and a hard time budget.
