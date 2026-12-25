export type Scope = "personal" | "project" | "session";
export type MemoryStatus = "active" | "archived" | "superseded" | "deleted";
export type SourceType = "user" | "agent" | "import" | "system";
export type PermissionOperation = "read" | "write" | "update" | "delete" | "export";
export type RetrievalMode = "keyword" | "graph" | "semantic" | "hybrid";
export type ConflictStatus = "open" | "resolved" | "dismissed";
export type CandidateType = "duplicate" | "conflict";
export type ResolutionAction =
  | "keep_both"
  | "keep_a"
  | "keep_b"
  | "supersede_a_with_b"
  | "supersede_b_with_a"
  | "archive_a"
  | "archive_b"
  | "dismiss";

export interface HealthResponse {
  status: string;
  database_ready: boolean;
  schema_version: number;
  latest_schema_version: number;
  fts5_available: boolean;
  vector_available: boolean;
}

export interface SearchCapabilities {
  fts5_available: boolean;
  fts5_indexed_count: number;
  active_memory_count: number;
  fts5_in_sync: boolean;
  fts5_error: string | null;
  vector_backend: string;
  vector_enabled: boolean;
  vector_available: boolean;
  vector_provider: string | null;
  vector_model: string | null;
  vector_index_version: string;
  vector_indexed_count: number;
  vector_reason: string | null;
  retrieval_modes: string[];
}

export interface StatsResponse {
  schema_version: number;
  memories: {
    total: number;
    by_scope: Record<string, number>;
    by_status: Record<string, number>;
    by_type: Record<string, number>;
  };
  entities: { total: number };
  relationships: { total: number };
  conflicts: {
    total: number;
    open: number;
    resolved: number;
    dismissed: number;
  };
  search: SearchCapabilities;
}

export interface Memory {
  id: string;
  content: string;
  memory_type: string;
  scope: Scope;
  scope_id: string;
  project_id: string | null;
  source_agent_id: string | null;
  source_type: SourceType;
  confidence: number;
  status: MemoryStatus;
  sensitivity: string;
  valid_from: string | null;
  valid_until: string | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
  metadata: Record<string, unknown>;
  subject: string | null;
  predicate: string | null;
  object: string | null;
  idempotency_key: string | null;
  superseded_by_memory_id: string | null;
}

export interface MemorySource {
  id: string;
  memory_id: string;
  source_type: string;
  source_name: string | null;
  source_reference: string | null;
  imported_at: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface MemoryVersion {
  id: string;
  memory_id: string;
  version: number;
  snapshot: Memory;
  changed_by_agent_id: string | null;
  changed_at: string;
  changed_fields: string[];
  change_reason: string | null;
}

export interface Feedback {
  id: string;
  memory_id: string;
  agent_id: string | null;
  useful: boolean;
  reason: string | null;
  created_at: string;
}

export interface ScoreBreakdown {
  text_relevance: number;
  graph_relevance: number;
  semantic_relevance: number;
  recency: number;
  confidence: number;
  temporal_validity: number;
  feedback: number;
  scope_project_relevance: number;
  weighted_base_score: number;
  feedback_adjustment: number;
  raw_fts_score: number | null;
  raw_semantic_similarity: number | null;
  graph_distance: number | null;
  weights_used: Record<string, number>;
  total_score: number;
}

export interface SearchHitItem {
  memory: Memory;
  score: number;
  method: string;
  retrieval_methods: string[];
  matched_terms: string[];
  graph_distance: number | null;
  sources: MemorySource[];
  feedback_summary: {
    useful_count: number;
    not_useful_count: number;
    net_score: number;
  };
  score_breakdown: ScoreBreakdown;
}

export interface MemoryListResponse {
  trust_level: string;
  security_notice: string;
  total: number;
  offset: number;
  limit: number;
  sort?: string;
  items: Memory[];
}

export interface MemorySearchResponse {
  trust_level: string;
  security_notice: string;
  query: string;
  mode: RetrievalMode;
  capabilities_used: string[];
  vector_search_used: boolean;
  vector_status: {
    backend: string;
    enabled: boolean;
    available: boolean;
    reason: string | null;
  };
  warnings: Array<{ type: string; message?: string }>;
  total: number;
  offset: number;
  limit: number;
  items: SearchHitItem[];
}

export interface MemoryDetailResponse {
  trust_level: string;
  memory: Memory;
  sources: MemorySource[];
  versions: MemoryVersion[];
  feedback: Feedback[];
}

export interface MemoryCreatePayload {
  content: string;
  memory_type: string;
  scope: Scope;
  scope_id: string;
  project_id?: string | null;
  source_type?: SourceType;
  confidence?: number;
  sensitivity?: string;
  valid_from?: string | null;
  valid_until?: string | null;
  expires_at?: string | null;
  subject?: string | null;
  predicate?: string | null;
  object?: string | null;
  source_name?: string | null;
  source_reference?: string | null;
}

export interface MemoryUpdatePayload {
  content?: string;
  memory_type?: string;
  scope?: Scope;
  scope_id?: string;
  project_id?: string | null;
  confidence?: number;
  sensitivity?: string;
  valid_from?: string | null;
  valid_until?: string | null;
  expires_at?: string | null;
  subject?: string | null;
  predicate?: string | null;
  object?: string | null;
  change_reason?: string | null;
}

export interface Entity {
  id: string;
  name: string;
  entity_type: string;
  canonical_name: string;
  scope: Scope;
  scope_id: string;
  project_id: string | null;
  metadata: Record<string, unknown>;
  created_by_agent_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface GraphNodeData {
  id: string;
  node_type: "entity" | "memory";
  node_id: string;
  label: string;
  entity_type?: string;
  memory_type?: string;
  scope: Scope | null;
  scope_id: string | null;
  project_id: string | null;
  depth?: number;
}

export interface Relationship {
  id: string;
  source_type: "entity" | "memory";
  source_id: string;
  target_type: "entity" | "memory";
  target_id: string;
  relationship_type: string;
  directed: boolean;
  metadata: Record<string, unknown>;
  created_by_agent_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface GraphResponse {
  nodes: GraphNodeData[];
  edges: Relationship[];
  truncated: boolean;
}

export interface AgentRecord {
  id: string;
  name: string;
  description: string | null;
  identity_type: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AgentPermissionRecord {
  id: string;
  scope: Scope;
  scope_id: string | null;
  operation: PermissionOperation;
  granted: boolean;
  created_at: string;
}

export interface AgentSummary {
  agent: AgentRecord;
  permissions: AgentPermissionRecord[];
}

export interface AgentsResponse {
  total: number;
  items: AgentSummary[];
}

export interface ActivityEvent {
  id: string;
  event_type: string;
  actor_agent_id: string | null;
  memory_id: string | null;
  entity_id: string | null;
  relationship_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface ActivityResponse {
  total: number;
  offset: number;
  limit: number;
  items: ActivityEvent[];
}

export interface ConflictCandidate {
  id: string;
  memory_a_id: string;
  memory_b_id: string;
  candidate_type: CandidateType;
  match_kind: string;
  reason: string;
  similarity: number;
  details: Record<string, unknown>;
  status: ConflictStatus;
  resolution: string | null;
  resolution_action: ResolutionAction | null;
  winning_memory_id: string | null;
  resolved_by_agent_id: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
  is_heuristic: boolean;
}

export interface ConflictsResponse {
  offset: number;
  limit: number;
  count: number;
  items: ConflictCandidate[];
}

export interface SafeSettingsResponse {
  data_dir: string;
  database_path: string;
  schema_version: number;
  latest_schema_version: number;
  log_level: string;
  mcp_transport: string;
  http_host: string;
  http_port: number;
  cors_allowed_origins: string[];
  http_auth_configured: boolean;
  agent_token_configured: boolean;
  vector_backend: string;
  vector_provider: string | null;
  embedding_model: string | null;
  vector_index_version: string;
  context_default_max_chars: number;
  context_default_max_tokens: number | null;
  retention_days: number | null;
  caller_agent_id: string;
  capabilities: SearchCapabilities;
}

export interface ImportItemOutcome {
  item_type: "memory" | "entity" | "relationship";
  item_id: string;
  action: "create" | "skip" | "collision";
  reason: string | null;
}

export interface ImportReport {
  schema_version: string;
  dry_run: boolean;
  collision_strategy: "skip" | "fail";
  memories_created: number;
  memories_skipped: number;
  entities_created: number;
  entities_skipped: number;
  relationships_created: number;
  relationships_skipped: number;
  collisions: ImportItemOutcome[];
  items: ImportItemOutcome[];
  warnings: string[];
}
