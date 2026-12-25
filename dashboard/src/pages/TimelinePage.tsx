import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { scopeBadgeVariant, statusBadgeVariant } from "../components/badgeVariants";
import { EmptyState, ErrorBanner, LoadingState, UntrustedNotice } from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";

interface TimelineEntry {
  id: string;
  kind: "memory" | "lifecycle_event";
  eventTime: string;
  recordedTime: string;
  title: string;
  subtitle: string;
  scope?: string;
  status?: string;
}

export function TimelinePage() {
  const { token } = useAuth();
  const timelineState = useAsyncData(async () => {
    const [active, archived, superseded, events] = await Promise.all([
      memoraApi.listMemories(token!, { status: "active", limit: 50 }),
      memoraApi.listMemories(token!, { status: "archived", limit: 25 }),
      memoraApi.listMemories(token!, { status: "superseded", limit: 25 }),
      memoraApi.listActivity(token!, { limit: 40 }),
    ]);

    const entries: TimelineEntry[] = [];
    for (const mem of [...active.items, ...archived.items, ...superseded.items]) {
      entries.push({
        id: `mem-${mem.id}`,
        kind: "memory",
        eventTime: mem.valid_from ?? mem.updated_at,
        recordedTime: mem.created_at,
        title: mem.content,
        subtitle: mem.valid_from
          ? "Event validity time (valid_from) differs from record creation time"
          : "No separate valid_from timestamp; ordered by last update",
        scope: `${mem.scope}:${mem.scope_id}`,
        status: mem.status,
      });
    }
    for (const ev of events.items) {
      if (
        ev.event_type.startsWith("memory.") ||
        ev.event_type.startsWith("conflict.") ||
        ev.event_type.startsWith("search_index.")
      ) {
        entries.push({
          id: `ev-${ev.id}`,
          kind: "lifecycle_event",
          eventTime: ev.created_at,
          recordedTime: ev.created_at,
          title: ev.event_type,
          subtitle: ev.memory_id ? `memory_id: ${ev.memory_id}` : "System / scope event",
        });
      }
    }

    entries.sort((a, b) => new Date(b.eventTime).getTime() - new Date(a.eventTime).getTime());
    return entries;
  }, [token]);

  if (timelineState.loading) return <LoadingState label="Building chronological timeline..." />;
  if (timelineState.error) {
    return <ErrorBanner message={timelineState.error} onRetry={timelineState.reload} />;
  }

  const entries = timelineState.data ?? [];

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Timeline</h1>
        <p className="text-sm text-slate-600">
          Chronological view of memories and lifecycle transitions. Event occurrence time (
          <code className="text-xs">valid_from</code>) is shown separately from database record
          creation time (<code className="text-xs">created_at</code>).
        </p>
      </div>

      <UntrustedNotice />

      {entries.length === 0 ? (
        <EmptyState
          title="Timeline is empty"
          description="Memories and lifecycle events will appear chronologically as your agents store and update data."
        />
      ) : (
        <ol className="relative space-y-4 border-l border-slate-200 pl-6">
          {entries.map((entry) => (
            <li
              key={entry.id}
              className="relative rounded-xl border border-slate-200 bg-white p-4"
            >
              <span
                aria-hidden="true"
                className={`absolute -left-[29px] top-5 h-3 w-3 rounded-full ring-4 ring-slate-50 ${
                  entry.kind === "memory" ? "bg-blue-600" : "bg-amber-500"
                }`}
              />
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={entry.kind === "memory" ? "blue" : "amber"}>
                  {entry.kind === "memory" ? "Memory" : "Lifecycle Event"}
                </Badge>
                {entry.scope && (
                  <Badge variant={scopeBadgeVariant(entry.scope.split(":")[0])}>
                    {entry.scope}
                  </Badge>
                )}
                {entry.status && (
                  <Badge variant={statusBadgeVariant(entry.status)}>{entry.status}</Badge>
                )}
              </div>
              <p className="mt-2 whitespace-pre-wrap break-words text-sm font-medium text-slate-900">
                {entry.title}
              </p>
              <p className="mt-1 text-xs text-slate-500">{entry.subtitle}</p>
              <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-[11px] text-slate-600">
                <div>
                  <dt className="inline font-semibold">Event time: </dt>
                  <dd className="inline">{new Date(entry.eventTime).toLocaleString()}</dd>
                </div>
                <div>
                  <dt className="inline font-semibold">Recorded (created_at): </dt>
                  <dd className="inline">{new Date(entry.recordedTime).toLocaleString()}</dd>
                </div>
              </dl>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
