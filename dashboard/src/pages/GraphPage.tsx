import { useMemo, useState } from "react";
import { Background, Controls, ReactFlow, type Edge, type Node } from "@xyflow/react";
import { List, Network } from "lucide-react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { scopeBadgeVariant } from "../components/badgeVariants";
import { EmptyState, ErrorBanner, LoadingState, UntrustedNotice } from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type { GraphNodeData, Scope } from "../types/api";

export function GraphPage() {
  const { token } = useAuth();
  const [scope, setScope] = useState<Scope | "">("");
  const [projectId, setProjectId] = useState("");
  const [entityType, setEntityType] = useState("");
  const [viewMode, setViewMode] = useState<"graph" | "table">("graph");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  const graphState = useAsyncData(
    () =>
      memoraApi.getGraph(token!, {
        scope,
        project_id: projectId.trim() || undefined,
        entity_type: entityType.trim() || undefined,
        include_memories: true,
        limit: 120,
      }),
    [token, scope, projectId, entityType],
  );

  const flowElements = useMemo(() => {
    const rawNodes = graphState.data?.nodes ?? [];
    const rawEdges = graphState.data?.edges ?? [];
    const cols = Math.max(1, Math.ceil(Math.sqrt(rawNodes.length)));
    const nodes: Node[] = rawNodes.map((n, index) => ({
      id: n.id,
      position: {
        x: (index % cols) * 230,
        y: Math.floor(index / cols) * 110,
      },
      data: { label: `${n.node_type === "entity" ? "Entity" : "Memory"}: ${n.label}` },
      style: {
        borderRadius: 10,
        padding: 10,
        width: 195,
        fontSize: 12,
        border:
          selectedNodeId === n.id
            ? "2px solid #2563eb"
            : n.node_type === "entity"
              ? "1px solid #6366f1"
              : "1px solid #cbd5e1",
        background: n.node_type === "entity" ? "#eef2ff" : "#ffffff",
      },
    }));
    const edges: Edge[] = rawEdges.map((r) => ({
      id: r.id,
      source: `${r.source_type}:${r.source_id}`,
      target: `${r.target_type}:${r.target_id}`,
      label: r.relationship_type,
      animated: !r.directed,
    }));
    return { nodes, edges };
  }, [graphState.data, selectedNodeId]);

  const nodeMap = useMemo(() => {
    const map = new Map<string, GraphNodeData>();
    for (const node of graphState.data?.nodes ?? []) {
      map.set(node.id, node);
    }
    return map;
  }, [graphState.data]);

  const selectedNode = selectedNodeId ? nodeMap.get(selectedNodeId) ?? null : null;
  const connectedEdges = useMemo(() => {
    if (!selectedNodeId || !graphState.data) return [];
    return graphState.data.edges.filter(
      (r) =>
        `${r.source_type}:${r.source_id}` === selectedNodeId ||
        `${r.target_type}:${r.target_id}` === selectedNodeId,
    );
  }, [selectedNodeId, graphState.data]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Knowledge Graph</h1>
          <p className="text-sm text-slate-600">
            Explore real entities, memories, and explicit relationships within your permitted
            scopes.
          </p>
        </div>
        <div className="inline-flex rounded-lg border border-slate-300 bg-white p-0.5" role="group" aria-label="Graph view mode">
          <button
            type="button"
            onClick={() => setViewMode("graph")}
            aria-pressed={viewMode === "graph"}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium ${
              viewMode === "graph" ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-50"
            }`}
          >
            <Network className="h-3.5 w-3.5" aria-hidden="true" />
            Graph
          </button>
          <button
            type="button"
            onClick={() => setViewMode("table")}
            aria-pressed={viewMode === "table"}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium ${
              viewMode === "table" ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-50"
            }`}
          >
            <List className="h-3.5 w-3.5" aria-hidden="true" />
            Accessible Table
          </button>
        </div>
      </div>

      <UntrustedNotice />

      <div className="grid gap-2 rounded-xl border border-slate-200 bg-white p-4 sm:grid-cols-3">
        <select
          aria-label="Filter graph by scope"
          value={scope}
          onChange={(e) => setScope(e.target.value as Scope | "")}
          className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
        >
          <option value="">All scopes</option>
          <option value="personal">Personal</option>
          <option value="project">Project</option>
          <option value="session">Session</option>
        </select>
        <input
          type="text"
          aria-label="Filter graph by project ID"
          value={projectId}
          onChange={(e) => setProjectId(e.target.value)}
          placeholder="Project ID filter"
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        />
        <input
          type="text"
          aria-label="Filter graph by entity type"
          value={entityType}
          onChange={(e) => setEntityType(e.target.value)}
          placeholder="Entity type filter"
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        />
      </div>

      {graphState.loading ? (
        <LoadingState label="Loading graph nodes and edges..." />
      ) : graphState.error ? (
        <ErrorBanner message={graphState.error} onRetry={graphState.reload} />
      ) : !graphState.data || graphState.data.nodes.length === 0 ? (
        <EmptyState
          title="No graph nodes available"
          description="Entities and memories linked by relationships will appear here once created."
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="lg:col-span-2">
            {viewMode === "graph" ? (
              <div className="h-[460px] overflow-hidden rounded-xl border border-slate-200 bg-white">
                <ReactFlow
                  nodes={flowElements.nodes}
                  edges={flowElements.edges}
                  fitView
                  onNodeClick={(_evt, node) => setSelectedNodeId(node.id)}
                >
                  <Background />
                  <Controls />
                </ReactFlow>
              </div>
            ) : (
              <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                <table className="w-full text-left text-sm">
                  <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-600">
                    <tr>
                      <th className="px-4 py-2.5">Type</th>
                      <th className="px-4 py-2.5">Label</th>
                      <th className="px-4 py-2.5">Scope</th>
                      <th className="px-4 py-2.5">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {graphState.data.nodes.map((node) => (
                      <tr
                        key={node.id}
                        className={selectedNodeId === node.id ? "bg-blue-50/60" : ""}
                      >
                        <td className="px-4 py-2.5">
                          <Badge variant={node.node_type === "entity" ? "indigo" : "slate"}>
                            {node.node_type}
                          </Badge>
                        </td>
                        <td className="max-w-xs truncate px-4 py-2.5 text-slate-800">
                          {node.label}
                        </td>
                        <td className="px-4 py-2.5">
                          {node.scope && (
                            <Badge variant={scopeBadgeVariant(node.scope)}>
                              {node.scope}:{node.scope_id}
                            </Badge>
                          )}
                        </td>
                        <td className="px-4 py-2.5">
                          <button
                            type="button"
                            onClick={() => setSelectedNodeId(node.id)}
                            className="text-xs font-medium text-blue-600 hover:underline"
                          >
                            Inspect
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <aside className="rounded-xl border border-slate-200 bg-white p-4">
            <h2 className="text-sm font-semibold text-slate-900">Selected Node</h2>
            {!selectedNode ? (
              <p className="mt-2 text-sm text-slate-500">
                Select any node in the graph or table to inspect its metadata and connected
                relationships.
              </p>
            ) : (
              <div className="mt-3 space-y-3 text-sm">
                <div className="flex flex-wrap gap-1.5">
                  <Badge variant={selectedNode.node_type === "entity" ? "indigo" : "slate"}>
                    {selectedNode.node_type}
                  </Badge>
                  {selectedNode.scope && (
                    <Badge variant={scopeBadgeVariant(selectedNode.scope)}>
                      {selectedNode.scope}:{selectedNode.scope_id}
                    </Badge>
                  )}
                </div>
                <p className="break-words font-medium text-slate-900">{selectedNode.label}</p>
                <p className="font-mono text-[11px] text-slate-500">{selectedNode.node_id}</p>

                <div className="border-t border-slate-100 pt-3">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Connections ({connectedEdges.length})
                  </h3>
                  {connectedEdges.length === 0 ? (
                    <p className="mt-1 text-xs text-slate-500">No visible edges.</p>
                  ) : (
                    <ul className="mt-2 space-y-2 text-xs">
                      {connectedEdges.map((edge) => {
                        const srcKey = `${edge.source_type}:${edge.source_id}`;
                        const dstKey = `${edge.target_type}:${edge.target_id}`;
                        const otherKey = srcKey === selectedNode.id ? dstKey : srcKey;
                        const other = nodeMap.get(otherKey);
                        return (
                          <li
                            key={edge.id}
                            className="rounded-md border border-slate-200 bg-slate-50 p-2"
                          >
                            <div className="font-mono text-slate-600">
                              {edge.relationship_type} ({edge.directed ? "directed" : "undirected"})
                            </div>
                            <button
                              type="button"
                              onClick={() => setSelectedNodeId(otherKey)}
                              className="mt-0.5 text-left font-medium text-blue-600 hover:underline"
                            >
                              {other?.label ?? otherKey}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </div>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
