import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../hooks/useAuth";
import { ConflictsPage } from "../pages/ConflictsPage";

describe("ConflictsPage", () => {
  it("lists heuristic conflict candidate and submits explicit resolution", async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem("memora_dashboard_session_token", "tok-test");

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      if (init?.method === "POST") {
        return new Response(
          JSON.stringify({
            candidate: {
              id: "cand-1",
              status: "resolved",
              resolution_action: "keep_both",
              resolution: "Both statements apply to different environments.",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          offset: 0,
          limit: 100,
          count: 1,
          items: [
            {
              id: "cand-1",
              memory_a_id: "mem-a",
              memory_b_id: "mem-b",
              candidate_type: "conflict",
              match_kind: "subject_attribute_conflict",
              reason: "Candidate conflict: matching subject/predicate with different objects.",
              similarity: 0.4,
              details: {},
              status: "open",
              resolution: null,
              resolution_action: null,
              winning_memory_id: null,
              resolved_by_agent_id: null,
              resolved_at: null,
              created_at: "2026-06-01T12:00:00Z",
              updated_at: "2026-06-01T12:00:00Z",
              is_heuristic: true,
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <AuthProvider>
        <ConflictsPage />
      </AuthProvider>,
    );

    expect(
      await screen.findByText(/matching subject\/predicate with different objects/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /review & resolve/i }));
    await user.type(
      screen.getByLabelText("Resolution Explanation"),
      "Both statements apply to different environments.",
    );
    await user.click(screen.getByRole("button", { name: "Confirm Resolution" }));

    expect(await screen.findByText(/resolved with action 'keep_both'/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true);
  });
});
