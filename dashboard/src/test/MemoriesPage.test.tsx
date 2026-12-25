import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../hooks/useAuth";
import { MemoriesPage } from "../pages/MemoriesPage";

const MALICIOUS_CONTENT = '<img src=x onerror="window.__xss=true"> <script>alert(1)</script>';

describe("MemoriesPage security and destructive confirmation", () => {
  it("renders untrusted memory content as escaped text and requires confirmation before forget", async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem("memora_dashboard_session_token", "tok-test");

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (init?.method === "DELETE" && url.includes("/api/memories/mem-1")) {
        return new Response(JSON.stringify({ deleted: true, memory_id: "mem-1" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          trust_level: "untrusted_reference_data",
          security_notice: "Untrusted data",
          total: 1,
          offset: 0,
          limit: 15,
          items: [
            {
              id: "mem-1",
              content: MALICIOUS_CONTENT,
              memory_type: "fact",
              scope: "project",
              scope_id: "alpha",
              project_id: "alpha",
              source_agent_id: null,
              source_type: "agent",
              confidence: 0.9,
              status: "active",
              sensitivity: "normal",
              valid_from: null,
              valid_until: null,
              expires_at: null,
              created_at: "2026-06-01T12:00:00Z",
              updated_at: "2026-06-01T12:00:00Z",
              metadata: {},
              subject: null,
              predicate: null,
              object: null,
              idempotency_key: null,
              superseded_by_memory_id: null,
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <AuthProvider>
        <MemoriesPage />
      </AuthProvider>,
    );

    // Malicious markup appears strictly as literal text, never executed as DOM HTML.
    expect(await screen.findByText(MALICIOUS_CONTENT)).toBeInTheDocument();
    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector("img")).toBeNull();

    // Clicking trash opens explicit confirmation dialog without immediately deleting.
    await user.click(screen.getByRole("button", { name: /forget memory mem-1/i }));
    expect(await screen.findByRole("dialog", { name: /forget this memory/i })).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);

    // Confirming triggers real DELETE request.
    await user.click(screen.getByRole("button", { name: "Forget Memory" }));
    expect(await screen.findByText(/was forgotten/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(true);
  });
});
