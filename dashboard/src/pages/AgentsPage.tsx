import { useState, type FormEvent } from "react";
import { ShieldCheck } from "lucide-react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { scopeBadgeVariant } from "../components/badgeVariants";
import { ConfirmDialog } from "../components/ConfirmDialog";
import {
  EmptyState,
  ErrorBanner,
  LoadingState,
  SuccessBanner,
} from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type { AgentSummary, PermissionOperation, Scope } from "../types/api";

interface PendingChange {
  agentId: string;
  agentName: string;
  scope: Scope;
  scopeId: string | null;
  operation: PermissionOperation;
  granted: boolean;
}

export function AgentsPage() {
  const { token } = useAuth();
  const agentsState = useAsyncData(() => memoraApi.listAgents(token!), [token]);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingChange | null>(null);
  const [applying, setApplying] = useState(false);

  const [targetAgentId, setTargetAgentId] = useState("");
  const [scope, setScope] = useState<Scope>("project");
  const [scopeId, setScopeId] = useState("");
  const [operation, setOperation] = useState<PermissionOperation>("read");
  const [granted, setGranted] = useState(true);

  const requestChange = (e: FormEvent, items: AgentSummary[]) => {
    e.preventDefault();
    const chosenId = targetAgentId || items[0]?.agent.id;
    const found = items.find((i) => i.agent.id === chosenId);
    if (!found) return;
    setPending({
      agentId: found.agent.id,
      agentName: found.agent.name,
      scope,
      scopeId: scopeId.trim() || null,
      operation,
      granted,
    });
  };

  const confirmChange = async () => {
    if (!pending) return;
    setApplying(true);
    setError(null);
    setBanner(null);
    try {
      await memoraApi.updatePermission(token!, pending.agentId, {
        scope: pending.scope,
        scope_id: pending.scopeId,
        operation: pending.operation,
        granted: pending.granted,
      });
      setBanner(
        `Permission ${pending.granted ? "granted" : "revoked"} for ${pending.agentName} (${pending.scope}:${pending.scopeId ?? "*"} ${pending.operation}).`,
      );
      setPending(null);
      agentsState.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update agent permission.");
      setPending(null);
    } finally {
      setApplying(false);
    }
  };

  if (agentsState.loading) return <LoadingState label="Loading registered agents..." />;
  if (agentsState.error || !agentsState.data) {
    return (
      <ErrorBanner
        message={agentsState.error ?? "Unable to load registered agents."}
        onRetry={agentsState.reload}
      />
    );
  }

  const items = agentsState.data.items;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Agents</h1>
        <p className="text-sm text-slate-600">
          Registered agent identities and explicit scope permissions. Credentials and secret hashes
          are never exposed.
        </p>
      </div>

      {banner && <SuccessBanner message={banner} onDismiss={() => setBanner(null)} />}
      {error && <ErrorBanner message={error} />}

      {items.length === 0 ? (
        <EmptyState
          title="No agents visible"
          description="Registered agents and their granted scopes will appear here."
        />
      ) : (
        <>
          <div className="space-y-4">
            {items.map(({ agent, permissions }) => (
              <section
                key={agent.id}
                className="rounded-xl border border-slate-200 bg-white p-5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="text-base font-semibold text-slate-900">{agent.name}</h2>
                      <Badge variant={agent.is_active ? "emerald" : "rose"}>
                        {agent.is_active ? "Active" : "Inactive"}
                      </Badge>
                    </div>
                    {agent.description && (
                      <p className="mt-0.5 text-xs text-slate-600">{agent.description}</p>
                    )}
                    <p className="mt-1 font-mono text-[11px] text-slate-500">id: {agent.id}</p>
                  </div>
                  <span className="text-xs text-slate-500">{agent.identity_type}</span>
                </div>

                <div className="mt-4">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Permissions ({permissions.length})
                  </h3>
                  {permissions.length === 0 ? (
                    <p className="mt-1 text-xs text-slate-500">
                      No explicit grants (least-privilege deny-by-default).
                    </p>
                  ) : (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {permissions.map((perm) => (
                        <Badge
                          key={perm.id}
                          variant={perm.granted ? scopeBadgeVariant(perm.scope) : "rose"}
                        >
                          {perm.granted ? "ALLOW" : "DENY"} {perm.scope}:
                          {perm.scope_id ?? "*"} · {perm.operation}
                        </Badge>
                      ))}
                    </div>
                  )}
                </div>
              </section>
            ))}
          </div>

          <section className="rounded-xl border border-slate-200 bg-white p-5">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-blue-600" aria-hidden="true" />
              <h2 className="text-sm font-semibold text-slate-900">
                Update Agent Permission (Admin Only)
              </h2>
            </div>
            <p className="mt-1 text-xs text-slate-600">
              All permission changes are explicit, confirmed, and recorded in the append-only audit
              log.
            </p>
            <form
              onSubmit={(e) => requestChange(e, items)}
              className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5"
            >
              <select
                aria-label="Select agent"
                value={targetAgentId || items[0]?.agent.id || ""}
                onChange={(e) => setTargetAgentId(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                {items.map(({ agent }) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name}
                  </option>
                ))}
              </select>
              <select
                aria-label="Permission scope"
                value={scope}
                onChange={(e) => setScope(e.target.value as Scope)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                <option value="personal">personal</option>
                <option value="project">project</option>
                <option value="session">session</option>
              </select>
              <input
                type="text"
                aria-label="Permission scope ID (blank for all)"
                value={scopeId}
                onChange={(e) => setScopeId(e.target.value)}
                placeholder="Scope ID (blank = all)"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
              <select
                aria-label="Permission operation"
                value={operation}
                onChange={(e) => setOperation(e.target.value as PermissionOperation)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                <option value="read">read</option>
                <option value="write">write</option>
                <option value="update">update</option>
                <option value="delete">delete</option>
                <option value="export">export</option>
              </select>
              <div className="flex items-center gap-2">
                <select
                  aria-label="Grant or deny"
                  value={granted ? "grant" : "deny"}
                  onChange={(e) => setGranted(e.target.value === "grant")}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm"
                >
                  <option value="grant">Grant</option>
                  <option value="deny">Deny</option>
                </select>
                <button
                  type="submit"
                  className="flex-1 rounded-lg bg-slate-900 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800"
                >
                  Apply
                </button>
              </div>
            </form>
          </section>
        </>
      )}

      <ConfirmDialog
        open={Boolean(pending)}
        title="Confirm permission change"
        message={
          pending
            ? `${pending.granted ? "Grant" : "Explicitly deny"} '${pending.operation}' on ${pending.scope}:${pending.scopeId ?? "*"} for agent '${pending.agentName}'? This change will be recorded in the audit log.`
            : ""
        }
        confirmLabel={pending?.granted ? "Grant Permission" : "Deny Permission"}
        destructive={pending ? !pending.granted : false}
        busy={applying}
        onCancel={() => setPending(null)}
        onConfirm={confirmChange}
      />
    </div>
  );
}
