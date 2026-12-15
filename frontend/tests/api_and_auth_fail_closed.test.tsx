import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { Navbar } from "@/components/layout/Navbar";
import ProfilePage from "@/app/profile/page";
import { api } from "@/lib/api";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/profile",
}));

describe("Phase 5A — Real API Client, Navbar & Profile Fail-Closed Flows", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    router = installFakeFetch();
  });

  afterEach(() => {
    router.restore();
  });

  it("navbar_clears_user_and_hides_admin_on_401_no_eleanor_impersonation", async () => {
    localStorage.setItem("docusage_token", "expired.token");
    router.get("/health", { status: 200, json: { status: "healthy", service: "docusage" } });
    router.get("/auth/me", { status: 401, json: { detail: "Not authenticated" } });
    router.post("/auth/refresh", { status: 401, json: { detail: "No refresh token" } });

    render(<Navbar />);

    await waitFor(() => {
      expect(screen.queryByText(/Eleanor Vance/i)).not.toBeInTheDocument();
    });
    expect(screen.queryByText(/Admin & Roles/i)).not.toBeInTheDocument();
  });

  it("api_client_refreshes_expired_token_once_on_401_and_redirects_on_refresh_failure", async () => {
    localStorage.setItem("docusage_token", "expired-access");
    localStorage.setItem("docusage_refresh_token", "valid-refresh");

    router.get(
      "/auth/me",
      { status: 401, json: { detail: "Token expired" } },
      { once: true }
    );
    router.post(
      "/auth/refresh",
      {
        status: 200,
        json: {
          access_token: "new-access",
          refresh_token: "new-refresh",
          token_type: "Bearer",
          expires_in: 1800,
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
      },
      { once: true }
    );
    router.get(
      "/auth/me",
      {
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
      },
      { once: true }
    );

    const me = await api.getMe();
    expect(me.user.name).toBe("Jane Counsel");
    expect(localStorage.getItem("docusage_token")).toBe("new-access");
    expect(localStorage.getItem("docusage_refresh_token")).toBe("new-refresh");

    // Now test refresh failure clears tokens
    router.get("/auth/me", { status: 401, json: { detail: "Expired" } });
    router.post("/auth/refresh", { status: 401, json: { detail: "Revoked" } });
    await expect(api.getMe()).rejects.toThrow(/401/);
    expect(localStorage.getItem("docusage_token")).toBeNull();
    expect(localStorage.getItem("docusage_refresh_token")).toBeNull();
  });

  it("profile_session_revocation_shows_error_without_fake_success_on_api_failure", async () => {
    localStorage.setItem("docusage_token", "valid-access");
    router.get("/health", { status: 200, json: { status: "healthy", service: "docusage" } });
    router.get(
      "/auth/me",
      {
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
      },
      { once: true }
    );
    router.get("/auth/profile", {
      status: 200,
      json: {
        profile: {
          id: "u-1",
          email: "counsel@acme.com",
          name: "Jane Counsel",
          org_id: "org-1",
          role_name: "Counsel",
          priority: 50,
          is_admin: false,
          preferences: {},
          active_sessions_count: 1,
        },
      },
    });
    router.get("/auth/sessions", {
      status: 200,
      json: {
        sessions: [
          {
            id: "11111111-1111-1111-1111-111111111111",
            device_info: "MacBook Pro",
            ip_address: "203.0.113.10",
            last_active: "Active Now",
            is_current: false,
          },
        ],
      },
    });
    router.post("/auth/sessions/revoke", {
      status: 500,
      json: { detail: "Session revocation failed" },
    });

    render(<ProfilePage />);

    const sessionsTab = await screen.findByRole("button", { name: /Security & Sessions/i });
    fireEvent.click(sessionsTab);

    await waitFor(() => {
      expect(screen.getByText(/MacBook Pro/i)).toBeInTheDocument();
    });

    const revokeBtn = screen.getByRole("button", { name: /Revoke/i });
    fireEvent.click(revokeBtn);

    await waitFor(() => {
      expect(screen.getByText(/Session revocation failed/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/MacBook Pro/i)).toBeInTheDocument();
    expect(screen.queryByText(/Session revocation completed locally/i)).not.toBeInTheDocument();
  });
});
