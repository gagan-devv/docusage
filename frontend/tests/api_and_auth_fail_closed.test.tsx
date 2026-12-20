import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { Navbar } from "@/components/layout/Navbar";
import { AuthTokenBridge } from "@/components/auth/AuthTokenBridge";
import { api, setAuthTokenGetter, setActiveOrgId } from "@/lib/api";

const mockPush = vi.fn();
const mockRefresh = vi.fn();
const mockSignOut = vi.fn().mockResolvedValue(undefined);
const mockUseAuth = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/profile",
}));

vi.mock("@clerk/nextjs", () => ({
  useClerk: () => ({ signOut: mockSignOut }),
  useAuth: () => mockUseAuth(),
}));

describe("API Client, Clerk Bearer Injection, X-Org-Id & Fail-Closed Flows", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue("clerk-test-token"),
      isLoaded: true,
      isSignedIn: true,
    });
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

  it("waits for AuthTokenBridge to report isLoaded=true before sending API request", async () => {
    let requestCount = 0;
    let capturedAuthHeader: string | null = null;

    router.get("/auth/me", (req) => {
      requestCount += 1;
      capturedAuthHeader = req.headers.get("Authorization");
      if (capturedAuthHeader !== "Bearer delayed-clerk-jwt") {
        return { status: 401, json: { detail: "Not authenticated" } };
      }
      return {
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
            is_personal_workspace: true,
          },
        },
      };
    });

    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue(null),
      isLoaded: false,
      isSignedIn: false,
    });

    const { rerender } = render(<AuthTokenBridge />);
    const mePromise = api.getMe();

    // Give microtasks/event loop a chance to fire if it wasn't waiting
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(requestCount).toBe(0);

    // Clerk finishes loading and provides a token
    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue("delayed-clerk-jwt"),
      isLoaded: true,
      isSignedIn: true,
    });
    rerender(<AuthTokenBridge />);

    const me = await mePromise;
    expect(requestCount).toBe(1);
    expect(capturedAuthHeader).toBe("Bearer delayed-clerk-jwt");
    expect(me.user.name).toBe("Jane Counsel");
  });

  it("waits for AuthTokenBridge to mount when API call is triggered beforehand", async () => {
    let requestCount = 0;
    let capturedAuthHeader: string | null = null;

    router.get("/auth/me", (req) => {
      requestCount += 1;
      capturedAuthHeader = req.headers.get("Authorization");
      return {
        status: 200,
        json: {
          user: {
            id: "u-2",
            email: "late@acme.com",
            name: "Late Mount",
            org_id: "org-1",
            role: "Owner",
            priority: 100,
            is_admin: true,
            is_personal_workspace: true,
          },
        },
      };
    });

    const mePromise = api.getMe();

    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(requestCount).toBe(0);

    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue("mounted-late-jwt"),
      isLoaded: true,
      isSignedIn: true,
    });
    render(<AuthTokenBridge />);

    const me = await mePromise;
    expect(requestCount).toBe(1);
    expect(capturedAuthHeader).toBe("Bearer mounted-late-jwt");
    expect(me.user.name).toBe("Late Mount");
  });

  it("stays fail-closed without Authorization header when Clerk is loaded and signed out", async () => {
    let capturedAuthHeader: string | null = "unexpected";

    router.get("/auth/me", (req) => {
      capturedAuthHeader = req.headers.get("Authorization");
      return { status: 401, json: { detail: "Not authenticated" } };
    });

    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue(null),
      isLoaded: true,
      isSignedIn: false,
    });

    render(<AuthTokenBridge />);

    await expect(api.getMe()).rejects.toThrow(/401/);
    expect(capturedAuthHeader).toBeNull();
  });

  it("public previewInvitation resolves immediately without waiting for Clerk auth readiness", async () => {
    setActiveOrgId("org-stale-99");
    let capturedAuthHeader: string | null = "unexpected";
    let capturedOrgHeader: string | null = "unexpected";

    router.get("/invitations/tok-123", (req) => {
      capturedAuthHeader = req.headers.get("Authorization");
      capturedOrgHeader = req.headers.get("X-Org-Id");
      return {
        status: 200,
        json: {
          invitation: {
            id: "inv-1",
            org_id: "org-1",
            org_name: "Acme Legal",
            email: "new@acme.com",
            role_id: 2,
            role_name: "Counsel",
            status: "pending",
          },
        },
      };
    });

    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockImplementation(() => new Promise(() => {})),
      isLoaded: false,
      isSignedIn: false,
    });
    render(<AuthTokenBridge />);

    const res = await api.previewInvitation("tok-123");
    expect(res.invitation.org_name).toBe("Acme Legal");
    expect(capturedAuthHeader).toBeNull();
    expect(capturedOrgHeader).toBeNull();
  });

  it("supplies qa-bypass-token immediately when NEXT_PUBLIC_QA_AUTH_BYPASS=1 outside production", async () => {
    const prevBypass = process.env.NEXT_PUBLIC_QA_AUTH_BYPASS;
    const prevEnv = process.env.ENVIRONMENT;
    const prevPublicEnv = process.env.NEXT_PUBLIC_ENVIRONMENT;
    process.env.NEXT_PUBLIC_QA_AUTH_BYPASS = "1";
    delete process.env.ENVIRONMENT;
    delete process.env.NEXT_PUBLIC_ENVIRONMENT;

    try {
      let capturedAuthHeader: string | null = null;
      router.get("/auth/me", (req) => {
        capturedAuthHeader = req.headers.get("Authorization");
        return {
          status: 200,
          json: {
            user: {
              id: "qa-1",
              email: "qa-admin@docusage.local",
              name: "QA Admin",
              org_id: "org-qa",
              role: "Owner",
              priority: 100,
              is_admin: true,
              is_personal_workspace: true,
            },
          },
        };
      });

      mockUseAuth.mockReturnValue({
        getToken: vi.fn().mockResolvedValue(null),
        isLoaded: false,
        isSignedIn: false,
      });

      render(<AuthTokenBridge />);

      const me = await api.getMe();
      expect(capturedAuthHeader).toBe("Bearer qa-bypass-token");
      expect(me.user.is_admin).toBe(true);
    } finally {
      if (prevBypass === undefined) delete process.env.NEXT_PUBLIC_QA_AUTH_BYPASS;
      else process.env.NEXT_PUBLIC_QA_AUTH_BYPASS = prevBypass;
      if (prevEnv === undefined) delete process.env.ENVIRONMENT;
      else process.env.ENVIRONMENT = prevEnv;
      if (prevPublicEnv === undefined) delete process.env.NEXT_PUBLIC_ENVIRONMENT;
      else process.env.NEXT_PUBLIC_ENVIRONMENT = prevPublicEnv;
    }
  });

  it("never supplies qa-bypass-token when ENVIRONMENT=production", async () => {
    const prevBypass = process.env.NEXT_PUBLIC_QA_AUTH_BYPASS;
    const prevEnv = process.env.ENVIRONMENT;
    process.env.NEXT_PUBLIC_QA_AUTH_BYPASS = "1";
    process.env.ENVIRONMENT = "production";

    try {
      let capturedAuthHeader: string | null = "unexpected";
      router.get("/auth/me", (req) => {
        capturedAuthHeader = req.headers.get("Authorization");
        return { status: 401, json: { detail: "Not authenticated" } };
      });

      mockUseAuth.mockReturnValue({
        getToken: vi.fn().mockResolvedValue(null),
        isLoaded: false,
        isSignedIn: false,
      });

      render(<AuthTokenBridge />);

      await expect(api.getMe()).rejects.toThrow(/401/);
      expect(capturedAuthHeader).toBeNull();
    } finally {
      if (prevBypass === undefined) delete process.env.NEXT_PUBLIC_QA_AUTH_BYPASS;
      else process.env.NEXT_PUBLIC_QA_AUTH_BYPASS = prevBypass;
      if (prevEnv === undefined) delete process.env.ENVIRONMENT;
      else process.env.ENVIRONMENT = prevEnv;
    }
  });

  it("latches auth-unavailable after waitForAuthReady timeout so subsequent calls do not stall, and resets when Clerk loads", async () => {
    let requestCount = 0;
    let capturedAuthHeader: string | null = null;

    router.get("/auth/me", (req) => {
      requestCount += 1;
      capturedAuthHeader = req.headers.get("Authorization");
      if (capturedAuthHeader !== "Bearer recovered-clerk-jwt") {
        return { status: 401, json: { detail: "Not authenticated" } };
      }
      return {
        status: 200,
        json: {
          user: {
            id: "u-3",
            email: "recovered@acme.com",
            name: "Recovered User",
            org_id: "org-1",
            role: "Counsel",
            priority: 50,
            is_admin: false,
            is_personal_workspace: true,
          },
        },
      };
    });

    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue(null),
      isLoaded: false,
      isSignedIn: false,
    });

    const { rerender } = render(<AuthTokenBridge />);

    // First call hits the timeout once
    const t0 = Date.now();
    await expect(api.getMe()).rejects.toThrow(/401/);
    const firstElapsed = Date.now() - t0;
    expect(firstElapsed).toBeGreaterThanOrEqual(120);
    expect(requestCount).toBe(1);

    // Re-rendering AuthTokenBridge while still unloaded must not clear the latch
    rerender(<AuthTokenBridge />);

    // Subsequent call must not stall for another timeout
    const t1 = Date.now();
    await expect(api.getMe()).rejects.toThrow(/401/);
    const secondElapsed = Date.now() - t1;
    expect(secondElapsed).toBeLessThan(80);
    expect(requestCount).toBe(2);

    // Once Clerk loads and delivers a valid token getter, the latch resets
    mockUseAuth.mockReturnValue({
      getToken: vi.fn().mockResolvedValue("recovered-clerk-jwt"),
      isLoaded: true,
      isSignedIn: true,
    });
    rerender(<AuthTokenBridge />);

    const me = await api.getMe();
    expect(requestCount).toBe(3);
    expect(capturedAuthHeader).toBe("Bearer recovered-clerk-jwt");
    expect(me.user.name).toBe("Recovered User");
  });
});
