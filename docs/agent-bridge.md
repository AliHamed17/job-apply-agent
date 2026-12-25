# Agent bridge

How Claude, ChatGPT, Codex, Perplexity and other tools work together.

## Two places

| Place | Holds | Public |
| --- | --- | --- |
| This repository | Rules, code, docs, improvement ideas | Yes |
| The private board folder (synced Drive) | Claims, tracker, form answers, run notes | No |

Never copy anything from the board into this repository, an issue or a pull request.

## One tool sends

Use one tool at a time to submit applications. The others search, prepare CVs and
review. A synced folder can take a while to show another computer's claim, so the
board cannot make two senders on two computers fully safe.

## Before and after every application

```
python -m scripts.agent_bridge --board <folder> claim --company <name> --job-id <id> --agent <tool>
python -m scripts.agent_bridge --board <folder> done  --company <name> --job-id <id> --receipt "<proof>"
python -m scripts.agent_bridge --board <folder> block --company <name> --job-id <id> --reason <reason>
```

A refused claim means: do not apply. `done` needs proof seen on screen or in the mailbox.
A claim left open for two hours is checked against the site and mailbox. It is not retried.
The board folder needs `excluded_employers.txt`, one name per line. Without it no claim
is accepted. A tool that cannot run commands leaves the job to a tool that can.

## Improve after every run

1. Run `python -m scripts.agent_bridge --board <folder> report`.
Then take the most common blocker and fix its cause: add a reviewed answer, make the missing
CV, note the site's form steps in `docs/`, or ask the owner once. Put code and doc fixes in a
pull request, saying which tool made it and what was run. Leave a short dated note for the
next tool in `notes/` in the board folder.
