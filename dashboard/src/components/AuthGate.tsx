import { useState, type FormEvent } from "react";
import { Database, Lock } from "lucide-react";
import { useAuth } from "../hooks/useAuth";
import { ErrorBanner } from "./StateViews";

export function AuthGate() {
  const { connect } = useAuth();
  const [input, setInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await connect(input);
      setInput("");
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Could not authenticate against the local Memora management API.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-blue-600 text-white">
            <Database className="h-5 w-5" aria-hidden="true" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-slate-900">Memora Dashboard</h1>
            <p className="text-xs text-slate-500">Local-first persistent memory server</p>
          </div>
        </div>

        <p className="mt-5 text-sm text-slate-600">
          Connect to the local Memora management API using your configured HTTP bearer token or a
          registered agent token. Your token is kept only in browser session memory and is never
          displayed in plain text.
        </p>

        {error && (
          <div className="mt-4">
            <ErrorBanner message={error} />
          </div>
        )}

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <div>
            <label htmlFor="memora-token" className="block text-sm font-medium text-slate-700">
              Bearer Token
            </label>
            <div className="relative mt-1">
              <Lock
                className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400"
                aria-hidden="true"
              />
              <input
                id="memora-token"
                type="password"
                autoComplete="off"
                required
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="Paste your local API or agent token"
                className="w-full rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm text-slate-900 focus:border-blue-500"
              />
            </div>
          </div>

          <button
            type="submit"
            disabled={submitting || !input.trim()}
            className="w-full rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
          >
            {submitting ? "Verifying..." : "Connect to Local Memora"}
          </button>
        </form>
      </div>
    </main>
  );
}
