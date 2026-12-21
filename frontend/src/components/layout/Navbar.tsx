"use client";

import React, { useEffect, useState, useRef } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useClerk } from "@clerk/nextjs";
import { Logo } from "./Logo";
import { ThemeToggle } from "../theme/ThemeToggle";
import { SettingsModal } from "../settings/SettingsModal";
import { api, getActiveOrgId, setActiveOrgId } from "@/lib/api";
import { AuthUser, OrgInvitation, WorkspaceSummary } from "@/types";
import {
  Upload,
  FileText,
  ShieldAlert,
  BarChart3,
  Activity,
  Settings,
  User,
  Menu,
  X,
  ChevronRight,
  ChevronDown,
  LogOut,
  Award,
  Building2,
  Plus,
  MailCheck,
} from "lucide-react";

interface NavbarProps {
  onOpenUpload?: () => void;
}

export const Navbar: React.FC<NavbarProps> = ({ onOpenUpload }) => {
  const pathname = usePathname();
  const router = useRouter();
  const { signOut } = useClerk();
  const [isBackendHealthy, setIsBackendHealthy] = useState<boolean | null>(null);
  const [isSettingsOpen, setIsSettingsOpen] = useState<boolean>(false);
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState<boolean>(false);
  const [isUserMenuOpen, setIsUserMenuOpen] = useState<boolean>(false);
  const [isWorkspaceMenuOpen, setIsWorkspaceMenuOpen] = useState<boolean>(false);
  const [isCreateOrgOpen, setIsCreateOrgOpen] = useState<boolean>(false);
  const [newOrgName, setNewOrgName] = useState("");
  const [creatingOrg, setCreatingOrg] = useState(false);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [pendingInvites, setPendingInvites] = useState<OrgInvitation[]>([]);
  const userMenuRef = useRef<HTMLDivElement>(null);
  const workspaceMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api
      .getHealth()
      .then(() => setIsBackendHealthy(true))
      .catch(() => setIsBackendHealthy(false));

    if (typeof api.getMe === "function") {
      api
        .getMe()
        .then((res) => {
          setUser(res.user);
          if (res.user?.org_id && !getActiveOrgId()) {
            setActiveOrgId(res.user.org_id);
          }
          if (typeof api.listOrgs === "function") {
            api.listOrgs().then((w) => setWorkspaces(w.workspaces || [])).catch(() => {});
          }
          if (typeof api.getPendingInvitations === "function") {
            api.getPendingInvitations().then((p) => setPendingInvites(p.invitations || [])).catch(() => {});
          }
        })
        .catch(() => {
          setUser(null);
        });
    }
  }, []);

  // Close menus on outside click or route change
  useEffect(() => {
    setIsMobileMenuOpen(false);
    setIsUserMenuOpen(false);
    setIsWorkspaceMenuOpen(false);
  }, [pathname]);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (userMenuRef.current && !userMenuRef.current.contains(event.target as Node)) {
        setIsUserMenuOpen(false);
      }
      if (workspaceMenuRef.current && !workspaceMenuRef.current.contains(event.target as Node)) {
        setIsWorkspaceMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  const handleLogout = async () => {
    setIsUserMenuOpen(false);
    setIsMobileMenuOpen(false);
    setActiveOrgId(null);
    try {
      await signOut({ redirectUrl: "/logout" });
    } catch {
      router.push("/logout");
    }
  };

  const handleSwitchWorkspace = (orgId: string) => {
    setActiveOrgId(orgId);
    setIsWorkspaceMenuOpen(false);
    window.location.reload();
  };

  const handleCreateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newOrgName.trim()) return;
    setCreatingOrg(true);
    try {
      const res = await api.createOrg(newOrgName.trim());
      setActiveOrgId(res.organization.org_id);
      setIsCreateOrgOpen(false);
      setNewOrgName("");
      window.location.reload();
    } catch {
      setCreatingOrg(false);
    }
  };

  const handleAcceptPendingInvite = async (inviteId: string) => {
    try {
      const res = await api.acceptInvitationById(inviteId);
      setActiveOrgId(res.org_id);
      window.location.reload();
    } catch {}
  };

  const isPersonal = Boolean(user?.is_personal_workspace);
  const activeWorkspace = workspaces.find((w) => w.org_id === user?.org_id);

  const navLinks = [
    { href: "/", label: "Dashboard", icon: Activity },
    { href: "/contracts", label: "Contracts", icon: FileText },
    { href: "/policies", label: "Policies", icon: ShieldAlert },
    { href: "/evals", label: "Analytics", icon: BarChart3 },
  ];

  if (!isPersonal && (user?.is_admin || user?.role?.toLowerCase() === "partner")) {
    navLinks.push({ href: "/admin/roles", label: "Admin & Roles", icon: ShieldAlert });
  }

  navLinks.push({ href: "/settings", label: "Settings", icon: Settings });

  return (
    <>
      <header className="h-14 border-b border-border bg-surface flex items-center justify-between px-4 sm:px-6 sticky top-0 z-30 transition-colors duration-150">
        <div className="flex items-center space-x-4 lg:space-x-8">
          {/* Mobile Menu Hamburger Button */}
          <button
            type="button"
            onClick={() => setIsMobileMenuOpen(!isMobileMenuOpen)}
            aria-label={isMobileMenuOpen ? "Close navigation menu" : "Open navigation menu"}
            className="md:hidden p-2 min-w-[44px] min-h-[44px] -ml-2 rounded-lg text-foreground-secondary hover:text-foreground hover:bg-surface-secondary flex items-center justify-center transition-colors"
          >
            {isMobileMenuOpen ? <X className="w-5 h-5" /> : <Menu className="w-5 h-5" />}
          </button>

          <Logo />

          {/* Desktop Navigation Links */}
          <nav className="hidden md:flex items-center space-x-1" aria-label="Main Navigation">
            {navLinks.map(({ href, label, icon: Icon }) => {
              const isActive = Boolean(
                pathname && (pathname === href || (href !== "/" && pathname.startsWith(href)))
              );
              return (
                <Link
                  key={href}
                  href={href}
                  prefetch={true}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 text-xs font-medium rounded-lg transition-colors ${
                    isActive
                      ? "text-foreground bg-surface-secondary border border-border shadow-xs"
                      : "text-foreground-secondary hover:text-foreground hover:bg-surface-hover"
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" />
                  <span>{label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Action Controls */}
        <div className="flex items-center space-x-2 sm:space-x-3">
          {/* Workspace Switcher */}
          {user && (
            <div className="relative hidden md:block" ref={workspaceMenuRef}>
              <button
                type="button"
                onClick={() => setIsWorkspaceMenuOpen(!isWorkspaceMenuOpen)}
                className="flex items-center space-x-1.5 px-2.5 py-1 rounded-lg bg-surface-secondary border border-border hover:border-border-highlight text-xs transition-colors"
                aria-label="Switch workspace"
              >
                <Building2 className="w-3.5 h-3.5 text-foreground-secondary" />
                <span className="max-w-[130px] truncate font-medium text-foreground">
                  {activeWorkspace ? activeWorkspace.name : isPersonal ? "Personal Workspace" : "Workspace"}
                </span>
                {pendingInvites.length > 0 && (
                  <span className="w-2 h-2 rounded-full bg-amber-500" title="Pending organization invitations" />
                )}
                <ChevronDown className="w-3 h-3 text-foreground-muted" />
              </button>

              {isWorkspaceMenuOpen && (
                <div className="absolute right-0 mt-2 w-64 rounded-xl bg-surface border border-border shadow-xl py-1.5 z-50 text-xs">
                  <div className="px-3 py-1.5 text-[10px] font-mono uppercase tracking-wider text-foreground-muted">
                    Workspaces
                  </div>
                  {workspaces.map((w) => (
                    <button
                      key={w.org_id}
                      type="button"
                      onClick={() => handleSwitchWorkspace(w.org_id)}
                      className={`w-full flex items-center justify-between px-3 py-2 text-left hover:bg-surface-secondary transition-colors ${
                        w.org_id === user.org_id ? "bg-surface-secondary/70 font-semibold text-foreground" : "text-foreground-secondary"
                      }`}
                    >
                      <span className="truncate">{w.is_personal ? "Personal Workspace" : w.name}</span>
                      <span className="text-[10px] font-mono text-foreground-muted ml-2">
                        {w.is_personal ? "Solo" : w.role_name}
                      </span>
                    </button>
                  ))}

                  {pendingInvites.length > 0 && (
                    <div className="mt-1 pt-1 border-t border-border">
                      <div className="px-3 py-1 text-[10px] font-mono uppercase tracking-wider text-amber-600 dark:text-amber-400">
                        Pending Invitations
                      </div>
                      {pendingInvites.map((inv) => (
                        <button
                          key={inv.id}
                          type="button"
                          onClick={() => handleAcceptPendingInvite(inv.id)}
                          className="w-full flex items-center justify-between px-3 py-2 text-left hover:bg-amber-500/10 text-foreground transition-colors"
                        >
                          <span className="truncate flex items-center space-x-1.5">
                            <MailCheck className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                            <span>Join {inv.org_name}</span>
                          </span>
                          <span className="text-[10px] font-mono text-amber-600 dark:text-amber-400">Accept</span>
                        </button>
                      ))}
                    </div>
                  )}

                  <div className="mt-1 pt-1 border-t border-border">
                    <button
                      type="button"
                      onClick={() => {
                        setIsWorkspaceMenuOpen(false);
                        setIsCreateOrgOpen(true);
                      }}
                      className="w-full flex items-center space-x-2 px-3 py-2 text-left hover:bg-surface-secondary text-foreground transition-colors"
                    >
                      <Plus className="w-3.5 h-3.5 text-foreground-secondary" />
                      <span>Create Organization</span>
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* User Persona & Seniority Dropdown (Desktop) */}
          {user ? (
            <div className="relative hidden xl:block" ref={userMenuRef}>
              <button
                type="button"
                onClick={() => setIsUserMenuOpen(!isUserMenuOpen)}
                className="flex items-center space-x-2 px-2.5 py-1 rounded-full bg-surface-secondary border border-border hover:border-border-highlight text-xs transition-colors"
                aria-expanded={isUserMenuOpen}
                aria-label="User account menu"
              >
                <div className="w-5 h-5 rounded-full bg-primary/10 text-primary flex items-center justify-center font-bold text-[10px]">
                  {user.name ? user.name[0].toUpperCase() : "U"}
                </div>
                <span className="font-medium text-foreground truncate max-w-[120px]">
                  {user.name ? user.name.split(" ")[0] : "User"}
                </span>
                {!isPersonal && user.role && (
                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface text-amber-600 dark:text-amber-400 border border-border">
                    P{user.priority} • {user.role}
                  </span>
                )}
                <ChevronDown className={`w-3 h-3 text-foreground-muted transition-transform ${isUserMenuOpen ? "rotate-180" : ""}`} />
              </button>

              {isUserMenuOpen && (
                <div className="absolute right-0 mt-2 w-60 rounded-xl bg-surface border border-border shadow-xl py-1.5 z-50 text-xs animate-in fade-in slide-in-from-top-2 duration-150">
                  <div className="px-3.5 py-2.5 border-b border-border">
                    <div className="font-semibold text-foreground truncate">{user.name}</div>
                    <div className="text-[11px] font-mono text-foreground-secondary truncate">{user.email}</div>
                    {!isPersonal ? (
                      <div className="mt-1.5 inline-flex items-center space-x-1 text-[10px] font-mono px-2 py-0.5 rounded bg-amber-500/10 text-amber-600 dark:text-amber-400 border border-amber-500/20">
                        <Award className="w-3 h-3" />
                        <span>Clearance P{user.priority} • {user.role}</span>
                      </div>
                    ) : (
                      <div className="mt-1.5 inline-flex items-center space-x-1 text-[10px] font-mono px-2 py-0.5 rounded bg-surface-secondary text-foreground-secondary border border-border">
                        <span>Personal Workspace</span>
                      </div>
                    )}
                  </div>

                  <div className="py-1">
                    <Link
                      href="/profile"
                      onClick={() => setIsUserMenuOpen(false)}
                      className="flex items-center space-x-2 px-3.5 py-2 hover:bg-surface-secondary text-foreground transition-colors"
                    >
                      <User className="w-3.5 h-3.5 text-foreground-secondary" />
                      <span>{isPersonal ? "Profile & Workspace" : "Executive Profile & Clearance"}</span>
                    </Link>

                    <Link
                      href="/settings"
                      onClick={() => setIsUserMenuOpen(false)}
                      className="flex items-center space-x-2 px-3.5 py-2 hover:bg-surface-secondary text-foreground transition-colors"
                    >
                      <Settings className="w-3.5 h-3.5 text-foreground-secondary" />
                      <span>AI Providers & Credentials</span>
                    </Link>
                  </div>

                  <div className="pt-1 border-t border-border">
                    <button
                      type="button"
                      onClick={handleLogout}
                      className="w-full flex items-center space-x-2 px-3.5 py-2 hover:bg-rose-500/10 text-rose-600 dark:text-rose-400 text-left transition-colors"
                    >
                      <LogOut className="w-3.5 h-3.5" />
                      <span>Log Out Session</span>
                    </button>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <Link
              href="/signin"
              className="hidden xl:flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-surface-secondary border border-border hover:bg-surface-tertiary text-xs font-medium text-foreground transition-colors"
            >
              <User className="w-3.5 h-3.5 text-foreground-secondary" />
              <span>Sign In</span>
            </Link>
          )}

          {/* Backend Status Dot */}
          <div className="hidden sm:flex items-center space-x-1.5 text-xs" title="FastAPI Engine Connectivity">
            <span
              className={`w-2 h-2 rounded-full ${
                isBackendHealthy === null
                  ? "bg-zinc-400 animate-pulse"
                  : isBackendHealthy
                  ? "bg-emerald-500"
                  : "bg-red-500"
              }`}
            />
            <span className="font-mono text-[11px] text-foreground-secondary hidden lg:inline">
              {isBackendHealthy === null ? "Connecting..." : isBackendHealthy ? "Online" : "Offline"}
            </span>
          </div>

          <div className="w-px h-4 bg-border hidden sm:block" />

          {/* Theme Switcher Toggle (Bright / Dark) */}
          <ThemeToggle />

          {/* Upload Contract Button */}
          {onOpenUpload && (
            <button
              onClick={onOpenUpload}
              className="flex items-center space-x-1.5 px-3 py-1.5 min-h-[36px] rounded-lg bg-foreground text-canvas hover:opacity-90 font-medium text-xs transition-opacity shadow-sm"
            >
              <Upload className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Upload Contract</span>
              <span className="sm:hidden">Upload</span>
            </button>
          )}
        </div>
      </header>

      {/* Mobile Sliding Navigation Drawer */}
      {isMobileMenuOpen && (
        <div className="md:hidden fixed inset-0 z-40 flex">
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-black/60 backdrop-blur-xs transition-opacity animate-in fade-in"
            onClick={() => setIsMobileMenuOpen(false)}
            aria-hidden="true"
          />

          {/* Drawer Panel */}
          <div className="relative w-4/5 max-w-xs bg-surface border-r border-border h-full flex flex-col z-50 shadow-2xl p-5 space-y-6 animate-in slide-in-from-left duration-200">
            <div className="flex items-center justify-between pb-3 border-b border-border">
              <Logo size="sm" />
              <button
                type="button"
                onClick={() => setIsMobileMenuOpen(false)}
                aria-label="Close menu"
                className="p-2 -mr-2 rounded-lg text-foreground-secondary hover:text-foreground hover:bg-surface-secondary"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Mobile Nav Links */}
            <nav className="flex-1 space-y-1 overflow-y-auto">
              {navLinks.map(({ href, label, icon: Icon }) => {
                const isActive = Boolean(
                  pathname && (pathname === href || (href !== "/" && pathname.startsWith(href)))
                );
                return (
                  <Link
                    key={href}
                    href={href}
                    onClick={() => setIsMobileMenuOpen(false)}
                    className={`flex items-center justify-between px-3 py-2.5 rounded-lg text-sm font-medium transition-colors ${
                      isActive
                        ? "text-foreground bg-surface-secondary font-semibold"
                        : "text-foreground-secondary hover:text-foreground hover:bg-surface-hover"
                    }`}
                  >
                    <div className="flex items-center space-x-3">
                      <Icon className="w-4 h-4" />
                      <span>{label}</span>
                    </div>
                    <ChevronRight className="w-4 h-4 text-foreground-muted" />
                  </Link>
                );
              })}
            </nav>

            {/* User Profile & Logout Footer */}
            <div className="pt-4 border-t border-border space-y-3">
              {user ? (
                <div className="space-y-2">
                  <Link
                    href="/profile"
                    onClick={() => setIsMobileMenuOpen(false)}
                    className="flex items-center justify-between p-2.5 rounded-lg bg-surface-secondary border border-border hover:border-border-highlight transition-colors"
                  >
                    <div className="flex items-center space-x-2.5 truncate">
                      <div className="w-7 h-7 rounded-full bg-primary/10 text-primary flex items-center justify-center font-bold text-xs shrink-0">
                        {user.name ? user.name[0].toUpperCase() : "U"}
                      </div>
                      <div className="truncate text-left">
                        <div className="text-xs font-semibold text-foreground truncate">{user.name || user.email}</div>
                        <div className="text-[10px] font-mono text-foreground-secondary">
                          {isPersonal ? "Personal Workspace" : `${user.role} • Priority P${user.priority}`}
                        </div>
                      </div>
                    </div>
                    <ChevronRight className="w-4 h-4 text-foreground-muted shrink-0" />
                  </Link>

                  <button
                    type="button"
                    onClick={handleLogout}
                    className="w-full flex items-center justify-center space-x-2 py-2 px-3 rounded-lg border border-border hover:border-rose-500/30 hover:bg-rose-500/10 text-foreground-secondary hover:text-rose-600 text-xs font-medium transition-colors"
                  >
                    <LogOut className="w-3.5 h-3.5" />
                    <span>Log Out Session</span>
                  </button>
                </div>
              ) : (
                <Link
                  href="/signin"
                  onClick={() => setIsMobileMenuOpen(false)}
                  className="w-full py-2 px-3 rounded-lg bg-foreground text-canvas font-medium text-xs flex items-center justify-center space-x-2 shadow-xs"
                >
                  <User className="w-3.5 h-3.5" />
                  <span>Sign In / Register</span>
                </Link>
              )}

              <div className="flex items-center justify-between pt-1">
                <span className="text-xs text-foreground-secondary font-medium">Theme Mode</span>
                <ThemeToggle showLabel={true} />
              </div>
            </div>
          </div>
        </div>
      )}

      <SettingsModal isOpen={isSettingsOpen} onClose={() => setIsSettingsOpen(false)} />

      {isCreateOrgOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="w-full max-w-sm rounded-xl bg-surface border border-border p-5 shadow-2xl space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-foreground">Create Organization</h3>
              <button
                type="button"
                onClick={() => setIsCreateOrgOpen(false)}
                className="text-foreground-secondary hover:text-foreground"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleCreateOrg} className="space-y-3">
              <input
                type="text"
                required
                value={newOrgName}
                onChange={(e) => setNewOrgName(e.target.value)}
                placeholder="Organization name (e.g. Acme Legal)"
                className="w-full rounded-lg border border-border bg-surface-secondary px-3 py-2 text-xs text-foreground"
              />
              <button
                type="submit"
                disabled={creatingOrg}
                className="w-full py-2 px-4 rounded-lg bg-foreground text-canvas text-xs font-medium disabled:opacity-50"
              >
                {creatingOrg ? "Creating..." : "Create Organization"}
              </button>
            </form>
          </div>
        </div>
      )}
    </>
  );
};
