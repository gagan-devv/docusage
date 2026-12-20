import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import ContractReviewPage from "@/app/contracts/[id]/page";
import { PolicyInspector } from "@/components/reviewer/PolicyInspector";
import { DecisionDock } from "@/components/reviewer/DecisionDock";
import { GraphState } from "@/types";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-e2e-fail-1" }),
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/contracts/c-e2e-fail-1",
}));

describe("E2E Guarantees — Failed Audit Fail-Closed UI", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    router = installFakeFetch();
    router.get("/health", { status: 200, json: { status: "healthy", service: "docusage" } });
    router.get("/auth/me", {
      status: 200,
      json: {
        user: {
          id: "u-1",
          email: "counsel@docusage.ai",
          name: "Jane Counsel",
          org_id: "org-1",
          role: "Counsel",
          priority: 50,
          is_admin: false,
        },
      },
    });
  });

  afterEach(() => {
    router.restore();
  });

  it("PolicyInspector shows N/A (never 100%), surfaces failure_reason, and DecisionDock disables all actions on FAILED state with 0 findings", () => {
    const failedState: GraphState = {
      contract_id: "c-e2e-fail-1",
      policy_id: 1,
      thread_id: "thread-fail-1",
      rules: [{ name: "Liability Cap", query: "liability" }],
      retrieved_clauses: {},
      crag_findings: [],
      deviations: [],
      risk_score: null,
      compliance_score: null,
      status: "FAILED",
      failure_reason: "Missing LLM provider API key for workspace",
      error_code: "AUDIT_ERROR",
      awaiting_human_decision: false,
      iteration_count: 0,
      max_iterations: 3,
    };

    render(
      <>
        <PolicyInspector
          graphState={failedState}
          policy={{ id: 1, name: "Standard Policy", rules: [{ name: "Liability Cap", query: "liability" }] }}
        />
        <DecisionDock
          onDecision={vi.fn()}
          currentStatus={failedState.status}
          awaitingHumanDecision={failedState.awaiting_human_decision}
        />
      </>
    );

    expect(screen.queryByText("100%")).not.toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/Missing LLM provider API key for workspace/i)).toBeInTheDocument();
    expect(screen.getByText("FAILED")).toBeInTheDocument();

    expect(screen.getByRole("button", { name: /Approve Contract/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Request Revision/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject/i })).toBeDisabled();
  });

  it("ContractReviewPage renders N/A, failure_reason, and disabled DecisionDock when start_review returns FAILED with 0 findings", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-e2e-fail-1", {
      status: 200,
      json: {
        id: "c-e2e-fail-1",
        name: "Failed_E2E_MSA.pdf",
        file_path: "data/contracts/failed.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-20T00:00:00Z",
      },
    });
    router.get("/contracts/c-e2e-fail-1/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-e2e-fail-1\/graph\/start\/1/, {
      status: 200,
      json: {
        thread_id: "thread-e2e-fail-1",
        status: "FAILED",
        is_interrupted: false,
        awaiting_human_decision: false,
        failure_reason: "Retrieval failed: pgvector connection refused",
        error_code: "RETRIEVAL_ERROR",
        next_step: [],
        state: {
          contract_id: "c-e2e-fail-1",
          policy_id: 1,
          thread_id: "thread-e2e-fail-1",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: null,
          compliance_score: null,
          status: "FAILED",
          failure_reason: "Retrieval failed: pgvector connection refused",
          error_code: "RETRIEVAL_ERROR",
          awaiting_human_decision: false,
          iteration_count: 0,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      expect(screen.getByText(/Retrieval failed: pgvector connection refused/i)).toBeInTheDocument();
    });

    expect(screen.queryByText("100%")).not.toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("FAILED")).toBeInTheDocument();

    expect(screen.getByRole("button", { name: /Approve Contract/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Request Revision/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject/i })).toBeDisabled();
  });
});
