import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import ProfilePage from "@/app/profile/page";
import LogoutPage from "@/app/logout/page";
import { Navbar } from "@/components/layout/Navbar";
import { api } from "@/lib/api";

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

vi.mock("@/lib/api", () => ({
  getActiveOrgId: vi.fn(() => "11111111-1111-1111-1111-111111111111"),
  setActiveOrgId: vi.fn(),
  api: {
    getHealth: vi.fn().mockResolvedValue({ status: "healthy", service: "docusage" }),
    getMe: vi.fn().mockResolvedValue({
      user: {
        id: "00000000-0000-0000-0000-000000000001",
        email: "owner@example.com",
        name: "Jane Owner",
        org_id: "11111111-1111-1111-1111-111111111111",
        role: "Owner",
        priority: 100,
        is_admin: true,
        is_personal_workspace: true,
      },
    }),
    listOrgs: vi.fn().mockResolvedValue({
      workspaces: [
        {
          org_id: "11111111-1111-1111-1111-111111111111",
          name: "Jane Owner's Workspace",
          slug: "personal-1",
          is_personal: true,
          role_name: "Owner",
          priority: 100,
          is_admin: true,
        },
      ],
    }),
    getPendingInvitations: vi.fn().mockResolvedValue({ invitations: [] }),
    getProfile: vi.fn().mockResolvedValue({
      id: "00000000-0000-0000-0000-000000000001",
      email: "owner@example.com",
      name: "Jane Owner",
      title: "Counsel",
      department: "Legal",
      phone: "+1 (212) 555-0198",
      bio: "Commercial contract counsel.",
      jurisdictions: ["New York"],
      timezone: "America/New_York (EST)",
      org_id: "11111111-1111-1111-1111-111111111111",
      org_name: "Jane Owner's Workspace",
      role_name: "Owner",
      priority: 100,
      is_admin: true,
      is_personal_workspace: true,
      preferences: {
        risk_tolerance: "conservative",
        alert_high_risk: true,
        alert_delegation: true,
        weekly_digest: true,
      },
    }),
    updateProfile: vi.fn().mockImplementation((payload) =>
      Promise.resolve({
        id: "00000000-0000-0000-0000-000000000001",
        email: "owner@example.com",
        name: payload.name || "Jane Owner",
        title: payload.title || "Counsel",
        department: payload.department || "Legal",
        phone: payload.phone || "",
        bio: payload.bio || "",
        jurisdictions: payload.jurisdictions || [],
        timezone: payload.timezone || "UTC",
        org_id: "11111111-1111-1111-1111-111111111111",
        org_name: "Jane Owner's Workspace",
        role_name: "Owner",
        priority: 100,
        is_admin: true,
        is_personal_workspace: true,
        preferences: payload.preferences || {},
      })
    ),
  },
}));

describe("Clerk Profile, Solo Workspace & Logout Workflows", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("hides Admin & Roles and seniority badges for a solo user in personal workspace, and signs out via Clerk", async () => {
    render(<Navbar />);

    await waitFor(() => {
      expect(screen.getByText("Jane Owner's Workspace")).toBeInTheDocument();
    });

    expect(screen.queryByText(/Admin & Roles/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/P100 • Owner/i)).not.toBeInTheDocument();

    const accountBtn = screen.getByRole("button", { name: /User account menu/i });
    fireEvent.click(accountBtn);

    const logoutBtn = screen.getByText(/Log Out Session/i);
    fireEvent.click(logoutBtn);

    await waitFor(() => {
      expect(mockSignOut).toHaveBeenCalledWith({ redirectUrl: "/logout" });
    });
  });

  it("renders solo Account & Workspace profile and updates profile fields", async () => {
    render(<ProfilePage />);

    await waitFor(() => {
      expect(screen.getAllByText(/Account & Workspace/i).length).toBeGreaterThan(0);
    });

    const saveBtn = await screen.findByRole("button", { name: /Save General Info/i });
    expect(screen.queryByText(/Security & Sessions/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Organization & Seniority/i)).not.toBeInTheDocument();
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(api.updateProfile).toHaveBeenCalled();
    });
  });

  it("calls Clerk signOut on LogoutPage mount", async () => {
    render(<LogoutPage />);

    await waitFor(() => {
      expect(mockSignOut).toHaveBeenCalled();
      expect(screen.getByText(/Session Terminated Securely/i)).toBeInTheDocument();
    });
  });
});
