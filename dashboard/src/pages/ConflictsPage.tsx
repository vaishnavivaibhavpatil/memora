import { useState, type FormEvent } from "react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { statusBadgeVariant } from "../components/badgeVariants";
import { Modal } from "../components/Modal";
import {
  EmptyState,
  ErrorBanner,
  LoadingState,
  SuccessBanner,
} from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type { ConflictCandidate, ConflictStatus, ResolutionAction } from "../types/api";

const RESOLUTION_LABELS: Record<ResolutionAction, string> = {
  keep_both: "Keep both memories",
  keep_a: "Keep Memory A (archive B)",
  keep_b: "Keep Memory B (archive A)",
  supersede_a_with_b: "Supersede A with B",
  supersede_b_with_a: "Supersede B with A",
  archive_a: "Archive Memory A",
  archive_b: "Archive Memory B",
  dismiss: "Dismiss candidate",
};

export function ConflictsPage() {
  const { token } = useAuth();
  const [statusFilter, setStatusFilter] = useState<ConflictStatus | "">("open");
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [selected, setSelected] = useState<ConflictCandidate | null>(null);
  const [action, setAction] = useState<ResolutionAction>("keep_both");
  const [resolutionText, setResolutionText] = useState("");
  const [resolving, setResolving] = useState(false);

  const conflictsState = useAsyncData(
    () => memoraApi.listConflicts(token!, { status: statusFilter }),
    [token, statusFilter],
  );

  const handleResolveSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!selected) return;
    setResolving(true);
    setError(null);
    setBanner(null);
    try {
      await memoraApi.resolveConflict(token!, selected.id, {
        action,
        resolution: resolutionText.trim(),
      });
      setBanner(`Conflict candidate resolved with action '${action}'. Prior history was preserved.`);
      setSelected(null);
      setResolutionText("");
      conflictsState.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to resolve conflict candidate.");
    } finally {
      setResolving(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Conflicts</h1>
          <p className="text-sm text-slate-600">
            Heuristic duplicate and conflict candidates. Memora never silently merges or discards
            memories—review and resolve explicitly.
          </p>
        </div>
        <select
          aria-label="Filter conflicts by status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value as ConflictStatus | "")}
          className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
        >
          <option value="open">Open</option>
          <option value="resolved">Resolved</option>
          <option value="dismissed">Dismissed</option>
          <option value="">All statuses</option>
        </select>
      </div>

      {banner && <SuccessBanner message={banner} onDismiss={() => setBanner(null)} />}
      {error && <ErrorBanner message={error} />}

      {conflictsState.loading ? (
        <LoadingState label="Loading conflict candidates..." />
      ) : conflictsState.error ? (
        <ErrorBanner message={conflictsState.error} onRetry={conflictsState.reload} />
      ) : !conflictsState.data || conflictsState.data.items.length === 0 ? (
        <EmptyState
          title="No conflict candidates found"
          description="No duplicate or conflicting memory pairs match the selected status filter."
        />
      ) : (
        <div className="space-y-3">
          {conflictsState.data.items.map((cand) => (
            <article
              key={cand.id}
              className="rounded-xl border border-slate-200 bg-white p-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant={statusBadgeVariant(cand.status)}>{cand.status}</Badge>
                  <Badge variant={cand.candidate_type === "conflict" ? "amber" : "blue"}>
                    {cand.candidate_type}
                  </Badge>
                  <Badge>{cand.match_kind}</Badge>
                  <span className="text-xs text-slate-500">
                    similarity {Math.round(cand.similarity * 100)}% · heuristic candidate
                  </span>
                </div>
                {cand.status === "open" && (
                  <button
                    type="button"
                    onClick={() => {
                      setSelected(cand);
                      setAction("keep_both");
                      setResolutionText("");
                    }}
                    className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
                  >
                    Review &amp; Resolve
                  </button>
                )}
              </div>

              <p className="mt-2 text-sm text-slate-800">{cand.reason}</p>
              <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 font-mono text-[11px] text-slate-500">
                <div>Memory A: {cand.memory_a_id}</div>
                <div>Memory B: {cand.memory_b_id}</div>
              </dl>
              {cand.resolution && (
                <div className="mt-2 rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700">
                  <strong>Resolution ({cand.resolution_action}):</strong> {cand.resolution}
                </div>
              )}
            </article>
          ))}
        </div>
      )}

      <Modal
        open={Boolean(selected)}
        title="Resolve Conflict Candidate"
        onClose={() => setSelected(null)}
      >
        {selected && (
          <form onSubmit={handleResolveSubmit} className="space-y-4">
            <p className="text-xs text-slate-600">{selected.reason}</p>
            <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] text-slate-700">
              <div>Memory A: {selected.memory_a_id}</div>
              <div>Memory B: {selected.memory_b_id}</div>
            </div>
            <div>
              <label htmlFor="resolve-action" className="block text-sm font-medium text-slate-700">
                Resolution Action
              </label>
              <select
                id="resolve-action"
                value={action}
                onChange={(e) => setAction(e.target.value as ResolutionAction)}
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                {(Object.keys(RESOLUTION_LABELS) as ResolutionAction[]).map((key) => (
                  <option key={key} value={key}>
                    {RESOLUTION_LABELS[key]}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="resolve-reason" className="block text-sm font-medium text-slate-700">
                Resolution Explanation
              </label>
              <textarea
                id="resolve-reason"
                required
                rows={3}
                value={resolutionText}
                onChange={(e) => setResolutionText(e.target.value)}
                placeholder="Explain why this resolution was chosen..."
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={resolving || !resolutionText.trim()}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {resolving ? "Resolving..." : "Confirm Resolution"}
              </button>
            </div>
          </form>
        )}
      </Modal>
    </div>
  );
}
