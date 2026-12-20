import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import React from "react";
import { ContractTable } from "@/components/contracts/ContractTable";
import ContractsPage from "@/app/contracts/page";
import { Contract } from "@/types";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";

vi.mock("@clerk/nextjs", () => ({
  useUser: () => ({ isLoaded: true, isSignedIn: true, user: { id: "user-1" } }),
  useAuth: () => ({ isLoaded: true, userId: "user-1", getToken: async () => "test-token" }),
  useClerk: () => ({ signOut: vi.fn() }),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/contracts",
}));

describe("Ingestion State Machine UI", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    router = installFakeFetch();
    router.get("/auth/me", {
      status: 200,
      json: {
        user: {
          id: "u-1",
          email: "counsel@example.com",
          name: "Counsel",
          org_id: "org-1",
          role: "Counsel",
          priority: 50,
          is_admin: false,
          is_personal_workspace: false,
        },
      },
    });
    router.get("/orgs", {
      status: 200,
      json: { workspaces: [{ id: "org-1", name: "Legal", slug: "legal", is_personal: false, role: "Counsel" }] },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    router.restore();
  });

  it("renders Queued, Processing, Completed, Failed badges, failure reason, and Retry Ingestion action", () => {
    const onRetry = vi.fn();
    const contracts: Contract[] = [
      {
        id: "c-1",
        name: "Queued.pdf",
        file_path: "data/contracts/1.pdf",
        metadata: {},
        created_at: "2026-12-20T10:00:00Z",
        ingestion_status: "queued",
      },
      {
        id: "c-2",
        name: "Processing.pdf",
        file_path: "data/contracts/2.pdf",
        metadata: {},
        created_at: "2026-12-20T10:01:00Z",
        ingestion_status: "processing",
      },
      {
        id: "c-3",
        name: "Completed.pdf",
        file_path: "data/contracts/3.pdf",
        metadata: {},
        created_at: "2026-12-20T10:02:00Z",
        ingestion_status: "completed",
      },
      {
        id: "c-4",
        name: "Failed.pdf",
        file_path: "data/contracts/4.pdf",
        metadata: { ingestion_error: "Embedding API timeout" },
        created_at: "2026-12-20T10:03:00Z",
        ingestion_status: "failed",
        ingestion_error: "Embedding API timeout",
      },
    ];

    render(<ContractTable contracts={contracts} onRetryIngestion={onRetry} />);

    expect(screen.getByText("Queued")).toBeInTheDocument();
    expect(screen.getByText("Processing")).toBeInTheDocument();
    expect(screen.getByText("Completed")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("Embedding API timeout")).toBeInTheDocument();

    const retryBtn = screen.getByRole("button", { name: /Retry Ingestion/i });
    fireEvent.click(retryBtn);
    expect(onRetry).toHaveBeenCalledWith("c-4");
  });

  it("polls while a contract is queued/processing and allows retrying failed ingestion", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let listCallCount = 0;

    router.get("/contracts/?skip=0&limit=100", () => {
      listCallCount += 1;
      if (listCallCount === 1) {
        return {
          status: 200,
          json: [
            {
              id: "c-queued",
              name: "Live_MSA.pdf",
              file_path: "data/contracts/live.pdf",
              metadata: {},
              created_at: "2026-12-20T10:00:00Z",
              ingestion_status: "queued",
            },
            {
              id: "c-failed",
              name: "Broken_NDA.pdf",
              file_path: "data/contracts/broken.pdf",
              metadata: { ingestion_error: "Parser crashed" },
              created_at: "2026-12-20T09:55:00Z",
              ingestion_status: "failed",
              ingestion_error: "Parser crashed",
            },
          ],
        };
      }
      return {
        status: 200,
        json: [
          {
            id: "c-queued",
            name: "Live_MSA.pdf",
            file_path: "data/contracts/live.pdf",
            metadata: {},
            created_at: "2026-12-20T10:00:00Z",
            ingestion_status: "completed",
          },
          {
            id: "c-failed",
            name: "Broken_NDA.pdf",
            file_path: "data/contracts/broken.pdf",
            metadata: { ingestion_error: "Parser crashed" },
            created_at: "2026-12-20T09:55:00Z",
            ingestion_status: "failed",
            ingestion_error: "Parser crashed",
          },
        ],
      };
    });

    router.post("/contracts/c-failed/retry-ingestion", {
      status: 200,
      json: {
        id: "c-failed",
        name: "Broken_NDA.pdf",
        file_path: "data/contracts/broken.pdf",
        metadata: {},
        created_at: "2026-12-20T09:55:00Z",
        ingestion_status: "queued",
        ingestion_error: null,
        task_id: "task-retry-1",
      },
    });

    render(<ContractsPage />);

    await waitFor(() => {
      expect(screen.getByText("Live_MSA.pdf")).toBeInTheDocument();
      expect(screen.getByText("Queued")).toBeInTheDocument();
      expect(screen.getByText("Parser crashed")).toBeInTheDocument();
    });

    // Advance timer past 2500ms polling interval -> Live_MSA transitions from Queued to Completed
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });

    await waitFor(() => {
      expect(listCallCount).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("Completed")).toBeInTheDocument();
    });

    // Click Retry Ingestion on Broken_NDA.pdf -> transitions from Failed to Queued
    const retryBtn = screen.getByRole("button", { name: /Retry Ingestion/i });
    fireEvent.click(retryBtn);

    await waitFor(() => {
      expect(screen.getByText("Queued")).toBeInTheDocument();
      expect(screen.queryByText("Parser crashed")).not.toBeInTheDocument();
    });
  });
});
