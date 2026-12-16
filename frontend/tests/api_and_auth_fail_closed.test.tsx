import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { Navbar } from "@/components/layout/Navbar";
import { api, setAuthTokenGetter, setActiveOrgId } from "@/lib/api";

const mockPush = vi.fn();
const mockRefresh = vi.fn();
const mockSignOut = vi.fn().mockResolvedValue(undefined);

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/profile",
}));

vi.mock("@clerk/nextjs", () => ({
  useClerk: () => ({ signOut: mockSignOut }),
  useAuth: () => ({ getToken: vi.fn().mockResolvedValue("clerk-test-token"), isLoaded: true, isSignedIn: true }),
}));

describe("API Client, Clerk Bearer Injection, X-Org-Id & Fail-Closed Flows", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    setAuthTokenGetter(null);
    setActiveOrgId(null);
    router = installFakeFetch();
  });

  afterEach(() => {
    router.restore();
  });

  it("navbar clears user and hides admin on 401 without impersonation", async () => {
    router.get("/health", { status: 200, json: { status: "healthy", service: "docusage" } });
    router.get("/auth/me", { status: 401, json: { detail: "Not authenticated" } });

    render(<Navbar />);

    await waitFor(() => {
      expect(screen.queryByText(/Admin & Roles/i)).not.toBeInTheDocument();
    });
    expect(screen.getByText(/Sign In/i)).toBeInTheDocument();
  });

  it("api client sends Clerk bearer token and X-Org-Id header and fails closed on 401", async () => {
    setAuthTokenGetter(async () => "clerk-jwt-abc");
    setActiveOrgId("org-workspace-2");

    let failAuth = false;
    router.get("/auth/me", (req) => {
      if (failAuth) {
        return { status: 401, json: { detail: "Invalid token" } };
      }
      const authHeader = req.headers.get("Authorization");
      const orgHeader = req.headers.get("X-Org-Id");
      if (authHeader !== "Bearer clerk-jwt-abc" || orgHeader !== "org-workspace-2") {
        return { status: 401, json: { detail: "Missing headers" } };
      }
      return {
        status: 200,
        json: {
          user: {
            id: "u-1",
            email: "counsel@acme.com",
            name: "Jane Counsel",
            org_id: "org-workspace-2",
            role: "Counsel",
            priority: 50,
            is_admin: false,
            is_personal_workspace: false,
          },
        },
      };
    });

    const me = await api.getMe();
    expect(me.user.name).toBe("Jane Counsel");
    expect(me.user.org_id).toBe("org-workspace-2");

    failAuth = true;
    await expect(api.getMe()).rejects.toThrow(/401/);
  });
});
