# AI usage

> **Status:** facts below were recorded during the session. Sections marked ✍️ need to be written by me (the candidate); they ask for my own judgment.

## Tooling
- **Model:** Claude Opus 5.5 (`claude-opus-5-5`)
- **Harness:** Claude Code CLI, on WSL2 (Linux 6.6). Started in *plan mode* (read-only); it used structured multiple-choice questions for decisions.
- **IDE:** ✍️ (the IDE was open alongside the session; its SonarQube/Pylance diagnostics were fed back to the agent)
- **Config:** no `CLAUDE.md` or `AGENTS.md`. One saved preference: "write the plan as a repo doc and wait for review before coding". MCP servers were available but not used for the code.
- **Time spent:** ✍️ (planning: ___, build: ___, review: ___)

## Process

### Plan / spec
I planned before coding. The plan lives in [`docs/PLAN.md`](docs/PLAN.md), and its git history shows how it evolved. It contains:
- decisions with reasons
- the data model
- the API, with an error catalogue
- worker failure handling (a failure-mode table)
- the test-target design
- a build order with time estimates and a pre-agreed cut list
- a traceability table against the spec

Every open question went to me as an explicit decision (Q1–Q7 in the plan) before any code was written.

### Key prompts (mine, verbatim, in order)
1. `reqs: port-scan-assessment / this is a microservice to scan hosts for internally / let's use fastapi, orm sqlalchemy / let's plan this / context: senior software engineer`
2. (rejected leaving plan mode) `write it as an md doc first`
3. `don't support CIDRs just hostnames and IPv4s` / `what all needs to be verified now?`
4. `let's go through each` / `add requirement that db and the api service needs to be available outside like dbweaver needs to access db and local:port/docs should get the fast api docs and the api`
5. Answers to Q1–Q7: scan **every** IP of a hostname; history by IP only; diff by IP; scan allowed IPs and skip the others; two profiles, `quick` (top 100) and `deep` (top 5000)
6. `what happens if a pod breaks mid run?`
7. `won't this finish in 304 hours?` (meant 3–4) → a time-option review → `drop custom ports`, then cut hand-back on shutdown and the multi-IP demo
8. `we need to also setup a test server to hit and check if ports are open and this server needs to change open ports for tests`
9. (rejected starting the build) `before we start cross match with port-assessment md file`
10. `build in order but test and report back and commit changes as we go`
11. (interrupted mid-edit) `keep the api synchronous like fastapi` → sync endpoints with a sync DB session; the worker stays async

### Session transcript
The full Claude Code session is stored locally as JSONL under `~/.claude/projects/-home-neeraj-projects-cs/`. ✍️ Export it into `docs/transcripts/` and link it here before submitting. Redact anything private first.

## Where the AI was wrong
The candidates were logged as they happened (see [`docs/PLAN.md` §10b](docs/PLAN.md)). ✍️ Pick 1–2 and describe how *I* noticed and corrected each.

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
5. **The time box.** Its estimates crept to about 4h15m, and it proposed accepting the overrun even though the spec says to cut scope instead. *Noticed:* during the spec cross-check I asked for.
6. **Wrong tests, not wrong code.** Several of its tests had wrong assumptions:
   - async lazy loading in a test (`MissingGreenlet`)
   - a concurrency test measuring the wrong thing
   - a datetime passed into SQL
   - a listener on 127.0.0.1 expected to answer on 127.0.0.2

   Each was diagnosed and rewritten. The code was correct in every case.
7. **A Kustomize `images:` rule in the base** silently skipped a resource added by the overlay. It was caught by rendering and inspecting the manifests before deploying.

## Verification
**Automated:** 89 tests, all passing.
- Unit tests: validation, profiles, resolver, scanner, test target, diff.
- Integration tests on real Postgres via testcontainers: schema and migrations, every API endpoint and error, queue semantics (concurrent claims, lease expiry, fencing, reaper, retries), the deterministic race, lease takeover, and the full submit → scan → change ports → rescan → diff flow.

**Manual / real processes** (performed by the agent at my request; results in the commit messages):
- Each component run as a real process against Postgres in Docker: API, worker and test target. Checked the full flow over HTTP, plus SIGTERM shutdown.
- **kind:**
  - `make up` from scratch
  - `make demo`, with an exact diff
  - host access: `/docs` on 8000 and 9000, Postgres on 5432
  - 403 for a public IP
  - **chaos:** I force-killed the worker 8s into a `deep` scan. Another worker took over after 53s (attempts=2) and the scan completed.

✍️ **What I tested manually myself:** (e.g. Swagger UI, DBeaver, the test-target UI)

✍️ **How I rejected output, and why:** the AI-side record is above. Rejections included leaving plan mode before writing the doc, starting the build before the spec cross-check, and an `Annotated`-style refactor midway (I redirected to sync endpoints).

✍️ **Turns in total:** about ___ of my messages.

## Reflection ✍️
- Which ideas I credit to the LLM, and which were mine:
- Parts of the code I can't fully explain:
- What I wouldn't fully trust an LLM to do on this task, and why:
- What it would need for this to be a one-shot exercise:
