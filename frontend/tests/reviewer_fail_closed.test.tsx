import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { api } from "@/lib/api";
import ContractReviewPage from "@/app/contracts/[id]/page";
import { PolicyInspector } from "@/components/reviewer/PolicyInspector";
import { DocumentViewer } from "@/components/reviewer/DocumentViewer";
import { GraphState } from "@/types";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-uuid-123" }),
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/contracts/c-uuid-123",
}));

describe("Phase 5B — Reviewer Workspace, HITL & Fail-Closed Deviations", () => {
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
          email: "counsel@acme.com",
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

  it("review_page_fails_closed_on_403_404_and_avoids_duplicate_start_analysis", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-uuid-123", {
      status: 403,
      json: { detail: "Access denied to this contract" },
    });
    router.get("/contracts/c-uuid-123/clauses", { status: 403, json: { detail: "Denied" } });

    render(<ContractReviewPage />);

    await waitFor(() => {
      expect(screen.getByText(/Access denied/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Contract_Document\.pdf/i)).not.toBeInTheDocument();

    const startCalls = router.requests.filter((r) => r.pathname.includes("/graph/start/"));
    expect(startCalls.length).toBe(0);
  });

  it("handle_decision_does_not_mutate_to_approved_when_submit_review_fails", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-uuid-123", {
      status: 200,
      json: {
        id: "c-uuid-123",
        name: "MSA_2026.pdf",
        file_path: "data/contracts/msa.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-14T00:00:00Z",
        ingestion_status: "completed",
      },
    });
    router.get("/contracts/c-uuid-123/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-uuid-123\/graph\/start\/1/, {
      status: 200,
      json: {
        thread_id: "contract-c-uuid-123-pol1-session",
        status: "AWAITING_HUMAN_DECISION",
        is_interrupted: true,
        awaiting_human_decision: true,
        failure_reason: null,
        error_code: null,
        next_step: ["human_review"],
        state: {
          contract_id: "c-uuid-123",
          policy_id: 1,
          thread_id: "contract-c-uuid-123-pol1-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [
            {
              rule_name: "Cap",
              status: "DEVIATION",
              confidence_score: 0.9,
              retrieval_grade: "CORRECT",
              citations: [],
              rationale: "Liability uncapped.",
            },
          ],
          deviations: [],
          risk_score: 0.5,
          compliance_score: 0.5,
          status: "PAUSED_AT_HUMAN_REVIEW",
          awaiting_human_decision: true,
          failure_reason: null,
          error_code: null,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });
    router.post(/^\/contracts\/graph\/.+\/review$/, {
      status: 403,
      json: { detail: "Insufficient seniority to approve" },
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      expect(screen.getAllByText(/MSA_2026\.pdf/i).length).toBeGreaterThan(0);
    });

    const approveBtn = await screen.findByRole("button", { name: /Approve/i });
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(screen.getByText(/Insufficient seniority to approve/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/APPROVED_BY_LEGAL/i)).not.toBeInTheDocument();
  });

  it("inspector_renders_waived_by_counsel_and_true_zero_confidence", () => {
    const graphState: GraphState = {
      contract_id: "c-uuid-123",
      policy_id: 1,
      thread_id: "t-1",
      rules: [{ name: "Liability", query: "liability" }],
      retrieved_clauses: {},
      crag_findings: [
        {
          rule_name: "Liability",
          status: "WAIVED_BY_COUNSEL",
          confidence_score: 0,
          retrieval_grade: "CORRECT",
          citations: [
            {
              chunk_index: 0,
              exact_quote: "Liability capped at 1x fees.",
              section_reference: "Section 8",
            },
          ],
          rationale: "Waived by senior counsel.",
        },
      ],
      deviations: [
        {
          rule: "Indemnity",
          risk: "HIGH",
          reason: "Uncapped indemnity clause.",
        },
      ],
      risk_score: 0.4,
      status: "WAIVED_BY_COUNSEL",
      iteration_count: 1,
      max_iterations: 3,
    };

    render(
      <>
        <PolicyInspector
          graphState={graphState}
          policy={{ id: 1, name: "Standard", rules: graphState.rules }}
        />
        <DocumentViewer
          contract={{
            id: "c-uuid-123",
            name: "MSA.pdf",
            file_path: "data/contracts/msa.pdf",
            metadata: {},
            created_at: "2026-12-14T00:00:00Z",
          }}
          clauses={[]}
          highlightedClauses={[
            {
              id: "f-0",
              section: "Section 8",
              text: "Liability capped at 1x fees.",
              type: "SATISFIED",
              ruleName: "Liability",
              confidence: 0,
              exactQuote: "Liability capped at 1x fees.",
            },
          ]}
        />
      </>
    );

    expect(screen.getByText(/WAIVED BY COUNSEL/i)).toBeInTheDocument();
    expect(screen.queryByText(/WAIVED BY_COUNSEL/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Uncapped indemnity clause/i)).toBeInTheDocument();
    expect(screen.getByText(/Confidence:\s*0%/i)).toBeInTheDocument();
    expect(screen.queryByText(/Confidence:\s*95%/i)).not.toBeInTheDocument();
  });

  it("failed_run_with_zero_findings_shows_na_surfaces_failure_reason_and_disables_decision_dock", async () => {
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-uuid-123", {
      status: 200,
      json: {
        id: "c-uuid-123",
        name: "Failed_MSA.pdf",
        file_path: "data/contracts/failed.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-14T00:00:00Z",
        ingestion_status: "completed",
      },
    });
    router.get("/contracts/c-uuid-123/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-uuid-123\/graph\/start\/1/, {
      status: 200,
      json: {
        thread_id: "contract-c-uuid-123-pol1-session",
        status: "FAILED",
        is_interrupted: false,
        awaiting_human_decision: false,
        failure_reason: "Vector store retrieval failed: pgvector decode error",
        error_code: "RETRIEVAL_ERROR",
        next_step: [],
        state: {
          contract_id: "c-uuid-123",
          policy_id: 1,
          thread_id: "contract-c-uuid-123-pol1-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: null,
          compliance_score: null,
          status: "FAILED",
          failure_reason: "Vector store retrieval failed: pgvector decode error",
          error_code: "RETRIEVAL_ERROR",
          awaiting_human_decision: false,
          iteration_count: 0,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      expect(
        screen.getByText(/Vector store retrieval failed: pgvector decode error/i)
      ).toBeInTheDocument();
    });

    expect(screen.queryByText("100%")).not.toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("FAILED")).toBeInTheDocument();

    const feedbackInput = screen.getByPlaceholderText(/Waive uncapped liability/i);
    const approveBtn = screen.getByRole("button", { name: /Approve Contract/i });
    const reviseBtn = screen.getByRole("button", { name: /Request Revision/i });
    const rejectBtn = screen.getByRole("button", { name: /Reject/i });

    expect(feedbackInput).toBeDisabled();
    expect(approveBtn).toBeDisabled();
    expect(reviseBtn).toBeDisabled();
    expect(rejectBtn).toBeDisabled();
  });

  it("policy_inspector_never_shows_100_percent_when_initializing_or_empty_findings", () => {
    render(<PolicyInspector graphState={null} policy={{ id: 1, name: "Standard", rules: [] }} />);
    expect(screen.queryByText("100%")).not.toBeInTheDocument();
    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(2);
  });

  it("parallel_list_policies_load_does_not_wipe_existing_403_error_notice", async () => {
    let resolvePolicies!: (value: any[]) => void;
    const policiesPromise = new Promise<any[]>((resolve) => {
      resolvePolicies = resolve;
    });
    const listPoliciesSpy = vi.spyOn(api, "listPolicies").mockReturnValue(policiesPromise);

    try {
      router.get("/settings/", {
        status: 200,
        json: { missing_credentials: true, is_configured: false },
      });
      router.get("/contracts/c-uuid-123", {
        status: 200,
        json: {
          id: "c-uuid-123",
          name: "MSA_2026.pdf",
          file_path: "data/contracts/msa.pdf",
          ingestion_status: "failed",
          ingestion_error: "Parsing timed out",
          metadata: { size: 1024, pages: 2 },
          created_at: "2026-12-14T00:00:00Z",
        },
      });
      router.get("/contracts/c-uuid-123/clauses", { status: 200, json: [] });
      router.post("/contracts/c-uuid-123/retry-ingestion", {
        status: 403,
        json: { detail: "Forbidden: cannot retry ingestion" },
      });
      router.get(/^\/contracts\/graph\/.+$/, {
        status: 404,
        json: { detail: "No existing thread" },
      });
      router.post(/^\/contracts\/c-uuid-123\/graph\/start\/1/, {
        status: 200,
        json: {
          thread_id: "contract-c-uuid-123-pol1-session",
          status: "COMPLETED",
          is_interrupted: false,
          awaiting_human_decision: false,
          failure_reason: null,
          error_code: null,
          state: {
            contract_id: "c-uuid-123",
            policy_id: 1,
            findings: [],
            risk_score: 0,
            compliance_score: 100,
            status: "COMPLETED",
            awaiting_human_decision: false,
            iteration_count: 1,
            max_iterations: 3,
          },
        },
      });

      render(<ContractReviewPage />);

      const retryBtn = await screen.findByRole("button", { name: /Retry Ingestion/i });
      fireEvent.click(retryBtn);

      await waitFor(() => {
        expect(screen.getByText(/Forbidden: cannot retry ingestion/i)).toBeInTheDocument();
      });

      // Now parallel listPolicies resolves second
      resolvePolicies([{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }]);

      await waitFor(() => {
        expect(screen.getByRole("combobox", { name: /Select compliance policy/i })).toBeInTheDocument();
      });

      // The 403 error notice must still be visible and not wiped by listPolicies().then(...)
      expect(screen.getByText(/Forbidden: cannot retry ingestion/i)).toBeInTheDocument();
    } finally {
      listPoliciesSpy.mockRestore();
    }
  });
});
