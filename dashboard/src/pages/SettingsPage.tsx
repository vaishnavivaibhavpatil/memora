import { useState, type ChangeEvent } from "react";
import { Download, RefreshCw, Upload } from "lucide-react";
import { memoraApi } from "../api/client";
import { Badge } from "../components/Badge";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorBanner, LoadingState, SuccessBanner } from "../components/StateViews";
import { useAsyncData } from "../hooks/useAsyncData";
import { useAuth } from "../hooks/useAuth";
import type { ImportReport } from "../types/api";

export function SettingsPage() {
  const { token } = useAuth();
  const settingsState = useAsyncData(() => memoraApi.getSettings(token!), [token]);

  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [includeHistory, setIncludeHistory] = useState(true);
  const [exporting, setExporting] = useState(false);

  const [pendingBundle, setPendingBundle] = useState<Record<string, unknown> | null>(null);
  const [collisionStrategy, setCollisionStrategy] = useState<"skip" | "fail">("skip");
  const [previewReport, setPreviewReport] = useState<ImportReport | null>(null);
  const [importConfirmOpen, setImportConfirmOpen] = useState(false);
  const [importing, setImporting] = useState(false);

  const [reindexConfirmOpen, setReindexConfirmOpen] = useState(false);
  const [reindexing, setReindexing] = useState(false);

  const handleExport = async () => {
    setExporting(true);
    setError(null);
    setBanner(null);
    try {
      const bundle = await memoraApi.exportBundle(token!, {
        include_archived: true,
        include_superseded: true,
        include_history: includeHistory,
        include_entities: true,
        include_relationships: true,
      });
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `memora-export-${new Date().toISOString().slice(0, 10)}.json`;
      link.click();
      URL.revokeObjectURL(url);
      setBanner("Versioned JSON export downloaded.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Export failed.");
    } finally {
      setExporting(false);
    }
  };

  const handleFileSelected = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    setPreviewReport(null);
    setPendingBundle(null);
    setError(null);
    if (!file) return;
    try {
      const text = await file.text();
      const parsed: unknown = JSON.parse(text);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Import file must contain a JSON object.");
      }
      const bundle = parsed as Record<string, unknown>;
      const preview = await memoraApi.importBundle(token!, {
        bundle,
        dry_run: true,
        collision_strategy: collisionStrategy,
      });
      setPendingBundle(bundle);
      setPreviewReport(preview);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to validate import file.");
    }
  };

  const handleCommitImport = async () => {
    if (!pendingBundle) return;
    setImporting(true);
    setError(null);
    setBanner(null);
    try {
      const result = await memoraApi.importBundle(token!, {
        bundle: pendingBundle,
        dry_run: false,
        collision_strategy: collisionStrategy,
      });
      setBanner(
        `Imported ${result.memories_created} memories, ${result.entities_created} entities, and ${result.relationships_created} relationships.`,
      );
      setPendingBundle(null);
      setPreviewReport(null);
      setImportConfirmOpen(false);
      settingsState.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Import failed.");
      setImportConfirmOpen(false);
    } finally {
      setImporting(false);
    }
  };

  const handleReindex = async () => {
    setReindexing(true);
    setError(null);
    setBanner(null);
    try {
      const result = await memoraApi.reindexFts(token!);
      setBanner(`Rebuilt FTS5 search index across ${result.reindexed_count} active memories.`);
      setReindexConfirmOpen(false);
      settingsState.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reindex failed.");
      setReindexConfirmOpen(false);
    } finally {
      setReindexing(false);
    }
  };

  if (settingsState.loading) return <LoadingState label="Loading safe configuration..." />;
  if (settingsState.error || !settingsState.data) {
    return (
      <ErrorBanner
        message={settingsState.error ?? "Unable to load runtime settings."}
        onRetry={settingsState.reload}
      />
    );
  }

  const cfg = settingsState.data;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Settings</h1>
        <p className="text-sm text-slate-600">
          Safe runtime configuration, search capabilities, portable import/export, and maintenance
          actions. Secrets and tokens are never shown.
        </p>
      </div>

      {banner && <SuccessBanner message={banner} onDismiss={() => setBanner(null)} />}
      {error && <ErrorBanner message={error} />}

      {/* Safe configuration summary */}
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <h2 className="text-sm font-semibold text-slate-900">Runtime Configuration</h2>
        <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-xs text-slate-500">Database Path</dt>
            <dd className="break-all font-mono text-xs text-slate-900">{cfg.database_path}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Schema Version</dt>
            <dd className="text-slate-900">
              v{cfg.schema_version} (latest v{cfg.latest_schema_version})
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Management API Bind</dt>
            <dd className="font-mono text-xs text-slate-900">
              {cfg.http_host}:{cfg.http_port}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">MCP Default Transport</dt>
            <dd className="text-slate-900">{cfg.mcp_transport}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Authentication Status</dt>
            <dd className="flex flex-wrap gap-1.5">
              <Badge variant={cfg.http_auth_configured ? "emerald" : "slate"}>
                HTTP token {cfg.http_auth_configured ? "configured" : "not set"}
              </Badge>
              <Badge variant={cfg.agent_token_configured ? "emerald" : "slate"}>
                Agent token {cfg.agent_token_configured ? "configured" : "not set"}
              </Badge>
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Vector Backend</dt>
            <dd className="text-slate-900">
              {cfg.vector_backend} (version {cfg.vector_index_version})
            </dd>
          </div>
        </dl>
      </section>

      {/* Export / Import */}
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold text-slate-900">Export Data (Versioned JSON)</h2>
          <p className="mt-1 text-xs text-slate-600">
            Exports only records for which your identity holds both READ and EXPORT permissions.
          </p>
          <label className="mt-4 flex items-center gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              checked={includeHistory}
              onChange={(e) => setIncludeHistory(e.target.checked)}
            />
            Include provenance sources and version history
          </label>
          <button
            type="button"
            disabled={exporting}
            onClick={handleExport}
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            <Download className="h-4 w-4" aria-hidden="true" />
            {exporting ? "Exporting..." : "Download JSON Export"}
          </button>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold text-slate-900">Import Data (Dry-Run Preview)</h2>
          <p className="mt-1 text-xs text-slate-600">
            Files are strictly validated and previewed before anything is written to SQLite.
          </p>
          <div className="mt-3 space-y-3">
            <select
              aria-label="Collision strategy"
              value={collisionStrategy}
              onChange={(e) => setCollisionStrategy(e.target.value as "skip" | "fail")}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
            >
              <option value="skip">Skip colliding IDs</option>
              <option value="fail">Abort on any collision</option>
            </select>
            <div>
              <input
                type="file"
                accept=".json,application/json"
                aria-label="Select Memora JSON export file"
                onChange={handleFileSelected}
                className="block w-full text-xs text-slate-600 file:mr-3 file:rounded-lg file:border file:border-slate-300 file:bg-white file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-slate-700"
              />
            </div>
            {previewReport && (
              <div className="space-y-2 rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-900">
                <div className="font-semibold">
                  Dry-run preview (schema {previewReport.schema_version})
                </div>
                <div>
                  Memories: {previewReport.memories_created} create /{" "}
                  {previewReport.memories_skipped} skip · Entities: {previewReport.entities_created}{" "}
                  create · Relationships: {previewReport.relationships_created} create · Collisions:{" "}
                  {previewReport.collisions.length}
                </div>
                <button
                  type="button"
                  onClick={() => setImportConfirmOpen(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
                >
                  <Upload className="h-3.5 w-3.5" aria-hidden="true" />
                  Commit Import
                </button>
              </div>
            )}
          </div>
        </section>
      </div>

      {/* Maintenance */}
      <section className="rounded-xl border border-amber-200 bg-amber-50/60 p-5">
        <h2 className="text-sm font-semibold text-amber-950">Maintenance Actions</h2>
        <p className="mt-1 text-xs text-amber-900">
          Rebuilding the FTS5 index clears derived search rows and repopulates them from active
          SQLite memories. Requires unrestricted admin permissions.
        </p>
        <button
          type="button"
          onClick={() => setReindexConfirmOpen(true)}
          className="mt-4 inline-flex items-center gap-1.5 rounded-lg border border-amber-400 bg-white px-4 py-2 text-sm font-medium text-amber-900 hover:bg-amber-100"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Rebuild FTS5 Search Index
        </button>
      </section>

      <ConfirmDialog
        open={importConfirmOpen}
        title="Commit JSON import?"
        message="This atomically inserts the previewed memories, entities, and relationships into SQLite without overwriting existing colliding records."
        confirmLabel="Commit Import"
        busy={importing}
        onCancel={() => setImportConfirmOpen(false)}
        onConfirm={handleCommitImport}
      />

      <ConfirmDialog
        open={reindexConfirmOpen}
        title="Rebuild FTS5 search index?"
        message="This replaces all derived rows in memory_fts with active memories from SQLite. Source memory rows are never deleted."
        confirmLabel="Rebuild Index"
        destructive
        busy={reindexing}
        onCancel={() => setReindexConfirmOpen(false)}
        onConfirm={handleReindex}
      />
    </div>
  );
}
