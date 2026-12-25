import { useState, type FormEvent } from "react";
import { Plus, Search, Trash2 } from "lucide-react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { scopeBadgeVariant, statusBadgeVariant } from "../components/badgeVariants";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Modal } from "../components/Modal";
import {
  EmptyState,
  ErrorBanner,
  LoadingState,
  SuccessBanner,
  UntrustedNotice,
} from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type {
  Memory,
  MemoryDetailResponse,
  MemoryStatus,
  RetrievalMode,
  Scope,
  SearchHitItem,
} from "../types/api";

const PAGE_SIZE = 15;

export function MemoriesPage() {
  const { token } = useAuth();
  const [searchInput, setSearchInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [mode, setMode] = useState<RetrievalMode>("hybrid");
  const [scope, setScope] = useState<Scope | "">("");
  const [projectId, setProjectId] = useState("");
  const [memoryType, setMemoryType] = useState("");
  const [status, setStatus] = useState<MemoryStatus>("active");
  const [sort, setSort] = useState<
    "created_desc" | "created_asc" | "updated_desc" | "updated_asc" | "confidence_desc"
  >("created_desc");
  const [offset, setOffset] = useState(0);

  const [banner, setBanner] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [detailTarget, setDetailTarget] = useState<MemoryDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingMemory, setEditingMemory] = useState<Memory | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Memory | null>(null);
  const [deleting, setDeleting] = useState(false);

  const listState = useAsyncData(async () => {
    if (activeQuery.trim()) {
      const res = await memoraApi.searchMemories(token!, {
        q: activeQuery.trim(),
        mode,
        scope,
        project_id: projectId.trim() || undefined,
        memory_type: memoryType.trim() || undefined,
        status,
        limit: PAGE_SIZE,
      });
      return { kind: "search" as const, data: res };
    }
    const res = await memoraApi.listMemories(token!, {
      scope,
      project_id: projectId.trim() || undefined,
      memory_type: memoryType.trim() || undefined,
      status,
      sort,
      offset,
      limit: PAGE_SIZE,
    });
    return { kind: "list" as const, data: res };
  }, [token, activeQuery, mode, scope, projectId, memoryType, status, sort, offset]);

  const handleSearchSubmit = (e: FormEvent) => {
    e.preventDefault();
    setOffset(0);
    setActiveQuery(searchInput.trim());
  };

  const openDetail = async (memoryId: string) => {
    setDetailLoading(true);
    setActionError(null);
    try {
      const detail = await memoraApi.getMemory(token!, memoryId);
      setDetailTarget(detail);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to load memory detail.");
    } finally {
      setDetailLoading(false);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setActionError(null);
    try {
      await memoraApi.deleteMemory(token!, deleteTarget.id);
      setBanner(`Memory ${deleteTarget.id.slice(0, 8)} was forgotten and removed from active search.`);
      setDeleteTarget(null);
      if (detailTarget?.memory.id === deleteTarget.id) setDetailTarget(null);
      listState.reload();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to delete memory.");
      setDeleteTarget(null);
    } finally {
      setDeleting(false);
    }
  };

  const searchHits: SearchHitItem[] =
    listState.data?.kind === "search" ? listState.data.data.items : [];
  const listItems: Memory[] = listState.data?.kind === "list" ? listState.data.data.items : [];
  const total = listState.data ? listState.data.data.total : 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Memories</h1>
          <p className="text-sm text-slate-600">
            Search, filter, inspect provenance/history, edit, or explicitly forget permitted
            memories.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            setEditingMemory(null);
            setEditorOpen(true);
          }}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-blue-700"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          New Memory
        </button>
      </div>

      <UntrustedNotice />

      {banner && <SuccessBanner message={banner} onDismiss={() => setBanner(null)} />}
      {actionError && <ErrorBanner message={actionError} />}

      {/* Search & filters */}
      <form
        onSubmit={handleSearchSubmit}
        className="space-y-3 rounded-xl border border-slate-200 bg-white p-4"
      >
        <div className="flex flex-wrap gap-2">
          <div className="relative min-w-[220px] flex-1">
            <Search
              className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              aria-label="Search memories"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search memory content..."
              className="w-full rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm"
            />
          </div>
          <select
            aria-label="Retrieval mode"
            value={mode}
            onChange={(e) => setMode(e.target.value as RetrievalMode)}
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
          >
            <option value="hybrid">Hybrid</option>
            <option value="keyword">Keyword (FTS5)</option>
            <option value="graph">Graph</option>
            <option value="semantic">Semantic (optional)</option>
          </select>
          <button
            type="submit"
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Search
          </button>
          {activeQuery && (
            <button
              type="button"
              onClick={() => {
                setSearchInput("");
                setActiveQuery("");
                setOffset(0);
              }}
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-700 hover:bg-slate-50"
            >
              Clear
            </button>
          )}
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <select
            aria-label="Filter by scope"
            value={scope}
            onChange={(e) => {
              setScope(e.target.value as Scope | "");
              setOffset(0);
            }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
          >
            <option value="">All scopes</option>
            <option value="personal">Personal</option>
            <option value="project">Project</option>
            <option value="session">Session</option>
          </select>
          <select
            aria-label="Filter by status"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as MemoryStatus);
              setOffset(0);
            }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
          >
            <option value="active">Active</option>
            <option value="archived">Archived</option>
            <option value="superseded">Superseded</option>
          </select>
          <input
            type="text"
            aria-label="Filter by project ID"
            value={projectId}
            onChange={(e) => {
              setProjectId(e.target.value);
              setOffset(0);
            }}
            placeholder="Project ID filter"
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
          <input
            type="text"
            aria-label="Filter by memory type"
            value={memoryType}
            onChange={(e) => {
              setMemoryType(e.target.value);
              setOffset(0);
            }}
            placeholder="Memory type filter"
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
        </div>

        {!activeQuery && (
          <div className="flex items-center gap-2 text-xs text-slate-600">
            <label htmlFor="memory-sort">Sort order:</label>
            <select
              id="memory-sort"
              value={sort}
              onChange={(e) => {
                setSort(e.target.value as typeof sort);
                setOffset(0);
              }}
              className="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
            >
              <option value="created_desc">Newest created</option>
              <option value="created_asc">Oldest created</option>
              <option value="updated_desc">Recently updated</option>
              <option value="updated_asc">Least recently updated</option>
              <option value="confidence_desc">Highest confidence</option>
            </select>
          </div>
        )}
      </form>

      {/* Honest search warnings */}
      {listState.data?.kind === "search" && listState.data.data.warnings.length > 0 && (
        <div className="space-y-2">
          {listState.data.data.warnings.map((w, idx) => (
            <div
              key={`${w.type}-${idx}`}
              className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
            >
              {w.message ?? w.type}
            </div>
          ))}
        </div>
      )}

      {/* Results */}
      {listState.loading ? (
        <LoadingState label="Loading memories..." />
      ) : listState.error ? (
        <ErrorBanner message={listState.error} onRetry={listState.reload} />
      ) : (listState.data?.kind === "search" ? searchHits.length : listItems.length) === 0 ? (
        <EmptyState
          title="No matching memories"
          description={
            activeQuery
              ? "Try a different search query, retrieval mode, or filter."
              : "No memories match the current filters."
          }
        />
      ) : (
        <div className="space-y-3">
          {(listState.data?.kind === "search"
            ? searchHits.map((hit) => ({ memory: hit.memory, hit }))
            : listItems.map((memory) => ({ memory, hit: null as SearchHitItem | null }))
          ).map(({ memory, hit }) => (
            <article
              key={memory.id}
              className="rounded-xl border border-slate-200 bg-white p-4 transition-colors hover:border-slate-300"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant={scopeBadgeVariant(memory.scope)}>
                    {memory.scope}:{memory.scope_id}
                  </Badge>
                  <Badge variant={statusBadgeVariant(memory.status)}>{memory.status}</Badge>
                  <Badge>{memory.memory_type}</Badge>
                  <span className="text-xs text-slate-500">
                    conf {Math.round(memory.confidence * 100)}%
                  </span>
                  {hit && (
                    <Badge variant="blue">
                      {hit.method} · score {hit.score.toFixed(3)}
                    </Badge>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => openDetail(memory.id)}
                    className="rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Inspect
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setEditingMemory(memory);
                      setEditorOpen(true);
                    }}
                    className="rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Edit
                  </button>
                  <button
                    type="button"
                    aria-label={`Forget memory ${memory.id}`}
                    onClick={() => setDeleteTarget(memory)}
                    className="rounded-md border border-rose-200 px-2 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </div>
              </div>
              {/* Rendered strictly as plain React text node — never dangerouslySetInnerHTML */}
              <p className="mt-2 whitespace-pre-wrap break-words text-sm text-slate-800">
                {memory.content}
              </p>
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500">
                <span className="font-mono">id: {memory.id.slice(0, 8)}</span>
                {memory.project_id && <span>project: {memory.project_id}</span>}
                <span>updated: {new Date(memory.updated_at).toLocaleString()}</span>
                {hit && hit.matched_terms.length > 0 && (
                  <span>matched: {hit.matched_terms.join(", ")}</span>
                )}
              </div>
            </article>
          ))}

          {!activeQuery && total > PAGE_SIZE && (
            <div className="flex items-center justify-between pt-2 text-xs text-slate-600">
              <span>
                Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
              </span>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={offset === 0}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 font-medium disabled:opacity-40"
                >
                  Previous
                </button>
                <button
                  type="button"
                  disabled={offset + PAGE_SIZE >= total}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 font-medium disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Detail Modal */}
      <Modal
        open={Boolean(detailTarget) || detailLoading}
        title="Memory Details &amp; History"
        onClose={() => setDetailTarget(null)}
        wide
      >
        {detailLoading ? (
          <LoadingState label="Loading provenance and version history..." />
        ) : (
          detailTarget && (
            <div className="space-y-5 text-sm">
              <UntrustedNotice />
              <div>
                <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
                  Content
                </div>
                <p className="mt-1 whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-slate-50 p-3 text-slate-900">
                  {detailTarget.memory.content}
                </p>
              </div>

              <dl className="grid gap-3 rounded-lg border border-slate-200 p-3 text-xs sm:grid-cols-2">
                <div>
                  <dt className="text-slate-500">ID</dt>
                  <dd className="font-mono text-slate-900">{detailTarget.memory.id}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Scope</dt>
                  <dd className="text-slate-900">
                    {detailTarget.memory.scope}:{detailTarget.memory.scope_id}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Confidence</dt>
                  <dd className="text-slate-900">
                    {Math.round(detailTarget.memory.confidence * 100)}%
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Sensitivity</dt>
                  <dd className="text-slate-900">{detailTarget.memory.sensitivity}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Valid from</dt>
                  <dd className="text-slate-900">
                    {detailTarget.memory.valid_from
                      ? new Date(detailTarget.memory.valid_from).toLocaleString()
                      : "Unbounded"}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Valid until</dt>
                  <dd className="text-slate-900">
                    {detailTarget.memory.valid_until
                      ? new Date(detailTarget.memory.valid_until).toLocaleString()
                      : "Unbounded"}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Expires at</dt>
                  <dd className="text-slate-900">
                    {detailTarget.memory.expires_at
                      ? new Date(detailTarget.memory.expires_at).toLocaleString()
                      : "Never"}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Created / Updated</dt>
                  <dd className="text-slate-900">
                    {new Date(detailTarget.memory.created_at).toLocaleString()} /{" "}
                    {new Date(detailTarget.memory.updated_at).toLocaleString()}
                  </dd>
                </div>
              </dl>

              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Provenance Sources ({detailTarget.sources.length})
                </h3>
                {detailTarget.sources.length === 0 ? (
                  <p className="mt-1 text-xs text-slate-500">No source records attached.</p>
                ) : (
                  <ul className="mt-2 space-y-1.5 text-xs">
                    {detailTarget.sources.map((src) => (
                      <li
                        key={src.id}
                        className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2"
                      >
                        <span className="font-medium">{src.source_type}</span>
                        {src.source_name && <span> · {src.source_name}</span>}
                        {src.source_reference && (
                          <span className="text-slate-500"> ({src.source_reference})</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Version History ({detailTarget.versions.length})
                </h3>
                {detailTarget.versions.length === 0 ? (
                  <p className="mt-1 text-xs text-slate-500">No prior versions recorded yet.</p>
                ) : (
                  <ul className="mt-2 space-y-2 text-xs">
                    {detailTarget.versions.map((ver) => (
                      <li
                        key={ver.id}
                        className="rounded-md border border-slate-200 bg-slate-50 p-3"
                      >
                        <div className="flex justify-between gap-2 font-medium text-slate-700">
                          <span>Version {ver.version}</span>
                          <span>{new Date(ver.changed_at).toLocaleString()}</span>
                        </div>
                        {ver.change_reason && (
                          <p className="mt-1 text-slate-600">Reason: {ver.change_reason}</p>
                        )}
                        <p className="mt-1 whitespace-pre-wrap break-words text-slate-800">
                          {ver.snapshot.content}
                        </p>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )
        )}
      </Modal>

      {/* Create / Edit Modal */}
      <MemoryEditorModal
        key={editingMemory?.id ?? (editorOpen ? "new-open" : "new-closed")}
        open={editorOpen}
        existing={editingMemory}
        onClose={() => setEditorOpen(false)}
        onSaved={(message) => {
          setEditorOpen(false);
          setBanner(message);
          listState.reload();
        }}
      />

      {/* Explicit Forget Confirmation */}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="Forget this memory?"
        message="This permanently removes the memory, its version history, provenance sources, and incident relationships from SQLite and active search indexes. A minimal audit event is retained."
        confirmLabel="Forget Memory"
        destructive
        busy={deleting}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={handleDeleteConfirm}
      />
    </div>
  );
}

function MemoryEditorModal({
  open,
  existing,
  onClose,
  onSaved,
}: {
  open: boolean;
  existing: Memory | null;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const { token } = useAuth();
  const [content, setContent] = useState(existing?.content ?? "");
  const [memoryType, setMemoryType] = useState(existing?.memory_type ?? "fact");
  const [scope, setScope] = useState<Scope>(existing?.scope ?? "project");
  const [scopeId, setScopeId] = useState(existing?.scope_id ?? "default");
  const [projectId, setProjectId] = useState(existing?.project_id ?? "");
  const [confidence, setConfidence] = useState(String(existing?.confidence ?? 1.0));
  const [sourceName, setSourceName] = useState("");
  const [changeReason, setChangeReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Sync form when switching between create/edit targets.
  const formKey = existing ? existing.id : "new";

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    const parsedConf = Number(confidence);
    if (Number.isNaN(parsedConf) || parsedConf < 0 || parsedConf > 1) {
      setError("Confidence must be between 0.0 and 1.0.");
      setSaving(false);
      return;
    }
    try {
      if (existing) {
        await memoraApi.updateMemory(token!, existing.id, {
          content,
          memory_type: memoryType,
          scope,
          scope_id: scopeId,
          project_id: projectId.trim() || null,
          confidence: parsedConf,
          change_reason: changeReason.trim() || null,
        });
        onSaved("Memory updated and prior version snapshot preserved.");
      } else {
        await memoraApi.createMemory(token!, {
          content,
          memory_type: memoryType,
          scope,
          scope_id: scopeId,
          project_id: projectId.trim() || null,
          source_type: "user",
          confidence: parsedConf,
          source_name: sourceName.trim() || null,
        });
        onSaved("Memory saved and indexed.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={existing ? "Edit Memory" : "Create Memory"}
      onClose={onClose}
      wide
    >
      <form key={formKey} onSubmit={handleSubmit} className="space-y-4">
        {error && <ErrorBanner message={error} />}
        <div>
          <label htmlFor="mem-content" className="block text-sm font-medium text-slate-700">
            Content
          </label>
          <textarea
            id="mem-content"
            required
            rows={4}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor="mem-type" className="block text-sm font-medium text-slate-700">
              Memory Type
            </label>
            <input
              id="mem-type"
              required
              value={memoryType}
              onChange={(e) => setMemoryType(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label htmlFor="mem-conf" className="block text-sm font-medium text-slate-700">
              Confidence (0–1)
            </label>
            <input
              id="mem-conf"
              type="number"
              step="0.05"
              min="0"
              max="1"
              value={confidence}
              onChange={(e) => setConfidence(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label htmlFor="mem-scope" className="block text-sm font-medium text-slate-700">
              Scope
            </label>
            <select
              id="mem-scope"
              value={scope}
              onChange={(e) => setScope(e.target.value as Scope)}
              className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            >
              <option value="personal">personal</option>
              <option value="project">project</option>
              <option value="session">session</option>
            </select>
          </div>
          <div>
            <label htmlFor="mem-scope-id" className="block text-sm font-medium text-slate-700">
              Scope ID
            </label>
            <input
              id="mem-scope-id"
              required
              value={scopeId}
              onChange={(e) => setScopeId(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label htmlFor="mem-project" className="block text-sm font-medium text-slate-700">
              Project ID (optional)
            </label>
            <input
              id="mem-project"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          {existing ? (
            <div>
              <label htmlFor="mem-reason" className="block text-sm font-medium text-slate-700">
                Change Reason (optional)
              </label>
              <input
                id="mem-reason"
                value={changeReason}
                onChange={(e) => setChangeReason(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
          ) : (
            <div>
              <label htmlFor="mem-source" className="block text-sm font-medium text-slate-700">
                Source Name (optional)
              </label>
              <input
                id="mem-source"
                value={sourceName}
                onChange={(e) => setSourceName(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={saving}
            className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
          >
            {saving ? "Saving..." : existing ? "Save Changes" : "Create Memory"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
