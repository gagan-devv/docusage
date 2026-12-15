import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import ContractsPage from "@/app/contracts/page";
import PoliciesPage from "@/app/policies/page";
import NewPolicyPage from "@/app/policies/new/page";
import EvalsPage from "@/app/evals/page";
import DashboardPage from "@/app/page";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/contracts",
}));

describe("Phase 5C — Dashboard, Contracts, Policies & Evals Fail-Closed Flows", () => {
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

  it("contracts_and_policies_preserve_items_and_show_error_on_delete_or_create_failure", async () => {
    router.get("/contracts/?skip=0&limit=100", {
      status: 200,
      json: [
        {
          id: "uuid-contract-1",
          name: "Vendor_MSA.pdf",
          file_path: "data/contracts/vendor.pdf",
          metadata: {},
          created_at: "2026-12-14T00:00:00Z",
          ingestion_status: "completed",
        },
      ],
    });
    router.delete("/contracts/uuid-contract-1", {
      status: 403,
      json: { detail: "Cannot delete contract" },
    });

    const { unmount } = render(<ContractsPage />);
    await waitFor(() => {
      expect(screen.getByText("Vendor_MSA.pdf")).toBeInTheDocument();
    });

    const deleteBtn = screen.getByTitle(/Delete contract/i) || screen.getByRole("button", { name: /Delete/i });
    fireEvent.click(deleteBtn);

    await waitFor(() => {
      expect(screen.getByText(/Cannot delete contract/i)).toBeInTheDocument();
    });
    expect(screen.getByText("Vendor_MSA.pdf")).toBeInTheDocument();
    unmount();

    // NewPolicyPage should NOT redirect on API create failure
    router.post("/policies/", {
      status: 500,
      json: { detail: "Policy DB error" },
    });
    render(<NewPolicyPage />);
    fireEvent.change(screen.getByPlaceholderText(/e\.g\. Standard Cloud/i), {
      target: { value: "Strict NDA Policy" },
    });
    const saveBtn = screen.getByRole("button", { name: /Create Policy|Save Policy/i });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(screen.getByText(/Policy DB error/i)).toBeInTheDocument();
    });
    expect(mockPush).not.toHaveBeenCalled();
  });

  it("contracts_tabs_filter_by_real_status_not_id_1", async () => {
    router.get("/contracts/?skip=0&limit=100", {
      status: 200,
      json: [
        {
          id: "uuid-a",
          name: "Pending_Contract.pdf",
          file_path: "data/contracts/a.pdf",
          metadata: {},
          created_at: "2026-12-14T00:00:00Z",
          ingestion_status: "pending",
        },
        {
          id: "uuid-b",
          name: "Ready_Contract.pdf",
          file_path: "data/contracts/b.pdf",
          metadata: {},
          created_at: "2026-12-14T00:00:00Z",
          ingestion_status: "completed",
        },
      ],
    });

    render(<ContractsPage />);
    await waitFor(() => {
      expect(screen.getByText("Pending_Contract.pdf")).toBeInTheDocument();
      expect(screen.getByText("Ready_Contract.pdf")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Pending/i }));
    expect(screen.getByText("Pending_Contract.pdf")).toBeInTheDocument();
    expect(screen.queryByText("Ready_Contract.pdf")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Compliant|Completed/i }));
    expect(screen.getByText("Ready_Contract.pdf")).toBeInTheDocument();
    expect(screen.queryByText("Pending_Contract.pdf")).not.toBeInTheDocument();
  });

  it("evals_and_dashboard_render_empty_or_error_states_without_fake_data", async () => {
    router.get("/contracts/?skip=0&limit=20", {
      status: 200,
      json: [
        {
          id: "uuid-e1",
          name: "Real_NDA.pdf",
          file_path: "data/contracts/real_nda.pdf",
          metadata: {},
          created_at: "2026-12-14T00:00:00Z",
        },
      ],
    });
    router.get("/contracts/uuid-e1/evals", {
      status: 200,
      json: [],
    });

    const { unmount } = render(<EvalsPage />);
    await waitFor(() => {
      expect(screen.getByText("Real_NDA.pdf")).toBeInTheDocument();
    });
    expect(screen.queryByText("94.2%")).not.toBeInTheDocument();
    expect(screen.queryByText("0.942")).not.toBeInTheDocument();
    unmount();

    router.get("/contracts/?skip=0&limit=10", {
      status: 500,
      json: { detail: "Contracts service unavailable" },
    });
    render(<DashboardPage />);
    await waitFor(() => {
      expect(screen.getByText(/Contracts service unavailable/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Master_Services_Agreement_2026\.pdf/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/94\.2%/i)).not.toBeInTheDocument();
  });
});
