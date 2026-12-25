import { useState } from "react";
import { memoraApi } from "../api/client";
import { EmptyState, ErrorBanner, LoadingState } from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";

const PAGE_SIZE = 25;

export function ActivityPage() {
  const { token } = useAuth();
  const [eventType, setEventType] = useState("");
  const [offset, setOffset] = useState(0);

  const activityState = useAsyncData(
    () =>
      memoraApi.listActivity(token!, {
        event_type: eventType.trim() || undefined,
        offset,
        limit: PAGE_SIZE,
      }),
    [token, eventType, offset],
  );

  const total = activityState.data?.total ?? 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Activity</h1>
          <p className="text-sm text-slate-600">
            Append-only audit events. Secret tokens and raw sensitive memory content are omitted.
          </p>
        </div>
        <input
          type="text"
          aria-label="Filter by event type"
          value={eventType}
          onChange={(e) => {
            setEventType(e.target.value);
            setOffset(0);
          }}
          placeholder="Filter event_type (e.g. memory.created)"
          className="w-72 max-w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        />
      </div>

      {activityState.loading ? (
        <LoadingState label="Loading audit events..." />
      ) : activityState.error ? (
        <ErrorBanner message={activityState.error} onRetry={activityState.reload} />
      ) : !activityState.data || activityState.data.items.length === 0 ? (
        <EmptyState
          title="No audit events match"
          description="Operations such as creating memories, resolving conflicts, and importing/exporting data will be logged here."
        />
      ) : (
        <div className="space-y-3">
          <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 bg-slate-50 uppercase text-slate-600">
                <tr>
                  <th className="px-4 py-2.5">Time</th>
                  <th className="px-4 py-2.5">Event</th>
                  <th className="px-4 py-2.5">Actor</th>
                  <th className="px-4 py-2.5">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {activityState.data.items.map((ev) => (
                  <tr key={ev.id}>
                    <td className="whitespace-nowrap px-4 py-2.5 text-slate-600">
                      {new Date(ev.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-2.5 font-mono font-medium text-slate-900">
                      {ev.event_type}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-slate-500">
                      {ev.actor_agent_id ? ev.actor_agent_id.slice(0, 8) : "system"}
                    </td>
                    <td className="max-w-md truncate px-4 py-2.5 font-mono text-slate-600">
                      {JSON.stringify(ev.details)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {total > PAGE_SIZE && (
            <div className="flex items-center justify-between text-xs text-slate-600">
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
    </div>
  );
}
