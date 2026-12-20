import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { PolicyInspector } from "@/components/reviewer/PolicyInspector";
import { SettingsModal } from "@/components/settings/SettingsModal";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import type { GraphState } from "@/types";

describe("FundingMode badges (Platform-Funded vs BYOK)", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    router = installFakeFetch();
    router.get("/settings/providers", {
      status: 200,
      json: {
        providers: [
          {
            id: "openai",
            name: "OpenAI",
            requires_api_key: true,
            llm_models: ["gpt-4o"],
            embedding_models: ["text-embedding-3-small"],
          },
        ],
      },
    });
  });

  afterEach(() => {
    router.restore();
  });

  it("PolicyInspector renders Platform-Funded and BYOK badges from GraphState.funding_mode", () => {
    const baseState: GraphState = {
      contract_id: "c-1",
      policy_id: 1,
      thread_id: "t-1",
      rules: [],
      retrieved_clauses: {},
      deviations: [],
      risk_score: null,
      compliance_score: null,
      status: "FAILED",
      failure_reason: "Platform rate limit reached (rpm), available again at 2026-12-20T15:00:00Z",
      error_code: "RATE_LIMIT_EXCEEDED",
      awaiting_human_decision: false,
      funding_mode: "platform",
      iteration_count: 0,
      max_iterations: 3,
    };

    const { rerender } = render(<PolicyInspector graphState={baseState} />);
    expect(screen.getByTestId("funding-mode-badge").textContent).toBe("Platform-Funded");

    rerender(<PolicyInspector graphState={{ ...baseState, funding_mode: "byok", status: "AUTO_COMPLETED", failure_reason: null }} />);
    expect(screen.getByTestId("funding-mode-badge").textContent).toBe("BYOK");
  });

  it("SettingsModal renders Platform-Funded badge when GET /api/settings/ returns funding_mode='platform'", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 1,
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        api_key_masked: "",
        has_api_key: false,
        funding_mode: "platform",
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
      },
    });

    render(<SettingsModal isOpen={true} onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId("funding-mode-badge").textContent).toBe("Platform-Funded");
    });
  });
});
