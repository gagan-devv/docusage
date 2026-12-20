import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { SettingsModal } from "@/components/settings/SettingsModal";
import SettingsPage from "@/app/settings/page";
import ContractReviewPage from "@/app/contracts/[id]/page";
import { ThemeProvider } from "@/components/theme/ThemeProvider";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-uuid-provider-test" }),
  useRouter: () => ({
    push: vi.fn(),
    refresh: vi.fn(),
  }),
  usePathname: () => "/settings",
}));

const PROVIDERS_FIXTURE = {
  providers: [
    {
      id: "openai",
      name: "OpenAI",
      requires_api_key: true,
      llm_models: ["gpt-4o", "gpt-4o-mini"],
      embedding_models: ["text-embedding-3-small"],
    },
    {
      id: "local",
      name: "SentenceTransformers (Offline Baseline)",
      requires_api_key: false,
      llm_models: ["rule-based-auditor"],
      embedding_models: ["sentence-transformers/all-mpnet-base-v2"],
    },
  ],
};

describe("Provider readiness in Settings & audit blocking on ContractReviewPage", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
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
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
  });

  afterEach(() => {
    router.restore();
  });

  it("SettingsModal displays active provider and Missing API Key readiness badge", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 2,
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        api_key_masked: "",
        has_api_key: false,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
        is_configured: false,
        missing_credentials: true,
        status_label: "Missing API Key",
        status_reason: "OpenAI API key is required. Configure credentials in Settings.",
      },
    });

    render(<SettingsModal isOpen={true} onClose={vi.fn()} />);

    await waitFor(() => {
      const readinessBox = screen.getByTestId("active-provider-readiness");
      expect(readinessBox).toHaveTextContent("OpenAI");
      expect(readinessBox).toHaveTextContent("Missing API Key");
      expect(readinessBox).toHaveTextContent("OpenAI API key is required.");
    });
  });

  it("SettingsPage displays active provider and Ready badge for local provider", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 0,
        provider: "local",
        selected_llm: "rule-based-auditor",
        selected_embedding: "sentence-transformers/all-mpnet-base-v2",
        api_key_masked: "",
        has_api_key: false,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
        is_configured: true,
        missing_credentials: false,
        status_label: "Ready",
        status_reason: null,
      },
    });

    render(
      <ThemeProvider>
        <SettingsPage />
      </ThemeProvider>
    );

    await waitFor(() => {
      const readinessBox = screen.getByTestId("active-provider-readiness");
      expect(readinessBox).toHaveTextContent("SentenceTransformers (Offline Baseline)");
      expect(readinessBox).toHaveTextContent("Ready");
    });
  });

  it("ContractReviewPage blocks audit and shows /settings banner when active provider lacks credentials", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 2,
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        api_key_masked: "",
        has_api_key: false,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
        is_configured: false,
        missing_credentials: true,
        status_label: "Missing API Key",
        status_reason: "OpenAI API key is required. Configure credentials in Settings.",
      },
    });
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-uuid-provider-test", {
      status: 200,
      json: {
        id: "c-uuid-provider-test",
        name: "MSA_2026.pdf",
        file_path: "data/contracts/msa.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-14T00:00:00Z",
      },
    });
    router.get("/contracts/c-uuid-provider-test/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      const banner = screen.getByTestId("provider-not-configured-banner");
      expect(banner).toHaveTextContent("OpenAI API key is required");
      const link = screen.getByRole("link", { name: /Configure Provider/i });
      expect(link).toHaveAttribute("href", "/settings");
    });

    const startCalls = router.requests.filter((r) => r.pathname.includes("/graph/start/"));
    expect(startCalls.length).toBe(0);
  });

  it("ContractReviewPage surfaces PROVIDER_NOT_CONFIGURED banner when backend returns failed provider state", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 0,
        provider: "local",
        selected_llm: "rule-based-auditor",
        selected_embedding: "sentence-transformers/all-mpnet-base-v2",
        api_key_masked: "",
        has_api_key: false,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
        is_configured: true,
        missing_credentials: false,
        status_label: "Ready",
        status_reason: null,
      },
    });
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 1, name: "Standard Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-uuid-provider-test", {
      status: 200,
      json: {
        id: "c-uuid-provider-test",
        name: "MSA_2026.pdf",
        file_path: "data/contracts/msa.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-14T00:00:00Z",
      },
    });
    router.get("/contracts/c-uuid-provider-test/clauses", { status: 200, json: [] });
    router.get(/^\/contracts\/graph\/.+$/, {
      status: 404,
      json: { detail: "No existing thread" },
    });
    router.post(/^\/contracts\/c-uuid-provider-test\/graph\/start\/1/, {
      status: 200,
      json: {
        thread_id: "contract-c-uuid-provider-test-pol1-session",
        status: "FAILED",
        is_interrupted: false,
        awaiting_human_decision: false,
        failure_reason: "No LLM provider credentials configured. Configure a provider in Settings to run an audit.",
        error_code: "PROVIDER_NOT_CONFIGURED",
        next_step: [],
        state: {
          contract_id: "c-uuid-provider-test",
          policy_id: 1,
          thread_id: "contract-c-uuid-provider-test-pol1-session",
          rules: [{ name: "Cap", query: "cap" }],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: null,
          compliance_score: null,
          status: "FAILED",
          failure_reason: "No LLM provider credentials configured. Configure a provider in Settings to run an audit.",
          error_code: "PROVIDER_NOT_CONFIGURED",
          awaiting_human_decision: false,
          iteration_count: 0,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    await waitFor(() => {
      const banner = screen.getByTestId("provider-not-configured-banner");
      expect(banner).toHaveTextContent("No LLM provider credentials configured");
      const link = screen.getByRole("link", { name: /Configure Provider/i });
      expect(link).toHaveAttribute("href", "/settings");
    });
  });
});
