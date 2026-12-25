import { useState } from "react";
import { AuthGate } from "./components/AuthGate";
import { AuthProvider, useAuth } from "./hooks/useAuth";
import { AppLayout, type PageId } from "./layouts/AppLayout";
import { ActivityPage } from "./pages/ActivityPage";
import { AgentsPage } from "./pages/AgentsPage";
import { ConflictsPage } from "./pages/ConflictsPage";
import { GraphPage } from "./pages/GraphPage";
import { MemoriesPage } from "./pages/MemoriesPage";
import { OverviewPage } from "./pages/OverviewPage";
import { SettingsPage } from "./pages/SettingsPage";
import { TimelinePage } from "./pages/TimelinePage";

function DashboardRouter() {
  const { token } = useAuth();
  const [page, setPage] = useState<PageId>("overview");

  if (!token) {
    return <AuthGate />;
  }

  let view = <OverviewPage onNavigate={setPage} />;
  if (page === "memories") view = <MemoriesPage />;
  else if (page === "graph") view = <GraphPage />;
  else if (page === "timeline") view = <TimelinePage />;
  else if (page === "agents") view = <AgentsPage />;
  else if (page === "conflicts") view = <ConflictsPage />;
  else if (page === "activity") view = <ActivityPage />;
  else if (page === "settings") view = <SettingsPage />;

  return (
    <AppLayout activePage={page} onSelectPage={setPage}>
      {view}
    </AppLayout>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <DashboardRouter />
    </AuthProvider>
  );
}
