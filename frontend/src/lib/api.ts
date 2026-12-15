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
  AuthResponse,
  OrgRole,
  OrgMember,
  AccessGrant,
  UserProfile,
  UserSessionItem,
  ProfileUpdateRequest,
} from "@/types";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function getAuthHeader(): Record<string, string> {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("docusage_token");
    if (token) {
      return { Authorization: `Bearer ${token}` };
    }
  }
  return {};
}

let refreshPromise: Promise<string | null> | null = null;

function clearAuthStorage(): void {
  if (typeof window !== "undefined") {
    localStorage.removeItem("docusage_token");
    localStorage.removeItem("docusage_refresh_token");
    localStorage.removeItem("docusage_user");
  }
}

async function tryRefreshAccessToken(): Promise<string | null> {
  if (typeof window === "undefined") return null;
  const refreshToken = localStorage.getItem("docusage_refresh_token");
  if (!refreshToken) {
    clearAuthStorage();
    return null;
  }

  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const res = await fetch(`${API_BASE}/auth/refresh`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
        if (!res.ok) {
          clearAuthStorage();
          return null;
        }
        const data: AuthResponse = await res.json();
        if (!data.access_token) {
          clearAuthStorage();
          return null;
        }
        localStorage.setItem("docusage_token", data.access_token);
        if (data.refresh_token) {
          localStorage.setItem("docusage_refresh_token", data.refresh_token);
        }
        if (data.user) {
          localStorage.setItem("docusage_user", JSON.stringify(data.user));
        }
        return data.access_token;
      } catch {
        clearAuthStorage();
        return null;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

async function parseErrorDetail(response: Response): Promise<string> {
  let errorDetail = response.statusText || "Request failed";
  try {
    const errObj = await response.json();
    errorDetail = errObj.detail || errorDetail;
  } catch {}
  return errorDetail;
}

async function fetchJson<T>(
  path: string,
  options?: RequestInit,
  _retried = false
): Promise<T> {
  const url = `${API_BASE}${path}`;
  const response = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...getAuthHeader(),
      ...(options?.headers || {}),
    },
  });

  if (
    response.status === 401 &&
    !_retried &&
    !path.startsWith("/auth/refresh") &&
    !path.startsWith("/auth/otp/") &&
    !path.startsWith("/auth/logout")
  ) {
    const newToken = await tryRefreshAccessToken();
    if (newToken) {
      return fetchJson<T>(path, options, true);
    }
  }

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
    return fetchJson("/health");
  },

  // Authentication
  async requestOtp(email: string, purpose = "login"): Promise<{ message: string; dev_otp?: string }> {
    return fetchJson("/auth/otp/request", {
      method: "POST",
      body: JSON.stringify({ email, purpose }),
    });
  },

  async verifyOtp(
    email: string,
    code: string,
    extra?: { name?: string; title?: string; department?: string }
  ): Promise<AuthResponse> {
    const res = await fetchJson<AuthResponse>("/auth/otp/verify", {
      method: "POST",
      body: JSON.stringify({ email, code, ...(extra || {}) }),
    });
    if (typeof window !== "undefined" && res.access_token) {
      localStorage.setItem("docusage_token", res.access_token);
      localStorage.setItem("docusage_refresh_token", res.refresh_token);
      localStorage.setItem("docusage_user", JSON.stringify(res.user));
    }
    return res;
  },

  async refreshToken(refreshToken: string): Promise<AuthResponse> {
    const res = await fetchJson<AuthResponse>("/auth/refresh", {
      method: "POST",
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (typeof window !== "undefined" && res.access_token) {
      localStorage.setItem("docusage_token", res.access_token);
      localStorage.setItem("docusage_refresh_token", res.refresh_token);
      localStorage.setItem("docusage_user", JSON.stringify(res.user));
    }
    return res;
  },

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
    if (typeof window !== "undefined" && res.profile) {
      const currentUser = localStorage.getItem("docusage_user");
      if (currentUser) {
        try {
          const parsed = JSON.parse(currentUser);
          parsed.name = res.profile.name;
          localStorage.setItem("docusage_user", JSON.stringify(parsed));
        } catch {}
      }
    }
    return res.profile;
  },

  async getSessions(): Promise<UserSessionItem[]> {
    const res = await fetchJson<{ sessions: UserSessionItem[] }>("/auth/sessions");
    return res.sessions || [];
  },

  async revokeSession(sessionId: string): Promise<void> {
    await fetchJson("/auth/sessions/revoke", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId }),
    });
  },

  async revokeAllSessions(): Promise<void> {
    await fetchJson("/auth/sessions/revoke-all", {
      method: "POST",
    });
  },

  async logout(): Promise<void> {
    const refreshToken = typeof window !== "undefined" ? localStorage.getItem("docusage_refresh_token") : null;
    try {
      if (refreshToken) {
        await fetchJson("/auth/logout", {
          method: "POST",
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
      }
    } catch {
      // Graceful local cleanup if API is unreachable
    } finally {
      if (typeof window !== "undefined") {
        localStorage.removeItem("docusage_token");
        localStorage.removeItem("docusage_refresh_token");
        localStorage.removeItem("docusage_user");
      }
    }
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
    const response = await fetch(`${API_BASE}/contracts/upload`, {
      method: "POST",
      headers: {
        ...getAuthHeader(),
      },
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
    const res = await fetch(`${API_BASE}/contracts/${contractId}/export?policy_id=${policyId}&format=pdf`, {
      headers: getAuthHeader(),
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
