# Port Scanning Service: Take-Home Exercise

## Context

As part of internal auditing, we monitor hosts for changes in the ports they listen on. Build a service that scans hosts and reports open ("interesting") ports, and lets us see how a host changed over time.

## AI Use Is Expected

Use any LLM/agent tooling you like. We are not testing whether you can type code faster than a model. We are testing whether you can **specify, verify, and take ownership of a system**. You must document how you used AI. Candidates who disclose honestly are never penalized for using AI; candidates who hide it or can't explain their code are.

**Time box:** one evening (~3-4 hours). Cut scope rather than overrun, and tell us what you cut.

## What to Build

A service with an HTTP API that performs scans and persists results.

You decide:

- Which ports are "interesting"
- Scan technique
- Language
- Storage
- Queueing

Document and justify these decisions.

As part of our internal auditing process, we are monitoring hosts on the network, looking for interesting changes in the ports they're listening on. We'd like you to develop a service to help us with this. The service should scan hosts and return interesting (i.e. open) ports to us. It doesn't need to scan the entire port space, just interesting ports (it's up to you to determine what that means).

## Requirements

Your service should provide an API with methods for:

1. Submitting a "scan", i.e. a set of IP addresses to scan
2. Retrieving a scan by its ID
3. Retrieving all scan results for a certain IP address
4. Seeing differences between 2 scans

Additionally:

- The service should perform the scans, and persist / make available the results according to the API spec.
- The service should be scalable or have a clear path to becoming scalable (think millions of hosts, millions of scans per host, or both).
- The API should be "intuitive" and helpful in cases of errors.

## Acceptance Criteria

### Deliverables

- [ ] Source code of anything you coded for this exercise
- [ ] Dockerfiles or something else that containerizes your application
- [ ] Kubernetes artifacts (or something that yields them, e.g. a Helm chart or Kustomize setup) for all components of your application and any dependencies
- [ ] A script (or Makefile or similar) that sets up a local Kubernetes dev environment in which your artifacts can run
- [ ] A short README documenting how to get everything running and how to use it
- [ ] A list of corners you cut and imperfections you tolerated, and how you would address them with more time

### Document AI Usage

#### Tooling

- Model(s) / version(s), harness, IDE, agent
- Config used (AGENTS.md, MCPs, etc.)
- Approximate time spent

#### Process

- Your key prompts and session transcript
- Did you plan / spec? What did they contain?

#### Where the AI Was Wrong

Document 1 or 2 examples where the AI was wrong:

- What it did
- How you noticed
- What you did to correct it

#### Verification

- How did you verify the implementation?
- How did you reject output, and why?
- What did you test manually?
- How many turns did it take in total?

#### Reflection

- Which ideas would you credit the LLM with, and which were your own?
- What parts of the code can't you fully explain?
- What would you not fully trust an LLM to do on this task, and why?
- Hypothesize: which pieces would it need for this to be a one-shot exercise?
