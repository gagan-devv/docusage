import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import ContractReviewPage from "@/app/contracts/[id]/page";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-seeded-001" }),
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/contracts/c-seeded-001",
}));

describe("WP5 — First Audit Policy Selection (no hardcoded id 1)", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    router = installFakeFetch();
    router.get("/auth/me", {
      status: 200,
      json: {
        user: {
          id: "u-1",
          email: "counsel@acme.com",
          name: "Jane Counsel",
          org_id: "org-1",
          role: "Counsel",
          priority: 50,
          is_admin: false,
        },
      },
    });
    router.get("/contracts/c-seeded-001", {
      status: 200,
      json: {
        id: "c-seeded-001",
        name: "Seeded_MSA.pdf",
        file_path: "data/contracts/seeded.pdf",
        metadata: { size: 2048, pages: 3 },
        created_at: "2026-12-20T00:00:00Z",
      },
    });
    router.get("/contracts/c-seeded-001/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
  });

  afterEach(() => {
    router.restore();
  });

  it("defaults to the first policy returned by listPolicies instead of hardcoded id 1", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [
        { id: 42, name: "Seeded Workspace Policy", rules: [{ name: "Cap", query: "cap" }] },
        { id: 99, name: "Secondary Policy", rules: [{ name: "Indemnity", query: "indemnity" }] },
      ],
    });
    router.post(/^\/contracts\/c-seeded-001\/graph\/start\/42/, {
      status: 200,
      json: {
        thread_id: "contract-c-seeded-001-pol42-session",
        is_interrupted: true,
        next_step: ["human_review"],
        state: {
          contract_id: "c-seeded-001",
          policy_id: 42,
          thread_id: "contract-c-seeded-001-pol42-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: 0.25,
          status: "PAUSED_AT_HUMAN_REVIEW",
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    const select = (await screen.findByLabelText("Select compliance policy")) as HTMLSelectElement;
    await waitFor(() => {
      expect(select.value).toBe("42");
    });

    await waitFor(() => {
      const startCalls = router.requests.filter((r) => r.pathname.includes("/graph/start/"));
      expect(startCalls.length).toBe(1);
      expect(startCalls[0].pathname).toBe("/contracts/c-seeded-001/graph/start/42");
    });

    expect(
      router.requests.some((r) => r.pathname.includes("/graph/start/1"))
    ).toBe(false);
    expect(screen.queryByText("Standard Enterprise Policy")).not.toBeInTheDocument();
  });

  it("prompts to create a policy and does not start analysis when no policies exist", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [],
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      expect(
        screen.getByText(/No compliance policies exist in this workspace yet/i)
      ).toBeInTheDocument();
    });

    expect(screen.queryByText("Standard Enterprise Policy")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Select compliance policy")).not.toBeInTheDocument();
    expect(
      router.requests.filter((r) => r.pathname.includes("/graph/start/")).length
    ).toBe(0);
  });
});
