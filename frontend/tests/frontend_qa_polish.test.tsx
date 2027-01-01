import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import SettingsPage from "@/app/settings/page";
import { SettingsModal } from "@/components/settings/SettingsModal";
import ContractReviewPage from "@/app/contracts/[id]/page";
import { UploadModal } from "@/components/contracts/UploadModal";
import { ThemeProvider } from "@/components/theme/ThemeProvider";

vi.mock("@clerk/nextjs", () => ({
  useUser: () => ({ isLoaded: true, isSignedIn: true, user: { id: "user-1" } }),
  useAuth: () => ({ isLoaded: true, userId: "user-1", getToken: async () => "test-token" }),
  useClerk: () => ({ signOut: vi.fn() }),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-polish-1" }),
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
  usePathname: () => "/settings",
}));

const PROVIDERS_FIXTURE = {
  providers: [
    {
      id: "openai",
      name: "OpenAI",
      requires_api_key: true,
      llm_models: ["gpt-4o"],
      embedding_models: ["text-embedding-3-small"],
    },
  ],
};

describe("Frontend QA Polish", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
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
    router.get("/orgs", {
      status: 200,
      json: { workspaces: [] },
    });
  });

  afterEach(() => {
    localStorage.clear();
    router.restore();
  });

  it("shows an inline error banner on /settings when saveSettings fails with 403 before org creation", async () => {
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
    router.get("/settings/", {
      status: 403,
      json: { detail: "Active organization required before configuring settings." },
    });
    router.post("/settings/", {
      status: 403,
      json: { detail: "Create or select an organization before saving provider settings." },
    });

    render(
      <ThemeProvider>
        <SettingsPage />
      </ThemeProvider>
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /Active organization required before configuring settings/i
      );
    });

    const saveBtn = await screen.findByRole("button", { name: /Save Configuration/i });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /Create or select an organization before saving provider settings/i
      );
    });
  });

  it("shows an inline error banner in SettingsModal when saveSettings fails with 403", async () => {
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
    router.get("/settings/", {
      status: 200,
      json: {
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        has_api_key: false,
        is_configured: false,
        missing_credentials: true,
      },
    });
    router.post("/settings/", {
      status: 403,
      json: { detail: "Workspace organization required." },
    });

    render(<SettingsModal isOpen={true} onClose={vi.fn()} />);

    const saveBtn = await screen.findByRole("button", { name: /Save & Apply Settings/i });
    fireEvent.click(saveBtn);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Workspace organization required/i);
  });

  it("disables PDF and JSON export buttons while contract ingestion is processing", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        has_api_key: true,
        is_configured: true,
        missing_credentials: false,
      },
    });
    router.get("/policies/?skip=0&limit=50", {
      status: 200,
      json: [{ id: 10, name: "Default Policy", rules: [{ name: "Cap", query: "cap" }] }],
    });
    router.get("/contracts/c-polish-1", {
      status: 200,
      json: {
        id: "c-polish-1",
        name: "Processing_MSA.pdf",
        file_path: "data/contracts/proc.pdf",
        metadata: {},
        created_at: "2026-12-21T00:00:00Z",
        ingestion_status: "processing",
      },
    });
    router.get("/contracts/c-polish-1/clauses", { status: 200, json: [] });
    router.get("/contracts/graph/contract-c-polish-1-pol10-session", {
      status: 404,
      json: { detail: "Not found" },
    });
    router.post("/contracts/c-polish-1/graph/start/10?thread_id=contract-c-polish-1-pol10-session", {
      status: 200,
      json: {
        thread_id: "contract-c-polish-1-pol10-session",
        status: "INITIALIZING",
        is_interrupted: false,
        awaiting_human_decision: false,
        next_step: [],
        state: {
          contract_id: "c-polish-1",
          policy_id: 10,
          thread_id: "contract-c-polish-1-pol10-session",
          rules: [],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: 0,
          compliance_score: 0,
          status: "INITIALIZING",
          awaiting_human_decision: false,
          iteration_count: 0,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    const pdfBtn = await screen.findByRole("button", { name: /PDF/i });
    const jsonBtn = await screen.findByRole("button", { name: /JSON/i });

    expect(pdfBtn).toBeDisabled();
    expect(jsonBtn).toBeDisabled();
    expect(pdfBtn).toHaveAttribute(
      "title",
      "Export unavailable while contract ingestion is processing"
    );
    expect(jsonBtn).toHaveAttribute(
      "title",
      "Export unavailable while contract ingestion is processing"
    );
  });

  it("resets file input in finally and formats network errors in UploadModal", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
    const onClose = vi.fn();
    const onUploadSuccess = vi.fn();

    const { container } = render(
      <UploadModal isOpen={true} onClose={onClose} onUploadSuccess={onUploadSuccess} />
    );

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();

    const file = new File(["contract body"], "agreement.pdf", { type: "application/pdf" });
    Object.defineProperty(fileInput, "value", {
      writable: true,
      value: "C:\\fakepath\\agreement.pdf",
    });

    fireEvent.change(fileInput, { target: { files: [file] } });

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Unable to reach upload server or storage service. Please check your connection and try again."
    );
    expect(fileInput.value).toBe("");
    expect(onClose).not.toHaveBeenCalled();

    fetchSpy.mockRestore();
  });

  it("deletes provider credentials from /settings with confirmation", async () => {
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
    router.get("/settings/", {
      status: 200,
      json: {
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        has_api_key: true,
        is_configured: true,
        status_label: "Ready",
      },
    });
    router.delete("/settings/", { status: 204 });

    render(
      <ThemeProvider>
        <SettingsPage />
      </ThemeProvider>
    );

    const clearBtn = await screen.findByRole("button", { name: /Clear Credentials/i });
    fireEvent.click(clearBtn);

    const confirmBtn = await screen.findByRole("button", { name: /Confirm Delete/i });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(screen.getByTestId("settings-status-banner")).toHaveTextContent(
        /Stored provider credentials and settings deleted/i
      );
    });
    expect(
      router.requests.filter((r) => r.method === "DELETE" && r.pathname === "/settings/").length
    ).toBe(1);
  });

  it("deletes provider credentials from SettingsModal with confirmation", async () => {
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
    router.get("/settings/", {
      status: 200,
      json: {
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        has_api_key: true,
        is_configured: true,
        status_label: "Ready",
      },
    });
    router.delete("/settings/", { status: 204 });

    render(<SettingsModal isOpen={true} onClose={vi.fn()} />);

    const clearBtn = await screen.findByRole("button", { name: /Clear Credentials/i });
    fireEvent.click(clearBtn);

    const confirmBtn = await screen.findByRole("button", { name: /Confirm Delete/i });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        /Stored provider credentials and settings deleted/i
      );
    });
    expect(
      router.requests.filter((r) => r.method === "DELETE" && r.pathname === "/settings/").length
    ).toBe(1);
  });

  it("gates DecisionDock unless contract ingestion_status is completed", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        provider: "openai",
        selected_llm: "gpt-4o",
        selected_embedding: "text-embedding-3-small",
        has_api_key: true,
        is_configured: true,
      },
    });
    router.get("/policies/", {
      status: 200,
      json: [{ id: 10, name: "Default Policy", rules: [] }],
    });
    router.get("/contracts/c-polish-1", {
      status: 200,
      json: {
        id: "c-polish-1",
        name: "MSA.pdf",
        file_path: "data/contracts/msa.pdf",
        metadata: { size: 1024, pages: 2 },
        created_at: "2026-12-20T00:00:00Z",
        ingestion_status: "pending",
      },
    });
    router.get("/contracts/c-polish-1/clauses", { status: 200, json: [] });
    router.get("/contracts/c-polish-1/graph/state/contract-c-polish-1-pol10-session", {
      status: 200,
      json: {
        thread_id: "contract-c-polish-1-pol10-session",
        status: "PAUSED_AT_HUMAN_REVIEW",
        is_interrupted: true,
        awaiting_human_decision: true,
        next_step: ["human_review"],
        state: {
          contract_id: "c-polish-1",
          policy_id: 10,
          thread_id: "contract-c-polish-1-pol10-session",
          rules: [],
          retrieved_clauses: {},
          crag_findings: [],
          deviations: [],
          risk_score: 0,
          compliance_score: 80,
          status: "PAUSED_AT_HUMAN_REVIEW",
          awaiting_human_decision: true,
          iteration_count: 1,
          max_iterations: 3,
        },
      },
    });

    render(<ContractReviewPage />);

    const approveBtn = await screen.findByRole("button", { name: /Approve Contract/i });
    expect(approveBtn).toBeDisabled();
  });
});
