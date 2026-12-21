import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import ContractReviewPage from "@/app/contracts/[id]/page";
import { DecisionDock } from "@/components/reviewer/DecisionDock";
import { PolicyInspector } from "@/components/reviewer/PolicyInspector";
import { GraphState } from "@/types";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-pkgb-001" }),
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/contracts/c-pkgb-001",
}));

describe("Package B — Reviewer Defaults, Notices & Package A State Wiring", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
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
    router.get("/contracts/c-pkgb-001", {
      status: 200,
      json: {
        id: "c-pkgb-001",
        name: "Vendor_MSA_2026.pdf",
        file_path: "data/contracts/vendor.pdf",
        metadata: { size: 4096, pages: 4 },
        created_at: "2026-12-20T00:00:00Z",
        ingestion_status: "completed",
      },
    });
    router.get("/contracts/c-pkgb-001/clauses", { status: 200, json: [] });
  });

  afterEach(() => {
    localStorage.clear();
    router.restore();
  });

  it("prunes stale localStorage thread keys for non-workspace policies and ignores mismatched saved thread ids", async () => {
    // Stale key for policy 1 (does not exist in workspace) and mismatched thread id for policy 77
    localStorage.setItem("docusage_thread_c-pkgb-001_pol1", "contract-c-pkgb-001-pol1-session");
    localStorage.setItem("docusage_thread_c-pkgb-001_pol77", "contract-c-pkgb-001-pol999-session");

    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [
        { id: 77, name: "Workspace Policy 77", rules: [{ name: "Cap", query: "cap" }] },
        { id: 88, name: "Workspace Policy 88", rules: [{ name: "Term", query: "term" }] },
      ],
    });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-pkgb-001\/graph\/start\/77/, {
      status: 200,
      json: {
        thread_id: "contract-c-pkgb-001-pol77-session",
        status: "AWAITING_HUMAN_DECISION",
        is_interrupted: true,
        awaiting_human_decision: true,
        failure_reason: null,
        error_code: null,
        next_step: ["human_review"],
        state: {
          contract_id: "c-pkgb-001",
          policy_id: 77,
          thread_id: "contract-c-pkgb-001-pol77-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [
            {
              rule_name: "Cap",
              status: "DEVIATION",
              confidence_score: 0.85,
              retrieval_grade: "CORRECT",
              citations: [],
              rationale: "Liability uncapped.",
            },
          ],
          deviations: [],
          risk_score: 0.4,
          compliance_score: 0.6,
          status: "PAUSED_AT_HUMAN_REVIEW",
          awaiting_human_decision: true,
          failure_reason: null,
          error_code: null,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    const select = (await screen.findByLabelText("Select compliance policy")) as HTMLSelectElement;
    await waitFor(() => {
      expect(select.value).toBe("77");
    });

    await waitFor(() => {
      const startCalls = router.requests.filter((r) => r.pathname.includes("/graph/start/"));
      expect(startCalls.length).toBe(1);
      expect(startCalls[0].pathname).toBe("/contracts/c-pkgb-001/graph/start/77");
      expect(startCalls[0].url).toContain("thread_id=contract-c-pkgb-001-pol77-session");
    });

    expect(localStorage.getItem("docusage_thread_c-pkgb-001_pol1")).toBeNull();
    expect(localStorage.getItem("docusage_thread_c-pkgb-001_pol77")).toBe(
      "contract-c-pkgb-001-pol77-session"
    );
  });

  it("clears stale error notice banner when switching policy and loading/starting analysis succeeds", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [
        { id: 10, name: "Broken Policy", rules: [{ name: "Cap", query: "cap" }] },
        { id: 20, name: "Working Policy", rules: [{ name: "Term", query: "term" }] },
      ],
    });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-pkgb-001\/graph\/start\/10/, {
      status: 404,
      json: { detail: "Policy 10 not found" },
    });
    router.post(/^\/contracts\/c-pkgb-001\/graph\/start\/20/, {
      status: 200,
      json: {
        thread_id: "contract-c-pkgb-001-pol20-session",
        status: "AWAITING_HUMAN_DECISION",
        is_interrupted: true,
        awaiting_human_decision: true,
        failure_reason: null,
        error_code: null,
        next_step: ["human_review"],
        state: {
          contract_id: "c-pkgb-001",
          policy_id: 20,
          thread_id: "contract-c-pkgb-001-pol20-session",
          rules: [{ name: "Term", query: "term" }],
          retrieved_clauses: {},
          crag_findings: [
            {
              rule_name: "Term",
              status: "SATISFIED",
              confidence_score: 0.95,
              retrieval_grade: "CORRECT",
              citations: [],
              rationale: "Term is 12 months.",
            },
          ],
          deviations: [],
          risk_score: 0.1,
          compliance_score: 0.9,
          status: "PAUSED_AT_HUMAN_REVIEW",
          awaiting_human_decision: true,
          failure_reason: null,
          error_code: null,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    // First policy fails with 404 and displays error notice
    await waitFor(() => {
      expect(screen.getByText(/Policy 10 not found/i)).toBeInTheDocument();
    });

    // Switch to policy 20 which succeeds
    const select = await screen.findByLabelText("Select compliance policy");
    fireEvent.change(select, { target: { value: "20" } });

    await waitFor(() => {
      expect(screen.getByText("90%")).toBeInTheDocument();
    });

    // Stale error notice must be cleared
    expect(screen.queryByText(/Policy 10 not found/i)).not.toBeInTheDocument();
  });

  it("clears earlier export error notice when subsequent getAnalysisState succeeds on policy switch", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [
        { id: 10, name: "Policy A", rules: [{ name: "Cap", query: "cap" }] },
        { id: 20, name: "Policy B", rules: [{ name: "Term", query: "term" }] },
      ],
    });
    router.get("/contracts/graph/contract-c-pkgb-001-pol10-session", {
      status: 200,
      json: {
        thread_id: "contract-c-pkgb-001-pol10-session",
        status: "AWAITING_HUMAN_DECISION",
        is_interrupted: true,
        awaiting_human_decision: true,
        next_step: ["human_review"],
        state: {
          contract_id: "c-pkgb-001",
          policy_id: 10,
          thread_id: "contract-c-pkgb-001-pol10-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: 0.2,
          compliance_score: 0.8,
          status: "PAUSED_AT_HUMAN_REVIEW",
          awaiting_human_decision: true,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });
    router.get("/contracts/c-pkgb-001/export?policy_id=10&format=json", {
      status: 404,
      json: { detail: "Export payload missing" },
    });
    router.get("/contracts/graph/contract-c-pkgb-001-pol20-session", {
      status: 200,
      json: {
        thread_id: "contract-c-pkgb-001-pol20-session",
        status: "AUTO_COMPLETED",
        is_interrupted: false,
        awaiting_human_decision: false,
        next_step: [],
        state: {
          contract_id: "c-pkgb-001",
          policy_id: 20,
          thread_id: "contract-c-pkgb-001-pol20-session",
          rules: [{ name: "Term", query: "term" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: 0.0,
          compliance_score: 1.0,
          status: "AUTO_COMPLETED",
          awaiting_human_decision: false,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    const jsonBtn = await screen.findByTitle("Download JSON Audit Findings");
    fireEvent.click(jsonBtn);

    await waitFor(() => {
      expect(screen.getByText(/Export payload missing/i)).toBeInTheDocument();
    });

    const select = await screen.findByLabelText("Select compliance policy");
    fireEvent.change(select, { target: { value: "20" } });

    await waitFor(() => {
      expect(screen.getByText("AUTO_COMPLETED")).toBeInTheDocument();
    });
    expect(screen.queryByText(/Export payload missing/i)).not.toBeInTheDocument();
  });

  it("keeps DecisionDock disabled for failed and non-waiting states, and enabled only when awaiting_human_decision is true", () => {
    const onDecision = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <DecisionDock
        onDecision={onDecision}
        currentStatus="AUTO_COMPLETED"
        awaitingHumanDecision={false}
        failureReason={null}
      />
    );

    expect(screen.getByRole("button", { name: /Approve Contract/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Request Revision/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject/i })).toBeDisabled();

    // Even if awaitingHumanDecision were true, failureReason must keep it disabled
    rerender(
      <DecisionDock
        onDecision={onDecision}
        currentStatus="FAILED"
        awaitingHumanDecision={true}
        failureReason="LLM provider timeout"
      />
    );
    expect(screen.getByRole("button", { name: /Approve Contract/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Request Revision/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject/i })).toBeDisabled();

    // Enabled when awaitingHumanDecision is true and not failed/resolved
    rerender(
      <DecisionDock
        onDecision={onDecision}
        currentStatus="PAUSED_AT_HUMAN_REVIEW"
        awaitingHumanDecision={true}
        failureReason={null}
      />
    );
    expect(screen.getByRole("button", { name: /Approve Contract/i })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /Request Revision/i })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject/i })).not.toBeDisabled();
  });

  it("PolicyInspector renders Package A failure_reason, error_code, and nullable scores", () => {
    const failedState: GraphState = {
      contract_id: "c-pkgb-001",
      policy_id: 77,
      thread_id: "t-fail",
      rules: [{ name: "Cap", query: "cap" }],
      retrieved_clauses: {},
      crag_findings: [],
      deviations: [],
      risk_score: null,
      compliance_score: null,
      status: "FAILED",
      failure_reason: "Embedding dimension mismatch",
      error_code: "EMBEDDING_ERROR",
      awaiting_human_decision: false,
      iteration_count: 1,
      max_iterations: 3,
    };

    render(<PolicyInspector graphState={failedState} policy={{ id: 77, name: "P77", rules: [] }} />);

    expect(screen.getByText(/Audit Failed \(EMBEDDING_ERROR\)/i)).toBeInTheDocument();
    expect(screen.getByText("Embedding dimension mismatch")).toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(2);
  });
});
