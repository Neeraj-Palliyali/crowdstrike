# AI usage

> This document was drafted by Claude (the agent) from the session log and git history, at my request. The facts (prompts, timings, counts, errors, verification) are taken from the log. **The Reflection section is a draft I reviewed and edited; the opinions in it are mine.**

## Tooling
- **Model:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Harness:** Claude Code CLI on WSL2 (Ubuntu, Linux 6.6).
  - The session started in *plan mode*, which is read-only until the plan is approved.
  - Decisions were asked as structured multiple-choice questions, each with a recommended option.
- **IDE:** VS Code with Pylance and SonarQube for IDE. Their diagnostics were fed back into the agent's context, and it acted on them (e.g. a redundant `except (OSError, TimeoutError)` clause).
- **Config:**
  - No `CLAUDE.md` or `AGENTS.md`.
  - One saved agent preference: "write the plan as a repo doc and wait for review before coding".
  - MCP servers were available but not used for the code.
- **Time spent:** about **1h20m** of wall-clock time in one session (20:22 → 21:42).

  | Phase | Time |
  |---|---|
  | Planning and design decisions (plan mode, Q1–Q7, failure handling, time options, spec cross-check) | ~30 min |
  | Build, steps 1–6, each tested and committed | ~32 min |
  | Review and changes after the build (CIDR record, dropping `scans.ports`, storage questions, this document) | ~18 min |

  The plan's estimate of 3h55m assumed hand-written code. With the agent writing the code, the time went into decisions and review.

## Process

### Plan / spec
I planned before any code was written. The plan lives in [`docs/PLAN.md`](docs/PLAN.md), and its git history shows how it evolved. It contains:
- decisions with reasons
- the data model
- the API, with an error catalogue
- worker failure handling (a failure-mode table)
- the controllable test-target design
- a build order with time estimates and a pre-agreed cut list
- a traceability table against the spec
- a running log of where the AI was wrong

Every open question went to me as an explicit decision before coding (Q1–Q7 in the plan). Deviations made during the build are marked inline in the plan.

### Key prompts (mine, verbatim, in order)
1. `reqs: port-scan-assessment / this is a microservice to scan hosts for internally / let's use fastapi, orm sqlalchemy / let's plan this / context: senior software engineer`
2. *(rejecting the exit from plan mode)* `write it as an md doc first`
3. `don't support CIDRs just hostnames and IPv4s` / `what all needs to be verified now?`
4. `let's go through each` / `add requirement that db and the api service needs to be available outside like dbweaver needs to access db and local:port/docs should get the fast api docs and the api`
5. Answers to Q1–Q7:
   - resolve hostnames in the worker
   - scan **every** IP of a hostname
   - history by IP only (hostname history as a cut)
   - diff by scanned IP
   - allow short names
   - scan allowed IPs and skip the others
   - two scan modes: a quick top 100 and a long top 5000 (full range as a cut)
6. `what happens if a pod breaks mid run?`
7. `yeah 1000 sounds finde` (target cap) / `keep that 115 ports` / `won't this finish in 304 hours?` (meant 3–4)
8. *(rejecting the start of the build)* `before we start cross match with port-assessment md file`
9. `drop custom ports` / `we need to also setup a test server to hit and check if ports are open and this server needs to change open ports for tests`
10. `give me time options again` → then cut hand-back on shutdown and the multi-IP demo (`okay cut both`)
11. `build in order but test and report back and commit changes as we go`
12. *(interrupting a refactor)* `keep the api synchronous like fastapi` → sync endpoints with a sync DB session; the worker stays async
13. `no add that to where ai was wrong and asked to change that` (recording the CIDR scope creep)
14. `we don't need ports as a list inside the table we just need to know the scan type` → migration `0002`
15. `is inet a good way to store open ports and ips for a host?`

### Session transcript
The full session is stored by Claude Code as JSONL under `~/.claude/projects/-home-neeraj-projects-cs/`. It isn't committed as-is, because it contains local account and environment details. I'll attach a redacted export with the submission.

## Where the AI was wrong
All of these were logged as they happened (see [`docs/PLAN.md` §10b](docs/PLAN.md)).

1. **Scope creep: CIDR support nobody asked for.** The spec asks for "a set of IP addresses". The AI's first plan added CIDR range input anyway:
   - expanding ranges into hosts
   - skipping network and broadcast addresses
   - a 4,096-target cap sized for expansion
   - an error for oversized ranges

   *Noticed:* I reviewed the plan doc and asked to change it: `don't support CIDRs just hostnames and IPv4s`. *Fixed:* targets became IPv4 addresses or hostnames only, and the cap dropped to 1,000.
2. **Crash handling designed with holes.** The first plan:
   - had the worker "finish in-flight targets" on SIGTERM, which a 5-minute deep scan can't do within k8s's 30s grace period;
   - had no fencing on complete, so a stale worker could overwrite results;
   - had no reaper, so a target that ran out of attempts would leave its scan `running` forever.

   *Noticed:* my question "what happens if a pod breaks mid run?" made it walk through the failure cases.
3. **A race it claimed didn't exist, and then a deadlock in its fix.**
   - The plan said "close the scan when no targets remain" was race-free. Under READ COMMITTED, two workers finishing the last two targets together would leave the scan hanging forever.
   - Its fix (`SELECT ... FOR UPDATE` on the scan row) then **deadlocked** against the foreign-key `KEY SHARE` lock taken when inserting results.

   *Noticed:* the race came from reviewing the implementation; the deadlock was caught by the end-to-end worker test (`deadlock detected`). *Fixed:* `FOR NO KEY UPDATE`, taken in a separate statement first. A test now reproduces the interleaving deterministically.
4. **"Top 5000" ports was never checked against the data.** nmap ranks only 4,259 TCP ports. *Noticed:* the generator script failed. *Fixed:* `deep` = all ranked ports plus the extras (my decision).

## Verification
**Automated:** 89 tests, all passing.
- Unit tests: validation, profiles, resolver, scanner, test target, diff.
- Integration tests on real Postgres via testcontainers: schema and migrations (including the `0002` round trip), every API endpoint and error, queue semantics (concurrent claims, lease expiry, fencing, reaper, retries), the deterministic race, lease takeover, and the full submit → scan → change ports → rescan → diff flow.

**Real processes and kind** (run by the agent at my direction; results are in the commit messages):
- Each component run as a real process against Postgres in Docker: API, worker and test target. Checked the full flow over HTTP, plus SIGTERM shutdown.
- **kind:**
  - `make up` from scratch
  - `make demo`, with an exact diff (8080 opened; 443 and 6379 closed)
  - host access: `/docs` on 8000 and 9000, Postgres on 5432 as DBeaver connects
  - 403 for a public IP
  - `make reload` applying migration `0002`, with `alembic check` showing no drift
  - **chaos:** the worker was force-killed 8s into a `deep` scan. Another worker took over after 53s (attempts=2) and the scan completed.

**What I did myself:**
- reviewed `docs/PLAN.md` at each revision
- read each step's report before the next step started
- checked the commits
- made every design call (Q1–Q7, the cuts, sync API, dropping `scans.ports`)

**How I rejected output, and why** (5 rejected tool calls, 4 interrupts):
- I stopped the agent leaving plan mode, because I wanted the plan as a reviewable doc first.
- I stopped the build starting, to cross-check the plan against the spec first. That check found the time-box conflict and the missing API-spec deliverable.
- I interrupted an `Annotated`-style refactor and redirected to sync endpoints.
- I rejected a docs-only fix for the CIDR issue and had it recorded as an AI error instead.
- I trimmed this document's error list to the strongest four.

**Turns in total:** 25 typed messages from me, plus 2 instructions given while rejecting tool calls. The agent made about 290 tool calls in total.

## Reflection
- **Which ideas I credit to the LLM, and which were mine:**
  - **Mine:**
    - the stack (FastAPI, SQLAlchemy)
    - plan-first, with the plan as a repo doc
    - IPv4 and hostname input only (no CIDR)
    - host access for DBeaver and `/docs`
    - scanning every IP of a hostname; IP-keyed history and diffs
    - two scan modes, and keeping the infra ports in `quick`
    - a controllable test server as ground truth
    - the spec cross-check before building
    - the cuts that fitted the time box
    - a sync API
    - storing only the scan type, not the port list
    - asking about pod failure mid-run, which exposed the weak crash design
  - **The LLM's** (I evaluated and accepted these):
    - the Postgres `SKIP LOCKED` queue and per-target work units
    - the lease, heartbeat, fencing and reaper design
    - `open_ports INT[]` instead of a row per port
    - RFC 7807 errors
    - the `ALLOWED_CIDRS` guard, checked after DNS resolution
    - the infra-port extras, backed by nmap rank evidence
    - the headless Service for the test target
    - `FOR NO KEY UPDATE`
    - testcontainers for the tests
- **Parts of the code I can't fully explain:**
  - Postgres row-lock compatibility in detail: why `FOR NO KEY UPDATE` doesn't conflict with the foreign-key `KEY SHARE` lock while `FOR UPDATE` does. I understand the outcome, and the test proves it, but I would need the lock-mode table to explain it from memory.
  - The task-cancellation paths in `Worker.process()`.
- **What I wouldn't fully trust an LLM to do on this task, and why:**
  - **Concurrency and locking correctness.** It confidently claimed a race-free design that wasn't, and its first fix deadlocked. Only a deterministic interleaving test and a real end-to-end run caught that.
  - **Scope and time estimates.** It added CIDR support unprompted, and was ready to accept a time-box overrun the spec forbids.
  - **Assumptions about external data.** It planned "top 5000" ports without checking the source.
  - **Security boundaries,** such as what may be scanned and what is exposed on the host. I would always review those myself.
  - **Its own tests.** Several failed for wrong reasons, and a test that passes for a wrong reason would be worse.
- **What it would need for this to be a one-shot exercise:**
  - A spec that settles the decisions I made interactively: target types, hostname semantics (resolve where, which IPs), port profiles, diff pairing, and sync or async.
  - Explicit failure-mode requirements (worker crash, DB restart, concurrent completion), with acceptance tests for each.
  - A ground-truth test target defined up front.
  - Details of the local environment: ports in use, existing clusters, tool versions.
  - A hard time and scope budget.
