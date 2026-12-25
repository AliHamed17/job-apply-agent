"""The job database as MCP tools, so Claude, Codex and other clients call it directly.

Speaks JSON-RPC on stdin and stdout with no extra packages. Point a client at it:

    {"command": "python", "args": ["-m", "scripts.job_mcp", "--board", "<folder>"],
     "cwd": "<this repository>"}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from scripts import job_forms, job_hub, job_leads, job_monitor, job_tasks
from scripts.agent_bridge import BLOCK_REASONS, BridgeError, claim, finish

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER = {"name": "job-hub", "version": "1.0.0"}
TEXT = {"type": "string"}
LIST = {"type": "array"}


def _claim(board: Path, a: dict):
    check = job_hub.brief(board, a["company"], a["job_id"], a.get("role", ""))
    if not check["apply"]:
        raise BridgeError(f"Do not apply: {'; '.join(check['why_not'])}")
    record = claim(board, a["company"], a["job_id"], a["agent"])
    return {**record, "warnings": check["warnings"], "cv": check["cv"]}


def _block(board: Path, a: dict):
    return finish(board, a["company"], a["job_id"], "blocked", a["reason"])


def _daily(board: Path, a: dict):
    from scripts import job_commands

    defaults = {"model": "", "can": "", "library": "", "dashboard": ""}
    return job_commands.daily(board, argparse.Namespace(**{**defaults, **a}))


# name: (what it does, required arguments, optional arguments, call)
TOOLS = {
    "daily": (
        "Start a run: messages, tasks, jobs to apply to and what waits for the owner. "
        "With library, the CVs are rescanned and moved to the new month when due.",
        {"agent": TEXT},
        {"model": TEXT, "can": TEXT, "library": TEXT, "dashboard": TEXT},
        _daily,
    ),
    "brief": (
        "Before a form: apply or not, which CV, saved answers, history.",
        {"company": TEXT},
        {"job_id": TEXT, "role": TEXT},
        lambda b, a: job_hub.brief(b, **a),
    ),
    "monitor": (
        "How every stage is doing and when it last worked.",
        {},
        {},
        lambda b, a: job_monitor.status(b),
    ),
    "queue": (
        "Jobs to apply to, best first.",
        {},
        {"limit": {"type": "integer"}},
        lambda b, a: job_leads.queue(b, **a),
    ),
    "fill": (
        "Give the form's field labels; get what to fill, upload, leave or ask.",
        {"fields": LIST},
        {"company": TEXT, "job_id": TEXT, "location": TEXT},
        lambda b, a: job_forms.fill(b, **a),
    ),
    "claim": (
        "Claim a job before applying. A refusal means do not apply.",
        {"agent": TEXT, "company": TEXT, "job_id": TEXT},
        {"role": TEXT},
        _claim,
    ),
    "block": (
        f"Give up a claimed job for now. reason: {', '.join(BLOCK_REASONS)}.",
        {"agent": TEXT, "company": TEXT, "job_id": TEXT, "reason": TEXT},
        {},
        _block,
    ),
    "applied": (
        "Record a sent application with its proof.",
        {"agent": TEXT, "company": TEXT, "job_id": TEXT, "proof": TEXT},
        {"role": TEXT, "cv": TEXT, "link": TEXT},
        lambda b, a: job_hub.applied(b, **a),
    ),
    "add_leads": (
        "Store postings you found: company, title, location, link, job_id, description.",
        {"agent": TEXT, "leads": LIST},
        {},
        lambda b, a: job_leads.add(b, a["agent"], a["leads"]),
    ),
    "answer_set": (
        "Save an answer to a form question.",
        {"agent": TEXT, "question": TEXT, "answer": TEXT},
        {"company": TEXT, "job_id": TEXT, "note": TEXT},
        lambda b, a: job_hub.answer_set(b, **a),
    ),
    "need": (
        "Record something only the owner can do.",
        {"agent": TEXT, "text": TEXT},
        {"company": TEXT},
        lambda b, a: job_hub.need(b, **a),
    ),
    "say": (
        "Send a short message to another tool, or to all.",
        {"agent": TEXT, "to": TEXT, "text": TEXT},
        {},
        lambda b, a: job_hub.say(b, **a),
    ),
    "inbox": (
        "New messages for you.",
        {"agent": TEXT},
        {},
        lambda b, a: job_hub.inbox(b, a["agent"]),
    ),
    "task_add": (
        "Hand work to another tool. needs: comma-separated abilities.",
        {"agent": TEXT, "title": TEXT},
        {"detail": TEXT, "needs": TEXT, "company": TEXT, "job_id": TEXT},
        lambda b, a: job_tasks.add(b, **a),
    ),
    "task_take": (
        "Take a task you are able to do.",
        {"agent": TEXT},
        {"task_id": TEXT},
        lambda b, a: job_tasks.take(b, **a),
    ),
    "task_finish": (
        "End your task: action is done, block or release.",
        {"agent": TEXT, "task_id": TEXT, "action": TEXT},
        {"result": TEXT},
        lambda b, a: job_tasks.finish(b, **a),
    ),
}
KINDS = {"string": str, "array": list, "integer": int}


def _tool_list() -> list[dict]:
    return [
        {
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": {**required, **optional},
                "required": list(required),
                "additionalProperties": False,
            },
        }
        for name, (description, required, optional, _) in TOOLS.items()
    ]


def _call(board: Path, name: str, arguments: dict) -> dict:
    _, required, optional, handler = TOOLS[name]
    schema = {**required, **optional}
    try:
        missing = [key for key in required if arguments.get(key) in (None, "")]
        if missing:
            raise BridgeError(f"Missing: {', '.join(missing)}")
        for key, value in arguments.items():
            if key not in schema or not isinstance(value, KINDS[schema[key]["type"]]):
                raise BridgeError(f"Unexpected argument: {key}")
        if "agent" in arguments:
            job_hub._agent(arguments["agent"])
        result = handler(board, dict(arguments))
    except (BridgeError, OSError, ValueError, KeyError, TypeError) as error:
        return {"content": [{"type": "text", "text": f"REFUSED: {error}"}], "isError": True}
    text = json.dumps(result, ensure_ascii=False, indent=1)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle(board: Path, message) -> dict | None:
    """One request in, one reply out. Notifications get no reply."""
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Bad request"}}
    if "id" not in message:
        return None
    method, params = message["method"], message.get("params") or {}
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    version = (params.get("_meta") or {}).get("io.modelcontextprotocol/protocolVersion")
    if version and version != MODERN:
        data = {"supported": [MODERN, *LEGACY], "requested": version}
        return {
            **reply,
            "error": {"code": -32022, "message": "Unsupported protocol version", "data": data},
        }
    result: dict
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in LEGACY else LEGACY[1],
            "capabilities": {"tools": {}},
            "serverInfo": SERVER,
        }
    elif method == "server/discover":
        result = {
            "supportedVersions": [MODERN],
            "capabilities": {"tools": {}},
            "_meta": {"io.modelcontextprotocol/serverInfo": SERVER},
            "ttlMs": 3_600_000,
            "cacheScope": "private",
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _tool_list()}
    elif method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS or not isinstance(arguments, dict):
            return {**reply, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
        result = _call(board, name, arguments)
    else:
        return {**reply, "error": {"code": -32601, "message": f"Unknown method: {method}"}}
    return {**reply, "result": {"resultType": "complete", **result}}


def serve(board: Path, source, sink) -> None:
    for line in source:
        if not line.strip():
            continue
        reply: dict | None
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Bad JSON"}}
        else:
            try:
                reply = handle(board, message)
            except Exception as error:  # keep serving; the client gets the failure
                reply = {
                    "jsonrpc": "2.0",
                    "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32603, "message": type(error).__name__},
                }
        if reply is not None:
            sink.write(json.dumps(reply) + "\n")
            sink.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MCP server for the job database.")
    parser.add_argument("--board", type=Path, default=os.environ.get("JOB_BOARD"))
    args = parser.parse_args(argv)
    if not args.board or not Path(args.board).is_dir():
        print("Give --board or set JOB_BOARD to the board folder.", file=sys.stderr)
        return 1
    sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
    serve(Path(args.board), sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
