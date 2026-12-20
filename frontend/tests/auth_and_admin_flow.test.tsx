import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import LoginPage from "@/app/signin/[[...rest]]/page";
import AdminRolesPage from "@/app/admin/roles/page";

const mockPush = vi.fn();
const mockRefresh = vi.fn();
const mockSignOut = vi.fn().mockResolvedValue(undefined);

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/admin/roles",
}));

vi.mock("@clerk/nextjs", () => ({
  SignIn: () => <div data-testid="clerk-sign-in">Clerk SignIn</div>,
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
        email: "partner@acme.com",
        name: "Alex Partner",
        org_id: "11111111-1111-1111-1111-111111111111",
        role: "Partner",
        priority: 90,
        is_admin: true,
        is_personal_workspace: false,
      },
    }),
    listOrgs: vi.fn().mockResolvedValue({ workspaces: [] }),
    getPendingInvitations: vi.fn().mockResolvedValue({ invitations: [] }),
    listInvitations: vi.fn().mockResolvedValue({ invitations: [] }),
    getOrgRoles: vi.fn().mockResolvedValue({
      roles: [
        { id: 1, role_name: "Partner", priority: 90, is_admin: true, description: "Equity Partner" },
        { id: 2, role_name: "Junior Analyst", priority: 20, is_admin: false, description: "Junior" },
      ],
    }),
    getOrgMembers: vi.fn().mockResolvedValue({
      members: [
        {
          user_id: "00000000-0000-0000-0000-000000000001",
          name: "Alex Partner",
          email: "partner@acme.com",
          role_id: 1,
          role_name: "Partner",
          priority: 90,
          is_admin: true,
        },
      ],
    }),
    updateOrgRole: vi.fn().mockResolvedValue({ id: 2, role_name: "Junior Analyst", priority: 30 }),
    updateMember: vi.fn().mockResolvedValue({ ok: true }),
  },
}));

describe("Clerk Login & Organization RBAC Administration Flow", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders Clerk SignIn component on /signin", async () => {
    render(<LoginPage />);
    expect(screen.getByTestId("clerk-sign-in")).toBeInTheDocument();
  });

  it("renders admin roles & invite dashboard for real organizations", async () => {
    render(<AdminRolesPage />);

    await waitFor(() => {
      expect(screen.getByText(/Organization Roles & Seniority RBAC/i)).toBeInTheDocument();
      expect(screen.getAllByText(/Partner/i).length).toBeGreaterThan(0);
      expect(screen.getAllByText(/Junior Analyst/i).length).toBeGreaterThan(0);
      expect(screen.getByText(/Invite Member/i)).toBeInTheDocument();
    });
  });
});
