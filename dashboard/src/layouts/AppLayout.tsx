import { useState, type ReactNode } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  Clock,
  Database,
  LayoutDashboard,
  LogOut,
  Menu,
  Network,
  ScrollText,
  Settings,
  X,
} from "lucide-react";
import { useAuth } from "../hooks/useAuth";

export type PageId =
  | "overview"
  | "memories"
  | "graph"
  | "timeline"
  | "agents"
  | "conflicts"
  | "activity"
  | "settings";

const NAV_ITEMS: Array<{ id: PageId; label: string; icon: typeof LayoutDashboard }> = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "memories", label: "Memories", icon: ScrollText },
  { id: "graph", label: "Knowledge Graph", icon: Network },
  { id: "timeline", label: "Timeline", icon: Clock },
  { id: "agents", label: "Agents", icon: Bot },
  { id: "conflicts", label: "Conflicts", icon: AlertTriangle },
  { id: "activity", label: "Activity", icon: Activity },
  { id: "settings", label: "Settings", icon: Settings },
];

export function AppLayout({
  activePage,
  onSelectPage,
  children,
}: {
  activePage: PageId;
  onSelectPage: (page: PageId) => void;
  children: ReactNode;
}) {
  const { disconnect } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);

  const handleNav = (page: PageId) => {
    onSelectPage(page);
    setMobileOpen(false);
  };

  return (
    <div className="flex min-h-screen bg-slate-50">
      {/* Mobile overlay */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-slate-900/30 lg:hidden"
          onClick={() => setMobileOpen(false)}
          aria-hidden="true"
        />
      )}

      {/* Sidebar */}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-60 flex-col border-r border-slate-200 bg-white transition-transform lg:static lg:translate-x-0 ${
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        }`}
        aria-label="Primary navigation"
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-white">
              <Database className="h-4 w-4" aria-hidden="true" />
            </div>
            <div>
              <div className="text-sm font-semibold text-slate-900">Memora</div>
              <div className="text-[11px] text-slate-500">Local Memory Server</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setMobileOpen(false)}
            aria-label="Close navigation menu"
            className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 lg:hidden"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {NAV_ITEMS.map(({ id, label, icon: Icon }) => {
            const active = activePage === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => handleNav(id)}
                aria-current={active ? "page" : undefined}
                className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm font-medium transition-colors ${
                  active
                    ? "bg-blue-50 text-blue-700"
                    : "text-slate-700 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>{label}</span>
              </button>
            );
          })}
        </nav>

        <div className="border-t border-slate-200 p-3">
          <button
            type="button"
            onClick={disconnect}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900"
          >
            <LogOut className="h-4 w-4" aria-hidden="true" />
            <span>Disconnect</span>
          </button>
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-slate-200 bg-white/95 px-4 py-3 backdrop-blur lg:hidden">
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation menu"
            className="rounded-lg border border-slate-200 p-1.5 text-slate-700 hover:bg-slate-50"
          >
            <Menu className="h-4 w-4" aria-hidden="true" />
          </button>
          <span className="text-sm font-semibold text-slate-900">
            {NAV_ITEMS.find((i) => i.id === activePage)?.label ?? "Memora"}
          </span>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}
