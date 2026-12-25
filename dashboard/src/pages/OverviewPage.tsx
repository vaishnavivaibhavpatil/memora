import { RefreshCw } from "lucide-react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { EmptyState, ErrorBanner, LoadingState } from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type { PageId } from "../layouts/AppLayout";

function BreakdownBars({
  title,
  entries,
  total,
}: {
  title: string;
  entries: Record<string, number>;
  total: number;
}) {
  const rows = Object.entries(entries).sort((a, b) => b[1] - a[1]);
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
      {rows.length === 0 ? (
        <p className="mt-3 text-sm text-slate-500">No records yet.</p>
      ) : (
        <ul className="mt-4 space-y-3">
          {rows.map(([label, count]) => {
            const pct = total > 0 ? Math.round((count / total) * 100) : 0;
            return (
              <li key={label}>
                <div className="flex justify-between text-xs">
                  <span className="font-medium capitalize text-slate-700">{label}</span>
                  <span className="text-slate-500">
                    {count} ({pct}%)
                  </span>
                </div>
                <div className="mt-1 h-2 w-full overflow-hidden rounded-full bg-slate-100">
                  <div
                    className="h-full rounded-full bg-blue-600 transition-all"
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export function OverviewPage({ onNavigate }: { onNavigate: (page: PageId) => void }) {
  const { token } = useAuth();
  const statsState = useAsyncData(() => memoraApi.stats(token!), [token]);
  const activityState = useAsyncData(() => memoraApi.listActivity(token!, { limit: 8 }), [token]);

  const reloadAll = () => {
    statsState.reload();
    activityState.reload();
  };

  if (statsState.loading) return <LoadingState label="Loading overview metrics..." />;
  if (statsState.error || !statsState.data) {
    return (
      <ErrorBanner
        message={statsState.error ?? "Unable to load database statistics."}
        onRetry={reloadAll}
      />
    );
  }

  const stats = statsState.data;
  const search = stats.search;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Overview</h1>
          <p className="text-sm text-slate-600">
            Real-time statistics for your permitted local SQLite memory store (schema v
            {stats.schema_version}).
          </p>
        </div>
        <button
          type="button"
          onClick={reloadAll}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          Refresh
        </button>
      </div>

      {/* Stat cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">Memories</div>
          <div className="mt-2 text-2xl font-semibold text-slate-900">{stats.memories.total}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">Entities</div>
          <div className="mt-2 text-2xl font-semibold text-slate-900">{stats.entities.total}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Relationships
          </div>
          <div className="mt-2 text-2xl font-semibold text-slate-900">
            {stats.relationships.total}
          </div>
        </div>
        <button
          type="button"
          onClick={() => onNavigate("conflicts")}
          className="rounded-xl border border-slate-200 bg-white p-5 text-left hover:border-blue-300"
        >
          <div className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Open Conflicts
          </div>
          <div className="mt-2 text-2xl font-semibold text-slate-900">{stats.conflicts.open}</div>
        </button>
      </div>

      {stats.memories.total === 0 ? (
        <EmptyState
          title="No memories stored yet"
          description="Your local Memora database is initialized and ready. Create your first memory or connect an MCP client to begin storing persistent context."
          action={
            <button
              type="button"
              onClick={() => onNavigate("memories")}
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
            >
              Go to Memories
            </button>
          }
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-3">
          <BreakdownBars
            title="By scope"
            entries={stats.memories.by_scope}
            total={stats.memories.total}
          />
          <BreakdownBars
            title="By status"
            entries={stats.memories.by_status}
            total={stats.memories.total}
          />
          <BreakdownBars
            title="By type"
            entries={stats.memories.by_type}
            total={stats.memories.total}
          />
        </div>
      )}

      {/* Search capabilities + recent activity */}
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold text-slate-900">Search &amp; Index Status</h2>
          <dl className="mt-4 space-y-3 text-sm">
            <div className="flex items-center justify-between gap-2">
              <dt className="text-slate-600">Keyword Search (FTS5)</dt>
              <dd className="flex items-center gap-2">
                <Badge variant={search.fts5_available ? "emerald" : "rose"}>
                  {search.fts5_available ? "Available" : "Unavailable"}
                </Badge>
                {search.fts5_available && (
                  <Badge variant={search.fts5_in_sync ? "emerald" : "amber"}>
                    {search.fts5_in_sync
                      ? `In sync (${search.fts5_indexed_count}/${search.active_memory_count})`
                      : `Drift (${search.fts5_indexed_count}/${search.active_memory_count})`}
                  </Badge>
                )}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-2">
              <dt className="text-slate-600">Optional Vector Search</dt>
              <dd>
                <Badge
                  variant={
                    search.vector_available
                      ? "emerald"
                      : search.vector_enabled
                        ? "amber"
                        : "slate"
                  }
                >
                  {search.vector_available
                    ? `${search.vector_backend} ready`
                    : search.vector_enabled
                      ? `${search.vector_backend} unavailable`
                      : "Disabled"}
                </Badge>
              </dd>
            </div>
            {search.vector_reason && (
              <p className="text-xs text-slate-500">{search.vector_reason}</p>
            )}
            <div className="flex items-center justify-between gap-2">
              <dt className="text-slate-600">Retrieval Modes</dt>
              <dd className="flex flex-wrap gap-1">
                {search.retrieval_modes.map((mode) => (
                  <Badge key={mode} variant="blue">
                    {mode}
                  </Badge>
                ))}
              </dd>
            </div>
          </dl>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Recent Activity</h2>
            <button
              type="button"
              onClick={() => onNavigate("activity")}
              className="text-xs font-medium text-blue-600 hover:underline"
            >
              View all
            </button>
          </div>
          {activityState.loading ? (
            <p className="mt-4 text-sm text-slate-500">Loading activity...</p>
          ) : activityState.error ? (
            <p className="mt-4 text-sm text-rose-700">{activityState.error}</p>
          ) : !activityState.data || activityState.data.items.length === 0 ? (
            <p className="mt-4 text-sm text-slate-500">No audit events recorded yet.</p>
          ) : (
            <ul className="mt-3 divide-y divide-slate-100">
              {activityState.data.items.map((ev) => (
                <li key={ev.id} className="flex items-center justify-between gap-3 py-2 text-xs">
                  <span className="font-mono text-slate-800">{ev.event_type}</span>
                  <span className="shrink-0 text-slate-500">
                    {new Date(ev.created_at).toLocaleString()}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
