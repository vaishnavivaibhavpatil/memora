import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from memora.api.app import create_app
from memora.cli import app as cli_app
from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import migrate_database
from memora.models.entity import EntityCreate
from memora.models.memory import MemoryCreate, PermissionOperation, Scope
from memora.models.relationship import NodeType, RelationshipCreate
from memora.repositories.agents import AgentRepository
from memora.services.graph_service import GraphService
from memora.services.memory_service import MemoryService

runner = CliRunner()


def test_api_defaults_loopback_rejects_wildcard_cors_and_fails_closed(
    tmp_database: Database, tmp_path: Path
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")

    defaults = Settings()
    assert defaults.http_host == "127.0.0.1"
    assert "*" not in defaults.cors_allowed_origins

    # Wildcard CORS rejected outright.
    with pytest.raises(ValueError, match="Wildcard CORS"):
        create_app(
            tmp_database,
            Settings(
                http_auth_token="secret",
                agent_token=owner.token,
                cors_allowed_origins=["*"],
            ),
        )

    # Unauthenticated dashboard CLI refuses to start.
    cli_dir = tmp_path / "dash_cli"
    assert runner.invoke(cli_app, ["init", "--data-dir", str(cli_dir)]).exit_code == 0
    res = runner.invoke(cli_app, ["dashboard", "--data-dir", str(cli_dir)])
    assert res.exit_code == 1
    assert "authentication" in res.output.lower()


def test_api_auth_secrets_redaction_cors_and_cross_scope_isolation(
    tmp_database: Database,
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("owner")
    peer = agents.register("peer-alpha")

    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")

    memories = MemoryService(tmp_database)
    graph = GraphService(tmp_database)
    alpha_mem = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Alpha shared design note.",
            memory_type="fact",
            scope=Scope.PROJECT,
            scope_id="alpha",
        ),
    )
    private_mem = memories.create_memory(
        owner.token,
        MemoryCreate(
            content="Owner top-secret personal diary entry.",
            memory_type="fact",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )
    private_ent = graph.create_entity(
        owner.token,
        EntityCreate(
            name="PrivateVault",
            entity_type="secret",
            scope=Scope.PERSONAL,
            scope_id="owner",
        ),
    )
    # Cross-scope edge MUST NOT leak to peer!
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=private_ent.id,
            target_type=NodeType.MEMORY,
            target_id=alpha_mem.id,
            relationship_type="hidden_link",
        ),
    )

    shared_secret = "ultra-secret-api-token-xyz"
    app = create_app(
        tmp_database,
        Settings(
            data_dir=tmp_database.path.parent,
            database_path=tmp_database.path,
            http_auth_token=shared_secret,
            agent_token=owner.token,
            cors_allowed_origins=["http://127.0.0.1:5173"],
        ),
    )
    client = TestClient(app)
    owner_headers = {"Authorization": f"Bearer {shared_secret}"}
    peer_headers = {"Authorization": f"Bearer {peer.token}"}

    # 1. Missing and invalid bearer tokens rejected with 401
    assert client.get("/api/memories").status_code == 401
    assert (
        client.get("/api/memories", headers={"Authorization": "Bearer invalid"}).status_code == 401
    )
    assert client.get("/api/stats").status_code == 401

    # 2. CORS allows configured local origin and denies untrusted origin
    ok_preflight = client.options(
        "/api/memories",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert ok_preflight.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

    bad_preflight = client.options(
        "/api/memories",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert bad_preflight.headers.get("access-control-allow-origin") is None

    # 3. Settings and agents NEVER expose tokens or credential hashes
    settings_json = json.dumps(client.get("/api/settings", headers=owner_headers).json())
    assert shared_secret not in settings_json
    assert owner.token not in settings_json
    assert peer.token not in settings_json

    agents_json = json.dumps(client.get("/api/agents", headers=owner_headers).json())
    assert shared_secret not in agents_json
    assert owner.token not in agents_json
    assert peer.token not in agents_json
    assert "credential_hash" not in agents_json

    # 4. Peer isolation across stats, memories, graph, export, agents, and activity
    peer_stats = client.get("/api/stats", headers=peer_headers).json()
    assert peer_stats["memories"]["total"] == 1
    assert peer_stats["entities"]["total"] == 0
    assert peer_stats["relationships"]["total"] == 0

    peer_list = client.get("/api/memories", headers=peer_headers).json()
    assert peer_list["total"] == 1
    assert peer_list["items"][0]["id"] == str(alpha_mem.id)

    peer_graph = client.get("/api/graph", headers=peer_headers).json()
    assert peer_graph["edges"] == []
    assert "PrivateVault" not in json.dumps(peer_graph)

    # Peer cannot modify or delete alpha memory or access private memory
    assert (
        client.patch(
            f"/api/memories/{alpha_mem.id}",
            headers=peer_headers,
            json={"content": "Unauthorized edit"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/memories/{alpha_mem.id}", headers=peer_headers).status_code == 403
    assert client.get(f"/api/memories/{private_mem.id}", headers=peer_headers).status_code == 404

    # Peer cannot export without EXPORT permission
    peer_export = client.get("/api/export", headers=peer_headers).json()
    assert peer_export["memories"] == []
    assert peer_export["entities"] == []

    # Peer cannot escalate permissions
    esc = client.put(
        f"/api/agents/{peer.agent.id}/permissions",
        headers=peer_headers,
        json={"scope": "personal", "scope_id": "owner", "operation": "read", "granted": True},
    )
    assert esc.status_code == 403

    # Peer sees only itself in /api/agents and only its own activity in /api/activity
    peer_agents = client.get("/api/agents", headers=peer_headers).json()
    assert peer_agents["total"] == 1
    assert peer_agents["items"][0]["agent"]["id"] == str(peer.agent.id)

    peer_activity = client.get("/api/activity", headers=peer_headers).json()
    assert all(item["actor_agent_id"] == str(peer.agent.id) for item in peer_activity["items"])
    assert "top-secret" not in json.dumps(peer_activity).casefold()
