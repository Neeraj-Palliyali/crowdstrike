# AI usage

> Drafted by Claude from the session log at my request. The facts come from the log; the reflection is mine.

## Tooling
- **Model:** Claude Opus 5.5
- **Harness:** Claude Code CLI on WSL2, starting in plan mode
- **IDE:** VS Code (Pylance, SonarQube)
- **Config:** no `CLAUDE.md` or `AGENTS.md`; no MCPs used
- **Time:** about 1h20m (planning 30m, build 32m, review 18m)

## Process
- **Plan first:** [`docs/PLAN.md`](docs/PLAN.md) (decisions, data model, API, failure handling, cuts). I answered every open question before any code was written.
- **Build:** one step at a time, each tested and committed.
- **Transcript:** [`docs/transcripts/session-2026-12-13.md`](docs/transcripts/session-2026-12-13.md) (redacted).

**Key prompts (verbatim):**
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
2. **Weak crash handling.** On shutdown it planned to "finish in-flight work", which a 5-minute scan can't do in k8s's 30s. It also didn't fence result writes and had no cleanup for targets out of retries. My question "what happens if a pod breaks mid run?" exposed all three.
3. **A race, then a deadlock.** It claimed "close the scan when done" was race-free, but two workers finishing together would leave the scan stuck forever. Its first fix deadlocked against Postgres foreign-key locks. A test caught the deadlock, and `FOR NO KEY UPDATE` fixed both.
4. **Assumed "top 5000 ports" without checking the data.** nmap only ranks 4,259 ports, which the generator script revealed.

## Verification
- **Tests:** 89 automated, on real Postgres. They cover the API, the queue (concurrent claims, lease expiry, fencing), the race, and the full scan → change → rescan → diff flow.
- **In kind:** `make up` and `make demo` (the diff was exact), access to `/docs` and DBeaver, a 403 for a public IP, and migration `0002`.
- **Chaos test:** I killed a worker mid-scan. Another worker took over after 53s and the scan completed.
- **My part:**
  - I tested everything manually: every API endpoint via `/docs`, running scans end to end, and the Postgres tables in DBeaver.
  - I reviewed the plan and every step, and made all the design calls.
  - I rejected 5 tool calls and interrupted 4 times; 25 messages in total.

## Reflection
- **My ideas:** the stack, planning first, IPv4/hostname only, host access, scanning every IP of a hostname, the two scan modes, the controllable test server, the spec cross-check, the cuts, the sync API, storing only the scan type.
- **The AI's ideas:** the Postgres `SKIP LOCKED` queue, leases and fencing, `INT[]` for ports, problem+json errors, the IP allowlist, the infra ports, the headless test Service.
- **What I can't fully explain:** Postgres lock-mode details (why `NO KEY UPDATE` avoids the deadlock), and the worker's task-cancellation paths.
- **What I wouldn't trust it with:** concurrency and locking, scope and time estimates, assumptions about external data, security boundaries, and its own tests.
- **What one-shot would need:** a spec that settles target types, hostname rules, port profiles, diff pairing and sync vs async, plus failure-mode acceptance tests, a defined test target, details of the local environment, and a hard time budget.
