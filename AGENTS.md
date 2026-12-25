# Instructions for AI tools

Claude, ChatGPT, Codex, Perplexity and any other assistant working on these job
applications share this repository. Read this file first.

## Keep in sync

1. Start from the latest `main`. Read the open pull requests before changing the
   same files.
2. Put each change on its own branch and open a pull request. Say which tool made
   it, what changed and what was checked. The owner merges.
3. Do not force-push, rewrite `main`, or close another tool's pull request.

## Work together

Start a run with `daily`: it lists messages, your tasks and the jobs to apply to.
Claim each job on the private board before applying, and record the result after.
Before opening a form, run `brief` for the job: it says whether to apply, which CV to
send and which saved answers to use. Pass the form's labels to `fill`. After sending,
record it with `applied`. Hand work you cannot do to another tool with `task-add`.
Pass `--library` to `daily`: it rescans the CVs and, when the owner turned it on, moves the
time-in-current-job sentence to the new month. `monitor` says which stage is late.
[docs/job-hub.md](docs/job-hub.md) explains the database, messages and dashboard.
[docs/agent-bridge.md](docs/agent-bridge.md) explains the board and how runs improve.
[docs/auto-apply-roadmap.md](docs/auto-apply-roadmap.md) lists what to build next.

## Choose a CV

1. If a CV was made for this job, use it. Its file name holds the job number.
2. If a job is listed with its own CV but the file is missing, wait for the file.
   Do not send a different CV without asking the owner.
3. Otherwise use the first matching row of
   [cv-library/roles.csv](cv-library/roles.csv), from top to bottom.

Send CV files exactly as they are. The one change a tool may make by itself is the
time-in-current-job sentence, and only with `cv-update`, which keeps the originals. Every
other change to a CV needs the owner. [docs/cv-library.md](docs/cv-library.md) explains
where the files are and how a new CV is filed.

## Apply

- Never apply to an employer the owner has excluded. The CV map and the local
  settings name them. Do not write their names in this public repository.
- Do not automate LinkedIn applications. The owner does those by hand.
- Check the application logs and the mailbox for an earlier application before
  sending a new one.
- Leave passwords, sign-in codes and robot checks to the owner. Leave consent boxes to
  the owner too, unless the private profile allows ticking required privacy boxes.
- Use only facts from the owner's profile and CVs. Never invent an answer.

[CODEX_HANDOFF.md](CODEX_HANDOFF.md) covers the browser batch tool and its ledger.

## Change the code

- The job tools are `scripts/job_*.py`. Each has one job; `job_hub.py` holds the store and
  the command line, `job_commands.py` the commands that combine them.
- Before a pull request, run `ruff check` and `ruff format --check` on the files you
  touched, the `Typed job hub` mypy command from `.github/workflows/ci.yml`, and
  `pytest tests/test_job_*.py`.
- Tests use invented names and numbers. Real data stays on the private board.

## What may be committed

Check the repository's visibility before each push:

```
gh api repos/{owner}/{repo} --jq .visibility
```

| Content | While public | While private |
| --- | --- | --- |
| Code, docs, role rules | Yes | Yes |
| CV files, job lists, application logs, Drive links | No | Yes, under `cv-library/` |
| Passwords, cookies, tokens, sign-in codes, `.env` | Never | Never |

`.gitignore` blocks private `cv-library/` files. Change that rule only in a pull
request made after the repository is private.
