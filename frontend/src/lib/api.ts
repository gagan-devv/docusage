import {
  Contract,
  ContractClause,
  Policy,
  PolicyRule,
  EvalItem,
  AnalysisSession,
  ModelProvider,
  UserSetting,
  OllamaModelTag,
  AuthUser,
  OrgRole,
  OrgMember,
  AccessGrant,
  UserProfile,
  ProfileUpdateRequest,
  WorkspaceSummary,
  OrgInvitation,
} from "@/types";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const ACTIVE_ORG_STORAGE_KEY = "docusage_active_org_id";

type TokenGetter = () => Promise<string | null>;
let authTokenGetter: TokenGetter | null = null;

const AUTH_READY_TIMEOUT_MS =
  typeof process !== "undefined" && process.env.NODE_ENV === "test" ? 150 : 4000;

let authReadyResolved = false;
let authUnavailable = false;
let resolveAuthReady: (() => void) | null = null;
let authReadyPromise: Promise<void> = createAuthReadyPromise();

function createAuthReadyPromise(): Promise<void> {
  authReadyResolved = false;
  return new Promise<void>((resolve) => {
    resolveAuthReady = () => {
      authReadyResolved = true;
      resolve();
    };
  });
}

export function resetAuthTokenReadiness(): void {
  authTokenGetter = null;
  if (authUnavailable) {
    return;
  }
  if (authReadyResolved) {
    authReadyPromise = createAuthReadyPromise();
  }
}

export function setAuthTokenGetter(getter: TokenGetter | null): void {
  authTokenGetter = getter;
  if (getter) {
    authUnavailable = false;
    resolveAuthReady?.();
  } else {
    authUnavailable = false;
    resetAuthTokenReadiness();
  }
}

async function waitForAuthReady(): Promise<void> {
  if (typeof window === "undefined" || authReadyResolved || authUnavailable) {
    return;
  }
  let timerId: ReturnType<typeof setTimeout> | undefined;
  try {
    await Promise.race([
      authReadyPromise,
      new Promise<void>((resolve) => {
        timerId = setTimeout(() => {
          authUnavailable = true;
          resolveAuthReady?.();
          resolve();
        }, AUTH_READY_TIMEOUT_MS);
      }),
    ]);
  } finally {
    if (timerId !== undefined) {
      clearTimeout(timerId);
    }
  }
}

export function getActiveOrgId(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(ACTIVE_ORG_STORAGE_KEY);
}

export function setActiveOrgId(orgId: string | null): void {
  if (typeof window === "undefined") return;
  if (orgId && orgId.trim()) {
    localStorage.setItem(ACTIVE_ORG_STORAGE_KEY, orgId.trim());
  } else {
    localStorage.removeItem(ACTIVE_ORG_STORAGE_KEY);
  }
}

async function getRequestHeaders(): Promise<Record<string, string>> {
  await waitForAuthReady();
  const headers: Record<string, string> = {};
  if (authTokenGetter) {
    try {
      const token = await authTokenGetter();
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
    } catch {
      // Fail closed on backend when token cannot be acquired
    }
  }
  const activeOrgId = getActiveOrgId();
  if (activeOrgId) {
    headers["X-Org-Id"] = activeOrgId;
  }
  return headers;
}

async function parseErrorDetail(response: Response): Promise<string> {
  let errorDetail = response.statusText || "Request failed";
  try {
    const errObj = await response.json();
    errorDetail = errObj.detail || errorDetail;
  } catch {}
  return errorDetail;
}

interface FetchJsonOptions extends RequestInit {
  /** Bypass Clerk auth readiness and Authorization/X-Org-Id headers for public endpoints. */
  skipAuth?: boolean;
}

async function fetchJson<T>(path: string, options?: FetchJsonOptions): Promise<T> {
  const { skipAuth, ...fetchOptions } = options ?? {};
  const url = `${API_BASE}${path}`;
  const authHeaders = skipAuth ? {} : await getRequestHeaders();
  const response = await fetch(url, {
    ...fetchOptions,
    headers: {
      "Content-Type": "application/json",
      ...authHeaders,
      ...(fetchOptions.headers || {}),
    },
  });

  if (!response.ok) {
    const errorDetail = await parseErrorDetail(response);
    throw new Error(`API Error [${response.status}]: ${errorDetail}`);
  }

  if (response.status === 204) {
    return null as T;
  }
  return response.json();
}

export const api = {
  // System Health
  async getHealth(): Promise<{ status: string; service: string }> {
    return fetchJson("/health", { skipAuth: true });
  },

  // Authentication & Profile
  async getMe(): Promise<{ user: AuthUser }> {
    return fetchJson("/auth/me");
  },

  async getProfile(): Promise<UserProfile> {
    const res = await fetchJson<{ profile: UserProfile }>("/auth/profile");
    return res.profile;
  },

  async updateProfile(payload: ProfileUpdateRequest): Promise<UserProfile> {
    const res = await fetchJson<{ profile: UserProfile }>("/auth/profile", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    return res.profile;
  },

  // Workspaces & Organizations
  async listOrgs(): Promise<{ workspaces: WorkspaceSummary[] }> {
    return fetchJson("/orgs");
  },

  async createOrg(name: string, slug?: string): Promise<{ organization: WorkspaceSummary }> {
    return fetchJson("/orgs", {
      method: "POST",
      body: JSON.stringify({ name, slug }),
    });
  },

  async listInvitations(): Promise<{ invitations: OrgInvitation[] }> {
    return fetchJson("/admin/org/invitations");
  },

  async createInvitation(
    email: string,
    roleId: number,
    customPriorityOverride?: number | null
  ): Promise<{ invitation: OrgInvitation }> {
    return fetchJson("/admin/org/invitations", {
      method: "POST",
      body: JSON.stringify({
        email,
        role_id: roleId,
        custom_priority_override: customPriorityOverride ?? null,
      }),
    });
  },

  async revokeInvitation(inviteId: string): Promise<void> {
    await fetchJson(`/admin/org/invitations/${inviteId}`, { method: "DELETE" });
  },

  async getPendingInvitations(): Promise<{ invitations: OrgInvitation[] }> {
    return fetchJson("/invitations/pending");
  },

  async previewInvitation(token: string): Promise<{ invitation: OrgInvitation }> {
    return fetchJson(`/invitations/${encodeURIComponent(token)}`, { skipAuth: true });
  },

  async acceptInvitationByToken(token: string): Promise<{ org_id: string; org_name: string; role_name: string }> {
    return fetchJson(`/invitations/${encodeURIComponent(token)}/accept`, { method: "POST" });
  },

  async acceptInvitationById(inviteId: string): Promise<{ org_id: string; org_name: string; role_name: string }> {
    return fetchJson(`/invitations/id/${encodeURIComponent(inviteId)}/accept`, { method: "POST" });
  },

  // Contracts
  async listContracts(skip = 0, limit = 50): Promise<Contract[]> {
    return fetchJson(`/contracts/?skip=${skip}&limit=${limit}`);
  },

  async getContract(id: string | number): Promise<Contract> {
    return fetchJson(`/contracts/${id}`);
  },

  async getContractClauses(id: string | number): Promise<ContractClause[]> {
    return fetchJson(`/contracts/${id}/clauses`);
  },

  async uploadContract(file: File): Promise<Contract> {
    const formData = new FormData();
    formData.append("file", file);
    const authHeaders = await getRequestHeaders();
    const response = await fetch(`${API_BASE}/contracts/upload`, {
      method: "POST",
      headers: authHeaders,
      body: formData,
    });
    if (!response.ok) {
      const detail = await parseErrorDetail(response);
      throw new Error(`API Error [${response.status}]: ${detail}`);
    }
    return response.json();
  },

  async deleteContract(id: string | number): Promise<void> {
    return fetchJson(`/contracts/${id}`, { method: "DELETE" });
  },

  async retryIngestion(id: string | number): Promise<Contract> {
    return fetchJson(`/contracts/${id}/retry-ingestion`, { method: "POST" });
  },

  async getTaskStatus(taskId: string): Promise<{ task_id: string; status: string; ready: boolean }> {
    return fetchJson(`/contracts/tasks/${taskId}`);
  },

  // Policies
  async listPolicies(skip = 0, limit = 50): Promise<Policy[]> {
    return fetchJson(`/policies/?skip=${skip}&limit=${limit}`);
  },

  async getPolicies(skip = 0, limit = 50): Promise<Policy[]> {
    return this.listPolicies(skip, limit);
  },

  async getPolicy(id: number): Promise<Policy> {
    return fetchJson(`/policies/${id}`);
  },

  async createPolicy(data: { name: string; rules: PolicyRule[] }): Promise<Policy> {
    return fetchJson("/policies/", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async deletePolicy(id: number): Promise<void> {
    return fetchJson(`/policies/${id}`, { method: "DELETE" });
  },

  // LangGraph AI Analysis & HITL
  async startAnalysis(contractId: string | number, policyId: number, threadId?: string): Promise<AnalysisSession> {
    const path = `/contracts/${contractId}/graph/start/${policyId}${threadId ? `?thread_id=${threadId}` : ""}`;
    return fetchJson(path, { method: "POST" });
  },

  async getAnalysisState(threadId: string): Promise<AnalysisSession> {
    return fetchJson(`/contracts/graph/${threadId}`);
  },

  async submitReview(
    threadId: string,
    action: "approve" | "reject" | "revise",
    feedback?: string
  ): Promise<AnalysisSession> {
    return fetchJson(`/contracts/graph/${threadId}/review`, {
      method: "POST",
      body: JSON.stringify({ action, feedback }),
    });
  },

  // Evals
  async getContractEvals(contractId: string | number): Promise<EvalItem[]> {
    return fetchJson(`/contracts/${contractId}/evals`);
  },

  // Settings & Model Providers
  async getProviders(): Promise<{ providers: ModelProvider[] }> {
    return fetchJson("/settings/providers");
  },

  async getOllamaModels(baseUrl?: string): Promise<{ base_url: string; connected: boolean; models: OllamaModelTag[] }> {
    return fetchJson(`/settings/ollama/models${baseUrl ? `?url=${encodeURIComponent(baseUrl)}` : ""}`);
  },

  async getSettings(): Promise<UserSetting> {
    return fetchJson("/settings/");
  },

  async saveSettings(data: {
    provider: string;
    selected_llm: string;
    selected_embedding: string;
    api_key?: string;
    ollama_base_url?: string;
  }): Promise<UserSetting> {
    return fetchJson("/settings/", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  async deleteSettings(): Promise<void> {
    return fetchJson("/settings/", {
      method: "DELETE",
    });
  },

  // Organization Administration & RBAC
  async getOrgRoles(): Promise<{ roles: OrgRole[] }> {
    return fetchJson("/admin/org/roles");
  },

  async updateOrgRole(roleId: number, priority: number, description?: string): Promise<OrgRole> {
    return fetchJson(`/admin/org/roles/${roleId}`, {
      method: "PUT",
      body: JSON.stringify({ priority, description }),
    });
  },

  async getOrgMembers(): Promise<{ members: OrgMember[] }> {
    return fetchJson("/admin/org/members");
  },

  async updateMember(userId: string, roleId: number, customPriorityOverride?: number | null): Promise<any> {
    return fetchJson(`/admin/org/members/${userId}`, {
      method: "PUT",
      body: JSON.stringify({ role_id: roleId, custom_priority_override: customPriorityOverride }),
    });
  },

  // Explicit Contract Access Grants
  async getContractGrants(contractId: string): Promise<{ grants: AccessGrant[] }> {
    return fetchJson(`/admin/contracts/${contractId}/grants`);
  },

  async grantContractAccess(
    contractId: string,
    targetUserId: string,
    permissionLevel: string = "view",
    expiresAt?: string
  ): Promise<AccessGrant> {
    return fetchJson(`/admin/contracts/${contractId}/grants`, {
      method: "POST",
      body: JSON.stringify({
        target_user_id: targetUserId,
        permission_level: permissionLevel,
        expires_at: expiresAt,
      }),
    });
  },

  async revokeContractAccess(contractId: string, targetUserId: string): Promise<void> {
    return fetchJson(`/admin/contracts/${contractId}/grants/${targetUserId}`, {
      method: "DELETE",
    });
  },

  // Audit Export Methods
  async downloadExportPdf(contractId: string, policyId: number = 1): Promise<Blob> {
    const authHeaders = await getRequestHeaders();
    const res = await fetch(`${API_BASE}/contracts/${contractId}/export?policy_id=${policyId}&format=pdf`, {
      headers: authHeaders,
    });
    if (!res.ok) {
      const detail = await parseErrorDetail(res);
      throw new Error(`API Error [${res.status}]: ${detail}`);
    }
    return res.blob();
  },

  async getAuditJson(contractId: string, policyId: number = 1): Promise<any> {
    return fetchJson(`/contracts/${contractId}/export?policy_id=${policyId}&format=json`);
  },
};
