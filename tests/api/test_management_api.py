from fastapi.testclient import TestClient

from memora.api.app import create_app
from memora.config import Settings
from memora.database.connection import Database
from memora.database.migrations import LATEST_SCHEMA_VERSION, migrate_database
from memora.models.entity import EntityCreate
from memora.models.memory import PermissionOperation, Scope
from memora.models.relationship import NodeType, RelationshipCreate
from memora.repositories.agents import AgentRepository
from memora.services.conflict_service import ConflictService
from memora.services.graph_service import GraphService
from memora.services.memory_service import MemoryService


def _build_api(tmp_database: Database):
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("api-owner", "Full admin agent")
    peer = agents.register("api-peer", "Project alpha reader")
    for scope in Scope:
        for op in PermissionOperation:
            agents.set_permission(owner.agent.id, scope, op)
    agents.set_permission(peer.agent.id, Scope.PROJECT, PermissionOperation.READ, scope_id="alpha")

    settings = Settings(
        data_dir=tmp_database.path.parent,
        database_path=tmp_database.path,
        http_auth_token="shared-api-secret-token",
        agent_token=owner.token,
        cors_allowed_origins=["http://127.0.0.1:5173"],
    )
    app = create_app(tmp_database, settings)
    client = TestClient(app)
    return client, agents, owner, peer, settings


def test_all_management_api_endpoints_end_to_end(tmp_database: Database) -> None:
    client, _agents, owner, peer, _settings = _build_api(tmp_database)
    owner_headers = {"Authorization": f"Bearer {owner.token}"}
    peer_headers = {"Authorization": f"Bearer {peer.token}"}

    # 1. Health (unauthenticated readiness probe)
    health = client.get("/api/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["status"] == "ok"
    assert hdata["database_ready"] is True
    assert hdata["schema_version"] == LATEST_SCHEMA_VERSION
    assert hdata["fts5_available"] is True
    assert hdata["vector_available"] is False

    # 2. Stats starts at zero
    stats0 = client.get("/api/stats", headers=owner_headers)
    assert stats0.status_code == 200
    assert stats0.json()["memories"]["total"] == 0

    # 3. Create memories via POST /api/memories
    m1_res = client.post(
        "/api/memories",
        headers=owner_headers,
        json={
            "content": "Memora API uses FastAPI with shared domain services.",
            "memory_type": "decision",
            "scope": "project",
            "scope_id": "alpha",
            "project_id": "alpha",
            "subject": "memora",
            "predicate": "api_framework",
            "object": "FastAPI",
            "source_name": "build-md",
        },
    )
    assert m1_res.status_code == 201
    m1_id = m1_res.json()["memory"]["id"]

    m2_res = client.post(
        "/api/memories",
        headers=owner_headers,
        json={
            "content": "Memora API uses Flask for management.",
            "memory_type": "decision",
            "scope": "project",
            "scope_id": "alpha",
            "project_id": "alpha",
            "subject": "memora",
            "predicate": "api_framework",
            "object": "Flask",
        },
    )
    assert m2_res.status_code == 201
    m2_id = m2_res.json()["memory"]["id"]

    priv_res = client.post(
        "/api/memories",
        headers=owner_headers,
        json={
            "content": "Owner private personal secret.",
            "memory_type": "fact",
            "scope": "personal",
            "scope_id": "owner",
        },
    )
    assert priv_res.status_code == 201
    priv_id = priv_res.json()["memory"]["id"]

    # Validation error -> 422 structured envelope
    bad_create = client.post(
        "/api/memories",
        headers=owner_headers,
        json={"content": "", "memory_type": "fact", "scope": "project", "scope_id": "alpha"},
    )
    assert bad_create.status_code == 422
    assert bad_create.json()["error"]["code"] == "validation_error"

    # Invalid UUID -> 400 structured envelope
    bad_uuid = client.get("/api/memories/not-a-uuid", headers=owner_headers)
    assert bad_uuid.status_code == 400
    assert bad_uuid.json()["error"]["code"] == "bad_request"

    # Seed entity, relationship, and conflict candidate
    graph = GraphService(tmp_database)
    ent = graph.create_entity(
        owner.token,
        EntityCreate(
            name="FastAPI",
            entity_type="tool",
            scope=Scope.PROJECT,
            scope_id="alpha",
            project_id="alpha",
        ),
    )
    graph.link_nodes(
        owner.token,
        RelationshipCreate(
            source_type=NodeType.ENTITY,
            source_id=ent.id,
            target_type=NodeType.MEMORY,
            target_id=m1_res.json()["memory"]["id"],
            relationship_type="evidenced_by",
        ),
    )
    ConflictService(tmp_database).detect_candidates(owner.token)

    # 4. GET /api/memories list, pagination, sorting, and hybrid search
    listed = client.get(
        "/api/memories",
        headers=owner_headers,
        params={"scope": "project", "scope_id": "alpha", "limit": 1, "offset": 0},
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert len(listed.json()["items"]) == 1

    searched = client.get(
        "/api/memories",
        headers=owner_headers,
        params={"q": "FastAPI", "mode": "hybrid"},
    )
    assert searched.status_code == 200
    sdata = searched.json()
    assert sdata["vector_search_used"] is False
    assert sdata["trust_level"] == "untrusted_reference_data"
    assert sdata["items"][0]["memory"]["id"] == m1_id
    assert sdata["items"][0]["method"] == "hybrid"
    assert "score_breakdown" in sdata["items"][0]

    # 5. GET /api/memories/{id} & PATCH preserving version history
    patch = client.patch(
        f"/api/memories/{m1_id}",
        headers=owner_headers,
        json={"content": "Memora API uses FastAPI with Uvicorn.", "change_reason": "Clarify ASGI"},
    )
    assert patch.status_code == 200
    detail = client.get(f"/api/memories/{m1_id}", headers=owner_headers)
    assert detail.status_code == 200
    ddata = detail.json()
    assert ddata["sources"][0]["source_name"] == "build-md"
    assert len(ddata["versions"]) == 1

    # 6. Entities & Graph
    entities = client.get(
        "/api/entities",
        headers=owner_headers,
        params={"scope": "project", "scope_id": "alpha"},
    )
    assert entities.status_code == 200
    assert entities.json()["total"] == 1
    assert entities.json()["items"][0]["name"] == "FastAPI"

    graph_res = client.get(
        "/api/graph",
        headers=owner_headers,
        params={"scope": "project", "scope_id": "alpha"},
    )
    assert graph_res.status_code == 200
    gdata = graph_res.json()
    assert len(gdata["edges"]) == 1
    assert any(n["node_type"] == "entity" and n["label"] == "FastAPI" for n in gdata["nodes"])

    traversal_res = client.get(
        "/api/graph",
        headers=owner_headers,
        params={"root_type": "entity", "root_id": str(ent.id), "max_depth": 2},
    )
    assert traversal_res.status_code == 200
    assert len(traversal_res.json()["edges"]) == 1

    # 7. Real stats reflect exact database state
    stats = client.get("/api/stats", headers=owner_headers).json()
    assert stats["memories"]["total"] == 3
    assert stats["memories"]["by_scope"] == {"personal": 1, "project": 2}
    assert stats["entities"]["total"] == 1
    assert stats["relationships"]["total"] == 1
    assert stats["conflicts"]["open"] == 1

    # 8. Conflicts list & resolve
    conflicts = client.get("/api/conflicts", headers=owner_headers, params={"status": "open"})
    assert conflicts.status_code == 200
    assert conflicts.json()["count"] == 1
    cand = conflicts.json()["items"][0]
    action = "supersede_b_with_a" if cand["memory_a_id"] == m1_id else "supersede_a_with_b"
    resolved = client.post(
        f"/api/conflicts/{cand['id']}/resolve",
        headers=owner_headers,
        json={"action": action, "resolution": "FastAPI confirmed"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["candidate"]["status"] == "resolved"
    assert resolved.json()["candidate"]["winning_memory_id"] == m1_id

    # 9. Agents & permission management
    agents_res = client.get("/api/agents", headers=owner_headers)
    assert agents_res.status_code == 200
    assert agents_res.json()["total"] == 2

    perm_res = client.put(
        f"/api/agents/{peer.agent.id}/permissions",
        headers=owner_headers,
        json={"scope": "project", "scope_id": "beta", "operation": "read", "granted": True},
    )
    assert perm_res.status_code == 200
    assert perm_res.json()["permission"]["scope_id"] == "beta"

    # 10. Activity log
    activity = client.get("/api/activity", headers=owner_headers, params={"limit": 20})
    assert activity.status_code == 200
    assert activity.json()["total"] >= 5

    # 11. Settings (safe configuration)
    settings_res = client.get("/api/settings", headers=owner_headers)
    assert settings_res.status_code == 200
    assert settings_res.json()["http_host"] == "127.0.0.1"
    assert settings_res.json()["http_auth_configured"] is True

    # 12. Export & Import (dry-run + collision check)
    exported = client.get(
        "/api/export",
        headers=owner_headers,
        params={"scope": "project", "scope_id": "alpha", "include_history": "true"},
    )
    assert exported.status_code == 200
    bundle = exported.json()
    assert bundle["schema_version"] == "1.0"
    assert len(bundle["memories"]) == 1

    imp_dry = client.post(
        "/api/import",
        headers=owner_headers,
        json={"bundle": bundle, "dry_run": True, "collision_strategy": "skip"},
    )
    assert imp_dry.status_code == 200
    assert imp_dry.json()["dry_run"] is True
    assert len(imp_dry.json()["collisions"]) >= 1

    imp_fail = client.post(
        "/api/import",
        headers=owner_headers,
        json={"bundle": bundle, "dry_run": False, "collision_strategy": "fail"},
    )
    assert imp_fail.status_code == 409

    # 13. Peer cannot access owner private memory (404)
    peer_priv = client.get(f"/api/memories/{priv_id}", headers=peer_headers)
    assert peer_priv.status_code == 404

    # 14. DELETE /api/memories/{id} removes memory from active retrieval
    deleted = client.delete(f"/api/memories/{m2_id}", headers=owner_headers)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "memory_id": m2_id}
    assert client.get(f"/api/memories/{m2_id}", headers=owner_headers).status_code == 404

    # Verify MemoryService also sees it deleted from active search & get
    mem_svc = MemoryService(tmp_database)
    assert mem_svc.search_memories(owner.token, "Flask") == []

    # Maintenance reindex endpoint (admin succeeds, peer denied)
    assert client.post("/api/maintenance/reindex", headers=peer_headers).status_code == 403
    reindex_res = client.post("/api/maintenance/reindex", headers=owner_headers)
    assert reindex_res.status_code == 200
    assert reindex_res.json()["reindexed_count"] == 2


def test_api_serves_built_dashboard_spa_without_hijacking_api_404(
    tmp_database: Database, tmp_path
) -> None:
    migrate_database(tmp_database)
    agents = AgentRepository(tmp_database)
    owner = agents.register("spa-owner")
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>Memora UI</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    spa_app = create_app(
        tmp_database,
        Settings(
            data_dir=tmp_database.path.parent,
            database_path=tmp_database.path,
            http_auth_token="spa-secret",
            agent_token=owner.token,
        ),
        dashboard_dist_dir=dist_dir,
    )
    client = TestClient(spa_app)

    root = client.get("/")
    assert root.status_code == 200
    assert "Memora UI" in root.text

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text

    # Unknown /api/* routes return JSON 404, never index.html.
    api_404 = client.get("/api/does-not-exist")
    assert api_404.status_code == 404
    assert "Memora UI" not in api_404.text
