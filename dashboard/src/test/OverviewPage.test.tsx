import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../hooks/useAuth";
import { OverviewPage } from "../pages/OverviewPage";

describe("OverviewPage", () => {
  it("renders empty state for a fresh database", async () => {
    window.sessionStorage.setItem("memora_dashboard_session_token", "tok-test");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/stats")) {
        return new Response(
          JSON.stringify({
            schema_version: 6,
            memories: { total: 0, by_scope: {}, by_status: {}, by_type: {} },
            entities: { total: 0 },
            relationships: { total: 0 },
            conflicts: { total: 0, open: 0, resolved: 0, dismissed: 0 },
            search: {
              fts5_available: true,
              fts5_indexed_count: 0,
              active_memory_count: 0,
              fts5_in_sync: true,
              fts5_error: null,
              vector_backend: "disabled",
              vector_enabled: false,
              vector_available: false,
              vector_provider: null,
              vector_model: null,
              vector_index_version: "1",
              vector_indexed_count: 0,
              vector_reason: "Vector search is disabled.",
              retrieval_modes: ["keyword", "graph", "hybrid"],
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ total: 0, offset: 0, limit: 8, items: [] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <AuthProvider>
        <OverviewPage onNavigate={() => {}} />
      </AuthProvider>,
    );

    expect(await screen.findByText("No memories stored yet")).toBeInTheDocument();
    expect(screen.getByText("Available")).toBeInTheDocument();
    expect(screen.getByText("Disabled")).toBeInTheDocument();
  });

  it("renders error banner when API request fails", async () => {
    window.sessionStorage.setItem("memora_dashboard_session_token", "tok-test");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ error: { code: "unauthorized", message: "Auth required" } }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(
      <AuthProvider>
        <OverviewPage onNavigate={() => {}} />
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Auth required");
    });
  });
});
