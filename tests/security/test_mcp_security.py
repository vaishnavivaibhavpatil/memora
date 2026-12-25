import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from memora.cli import app
from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.mcp.server import create_mcp_server
from memora.models.memory import MemoryCreate, PermissionOperation, Scope
from memora.repositories.agents import AgentRepository
from memora.security.auth import is_loopback_host, validate_transport_security
from memora.security.identity import IdentityResolver
from memora.services.memory_service import MemoryService

runner = CliRunner()


def test_http_defaults_to_loopback_and_fails_closed_without_auth(tmp_path: Path) -> None:
    defaults = Settings()
    assert defaults.http_host == "127.0.0.1"
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("0.0.0.0") is False
    assert is_loopback_host("192.168.1.50") is False

    with pytest.raises(ValueError, match="MEMORA_AGENT_TOKEN"):
        validate_transport_security(transport="stdio")
    with pytest.raises(ValueError, match="MEMORA_HTTP_AUTH_TOKEN"):
        validate_transport_security(transport="http")
    with pytest.raises(ValueError, match="bound agent identity"):
        validate_transport_security(transport="http", http_auth_token="shared-secret")

    # CLI refuses unauthenticated HTTP serve.
    init_res = runner.invoke(app, ["init", "--data-dir", str(tmp_path)])
    assert init_res.exit_code == 0
    serve_res = runner.invoke(
        app,
        ["serve", "--data-dir", str(tmp_path), "--transport", "http"],
    )
    assert serve_res.exit_code == 1
    assert "authentication" in serve_res.output.lower()


def test_caller_identity_hides_credential_and_revocation_takes_effect(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    cred = agents.register("ephemeral-agent")
    resolver = IdentityResolver(tmp_database, transport="stdio", local_agent_token=cred.token)

    caller = resolver.resolve_stdio()
    assert cred.token not in repr(caller)
    assert "credential" not in caller.model_dump()

    # Deactivating the agent immediately revokes access.
    conn = tmp_database.connect()
    try:
        conn.execute("UPDATE agents SET is_active = 0 WHERE id = ?", (str(cred.agent.id),))
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(PermissionError):
        resolver.resolve_stdio()


async def test_streamable_http_enforces_bearer_auth_and_scopes(tmp_database: Database) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("http-owner")
    peer = agents.register("http-peer")

    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")

    memories = MemoryService(tmp_database)
    alpha_mem = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Alpha shared memory.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Owner private memory.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )

    shared_secret = "super-secret-http-token-123"
    settings = Settings(
        data_dir=tmp_database.path.parent,
        database_path=tmp_database.path,
        http_auth_token=shared_secret,
        agent_token=owner.token,
    )
    mcp = create_mcp_server(tmp_database, settings, transport="http")
    asgi_app = mcp.http_app(transport="streamable-http", stateless_http=True)

    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest-http", "version": "1.0"},
        },
    }
    base_headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    async with (
        asgi_app.lifespan(asgi_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi_app),
            base_url="http://127.0.0.1:8765",
        ) as client,
    ):
        # 1. Missing auth header -> 401
        missing_res = await client.post("/mcp", json=init_body, headers=base_headers)
        assert missing_res.status_code == 401

        # 2. Invalid bearer token -> 401 and audit event never stores token
        bad_token = "wrong-token-do-not-log"
        bad_res = await client.post(
            "/mcp",
            json=init_body,
            headers={**base_headers, "Authorization": f"Bearer {bad_token}"},
        )
        assert bad_res.status_code == 401

        # 3. Valid shared HTTP auth token (bound to owner) -> 200 and sees both memories
        owner_call = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_memories", "arguments": {}},
            },
            headers={**base_headers, "Authorization": f"Bearer {shared_secret}"},
        )
        assert owner_call.status_code == 200
        owner_data = _extract_sse_or_json(owner_call)
        assert owner_data["result"]["structuredContent"]["total"] == 2

        # 4. Direct per-agent bearer token (peer) -> 200 and sees ONLY alpha memory
        peer_call = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_memories", "arguments": {}},
            },
            headers={**base_headers, "Authorization": f"Bearer {peer.token}"},
        )
        assert peer_call.status_code == 200
        peer_data = _extract_sse_or_json(peer_call)
        assert peer_data["result"]["structuredContent"]["total"] == 1
        assert peer_data["result"]["structuredContent"]["items"][0]["id"] == str(alpha_mem.id)

    conn = tmp_database.connect()
    try:
        rows = conn.execute(
            "SELECT details FROM audit_events WHERE event_type = 'auth.failed'"
        ).fetchall()
        assert rows
        serialized = json.dumps([dict(r) for r in rows])
        assert bad_token not in serialized
        assert shared_secret not in serialized
        assert owner.token not in serialized
    finally:
        conn.close()


def _extract_sse_or_json(response: httpx.Response) -> dict:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type:
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[6:])
    raise AssertionError(f"Could not parse MCP response: {response.text!r}")
