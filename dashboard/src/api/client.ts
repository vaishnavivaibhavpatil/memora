import type {
  ActivityResponse,
  AgentsResponse,
  CandidateType,
  ConflictCandidate,
  ConflictStatus,
  ConflictsResponse,
  Entity,
  GraphResponse,
  HealthResponse,
  ImportReport,
  Memory,
  MemoryCreatePayload,
  MemoryDetailResponse,
  MemoryListResponse,
  MemorySearchResponse,
  MemoryStatus,
  MemoryUpdatePayload,
  PermissionOperation,
  ResolutionAction,
  RetrievalMode,
  SafeSettingsResponse,
  Scope,
  StatsResponse,
} from "../types/api";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(message: string, status: number, code: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      qs.set(key, String(value));
    }
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

async function requestJson<T>(
  path: string,
  token: string | null,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, { ...options, headers });
  const isJson = (response.headers.get("content-type") ?? "").includes("application/json");
  const body = isJson ? await response.json() : null;

  if (!response.ok) {
    const errObj = body && typeof body === "object" && "error" in body ? body.error : null;
    const message =
      errObj && typeof errObj === "object" && "message" in errObj && typeof errObj.message === "string"
        ? errObj.message
        : `Request failed with status ${response.status}`;
    const code =
      errObj && typeof errObj === "object" && "code" in errObj && typeof errObj.code === "string"
        ? errObj.code
        : "http_error";
    throw new ApiError(message, response.status, code);
  }

  return body as T;
}

export interface MemoryQueryParams {
  q?: string;
  mode?: RetrievalMode;
  scope?: Scope | "";
  scope_id?: string;
  project_id?: string;
  memory_type?: string;
  status?: MemoryStatus;
  sort?: "created_desc" | "created_asc" | "updated_desc" | "updated_asc" | "confidence_desc";
  offset?: number;
  limit?: number;
}

export interface GraphQueryParams {
  scope?: Scope | "";
  scope_id?: string;
  project_id?: string;
  entity_type?: string;
  relationship_type?: string;
  include_memories?: boolean;
  limit?: number;
}

export interface ActivityQueryParams {
  event_type?: string;
  actor_agent_id?: string;
  memory_id?: string;
  since?: string;
  until?: string;
  offset?: number;
  limit?: number;
}

export const memoraApi = {
  health(): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/api/health", null);
  },

  stats(token: string): Promise<StatsResponse> {
    return requestJson<StatsResponse>("/api/stats", token);
  },

  listMemories(token: string, params: MemoryQueryParams = {}): Promise<MemoryListResponse> {
    const qs = buildQuery({
      scope: params.scope || undefined,
      scope_id: params.scope_id,
      project_id: params.project_id,
      memory_type: params.memory_type,
      status: params.status,
      sort: params.sort,
      offset: params.offset,
      limit: params.limit,
    });
    return requestJson<MemoryListResponse>(`/api/memories${qs}`, token);
  },

  searchMemories(token: string, params: MemoryQueryParams): Promise<MemorySearchResponse> {
    const qs = buildQuery({
      q: params.q,
      mode: params.mode ?? "hybrid",
      scope: params.scope || undefined,
      scope_id: params.scope_id,
      project_id: params.project_id,
      memory_type: params.memory_type,
      status: params.status,
      limit: params.limit,
    });
    return requestJson<MemorySearchResponse>(`/api/memories${qs}`, token);
  },

  getMemory(token: string, id: string): Promise<MemoryDetailResponse> {
    return requestJson<MemoryDetailResponse>(`/api/memories/${encodeURIComponent(id)}`, token);
  },

  createMemory(token: string, payload: MemoryCreatePayload): Promise<{ memory: Memory }> {
    return requestJson<{ memory: Memory }>("/api/memories", token, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateMemory(
    token: string,
    id: string,
    payload: MemoryUpdatePayload,
  ): Promise<{ memory: Memory }> {
    return requestJson<{ memory: Memory }>(`/api/memories/${encodeURIComponent(id)}`, token, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  deleteMemory(token: string, id: string): Promise<{ deleted: boolean; memory_id: string }> {
    return requestJson<{ deleted: boolean; memory_id: string }>(
      `/api/memories/${encodeURIComponent(id)}`,
      token,
      { method: "DELETE" },
    );
  },

  listEntities(
    token: string,
    params: { scope?: Scope | ""; project_id?: string; entity_type?: string; limit?: number } = {},
  ): Promise<{ total: number; items: Entity[] }> {
    const qs = buildQuery({
      scope: params.scope || undefined,
      project_id: params.project_id,
      entity_type: params.entity_type,
      limit: params.limit,
    });
    return requestJson<{ total: number; items: Entity[] }>(`/api/entities${qs}`, token);
  },

  getGraph(token: string, params: GraphQueryParams = {}): Promise<GraphResponse> {
    const qs = buildQuery({
      scope: params.scope || undefined,
      scope_id: params.scope_id,
      project_id: params.project_id,
      entity_type: params.entity_type,
      relationship_type: params.relationship_type,
      include_memories: params.include_memories,
      limit: params.limit,
    });
    return requestJson<GraphResponse>(`/api/graph${qs}`, token);
  },

  listAgents(token: string): Promise<AgentsResponse> {
    return requestJson<AgentsResponse>("/api/agents", token);
  },

  updatePermission(
    token: string,
    agentId: string,
    payload: {
      scope: Scope;
      scope_id: string | null;
      operation: PermissionOperation;
      granted: boolean;
    },
  ): Promise<unknown> {
    return requestJson(`/api/agents/${encodeURIComponent(agentId)}/permissions`, token, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  listActivity(token: string, params: ActivityQueryParams = {}): Promise<ActivityResponse> {
    const qs = buildQuery({
      event_type: params.event_type,
      actor_agent_id: params.actor_agent_id,
      memory_id: params.memory_id,
      since: params.since,
      until: params.until,
      offset: params.offset,
      limit: params.limit,
    });
    return requestJson<ActivityResponse>(`/api/activity${qs}`, token);
  },

  listConflicts(
    token: string,
    params: { status?: ConflictStatus | ""; candidate_type?: CandidateType | ""; limit?: number } = {},
  ): Promise<ConflictsResponse> {
    const qs = buildQuery({
      status: params.status || undefined,
      candidate_type: params.candidate_type || undefined,
      limit: params.limit ?? 100,
    });
    return requestJson<ConflictsResponse>(`/api/conflicts${qs}`, token);
  },

  resolveConflict(
    token: string,
    candidateId: string,
    payload: { action: ResolutionAction; resolution: string },
  ): Promise<{ candidate: ConflictCandidate }> {
    return requestJson<{ candidate: ConflictCandidate }>(
      `/api/conflicts/${encodeURIComponent(candidateId)}/resolve`,
      token,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },

  getSettings(token: string): Promise<SafeSettingsResponse> {
    return requestJson<SafeSettingsResponse>("/api/settings", token);
  },

  exportBundle(
    token: string,
    options: {
      include_archived?: boolean;
      include_superseded?: boolean;
      include_history?: boolean;
      include_entities?: boolean;
      include_relationships?: boolean;
    } = {},
  ): Promise<Record<string, unknown>> {
    const qs = buildQuery(options);
    return requestJson<Record<string, unknown>>(`/api/export${qs}`, token);
  },

  importBundle(
    token: string,
    payload: {
      bundle: Record<string, unknown>;
      dry_run: boolean;
      collision_strategy: "skip" | "fail";
    },
  ): Promise<ImportReport> {
    return requestJson<ImportReport>("/api/import", token, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  reindexFts(token: string): Promise<{ reindexed_count: number }> {
    return requestJson<{ reindexed_count: number }>("/api/maintenance/reindex", token, {
      method: "POST",
    });
  },
};
