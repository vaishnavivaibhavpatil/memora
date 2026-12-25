import json
import os
import subprocess
import sys
from pathlib import Path

from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.memory import PermissionOperation, Scope
from memora.repositories.agents import AgentRepository


def test_stdio_transport_stdout_contains_only_jsonrpc(tmp_path: Path) -> None:
    db_path = tmp_path / "memora.db"
    database = Database(db_path)
    migrate_database(database)
    agents = AgentRepository(database)
    agent = agents.register("stdio-agent")
    for op in (PermissionOperation.READ, PermissionOperation.WRITE):
        agents.set_permission(agent.agent.id, Scope.PROJECT, op, scope_id="alpha")

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "save_memory",
                "arguments": {
                    "content": "Saved over STDIO transport.",
                    "memory_type": "fact",
                    "scope": "project",
                    "scope_id": "alpha",
                },
            },
        },
    ]
    stdin_payload = "\n".join(json.dumps(req) for req in requests) + "\n"

    env = os.environ.copy()
    env["MEMORA_AGENT_TOKEN"] = agent.token
    env["MEMORA_LOG_LEVEL"] = "INFO"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "memora",
            "serve",
            "--data-dir",
            str(tmp_path),
            "--transport",
            "stdio",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    stdout_lines: list[str] = []
    parsed_responses: list[dict] = []
    by_id: dict[int, dict] = {}
    try:
        proc.stdin.write(stdin_payload)
        proc.stdin.flush()
        while len(by_id) < 3:
            line = proc.stdout.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            stdout_lines.append(stripped)
            frame = json.loads(stripped)
            assert frame.get("jsonrpc") == "2.0", f"Non-JSON-RPC line on stdout: {stripped!r}"
            parsed_responses.append(frame)
            if "id" in frame:
                by_id[frame["id"]] = frame
        proc.stdin.close()
        stderr_output = proc.stderr.read()
        returncode = proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert returncode == 0, f"stderr={stderr_output}"
    assert len(stdout_lines) >= 3
    assert 1 in by_id
    assert 2 in by_id
    assert 3 in by_id
    tool_names = {tool["name"] for tool in by_id[2]["result"]["tools"]}
    assert "save_memory" in tool_names
    assert by_id[3]["result"]["isError"] is False

    # Logs must go strictly to stderr, never stdout.
    assert "Starting Memora MCP server" in stderr_output
    assert "Starting Memora MCP server" not in "\n".join(stdout_lines)
