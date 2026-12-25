# Auto-apply roadmap

Ordered by how much manual work each step removes. Tick a step only when it is used
in real runs. "Built" means the code is ready and not yet proven in real runs.

## Fewer stops

- [ ] One sender, one claim board for every tool ([agent-bridge.md](agent-bridge.md)).
- [ ] One reviewed answer file for repeated form questions, reused by every tool.
Built: `answer-set` and `fill` ([job-hub.md](job-hub.md)).
- [ ] A persistent browser profile on an always-on personal computer, signed in once
per site. A signed-out site is queued and the run continues.
- [ ] Prefer employers whose forms need no account (many Greenhouse, Lever and Ashby
boards). They are the least likely to stop an unattended run.

## Fewer mistakes

- [ ] Check every CV before upload: the extracted text matches the page and no ID
number is in it. Built: `cv-scan`; `fill` uploads only a file that passed.
- [ ] Read confirmation and rejection mail, and close uncertain outcomes from it.
- [ ] Per-site notes for each form step that failed, so the next run does not repeat it.
- [ ] Fix the stale local-model qualification report so CI on `main` is green again.
The hashed `config/qualified_runtime_packages.json` changed after the last run, so it
must be run again on a computer with Ollama:
`python scripts/evaluate_v4_local_model_qualification.py`. Do not edit the report by
hand.

## Better results

- [ ] Weekly numbers: sent, replies and interviews per role CV. Rework the CVs that
get no replies and search more for the roles that do. Built so far: monthly numbers and
reply times (`insights`).
- [ ] Rank new jobs by fit and age, and apply to the newest strong matches first.
Built: `queue`.

## What stays manual

Passwords, sign-in codes, robot checks, new accounts and LinkedIn applications. Plan
the run so that these queue up and never stop the other jobs.
