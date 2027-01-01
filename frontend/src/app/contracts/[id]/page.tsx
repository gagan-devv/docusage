"use client";

import React, { useState, useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import { Navbar } from "@/components/layout/Navbar";
import { DocumentViewer } from "@/components/reviewer/DocumentViewer";
import { PolicyInspector } from "@/components/reviewer/PolicyInspector";
import { DecisionDock } from "@/components/reviewer/DecisionDock";
import { api } from "@/lib/api";
import { Contract, Policy, GraphState, AnalysisSession, ContractClause, ClauseHighlight, UserSetting } from "@/types";
import { ArrowLeft, UserPlus, ShieldCheck, Download, FileText, FileCode, RotateCw } from "lucide-react";
import Link from "next/link";
import { AccessGrantModal } from "@/components/contracts/AccessGrantModal";
import { IngestionStatusBadge } from "@/components/contracts/ContractTable";

type ReviewerViewTab = "document" | "inspector";

const EXPORT_READY_STATUSES = new Set([
  "APPROVED_BY_LEGAL",
  "REJECTED_BY_LEGAL",
  "AUTO_COMPLETED",
  "PAUSED_AT_HUMAN_REVIEW",
  "AWAITING_HUMAN_DECISION",
]);

function normalizeSessionState(session: AnalysisSession): GraphState {
  const state = session.state;
  return {
    ...state,
    status: state?.status || session.status || "INITIALIZING",
    failure_reason: state?.failure_reason ?? session.failure_reason ?? null,
    error_code: state?.error_code ?? session.error_code ?? null,
    awaiting_human_decision:
      session.awaiting_human_decision ?? state?.awaiting_human_decision ?? false,
  };
}

function isSessionAwaitingHumanDecision(state: GraphState): boolean {
  if (state.status === "FAILED" || Boolean(state.failure_reason || state.error)) {
    return false;
  }
  if (
    state.status === "APPROVED_BY_LEGAL" ||
    state.status === "REJECTED_BY_LEGAL" ||
    state.status === "AUTO_COMPLETED"
  ) {
    return false;
  }
  return Boolean(state.awaiting_human_decision);
}

function pruneStaleThreadKeys(contractId: string, validPolicies: Policy[]) {
  if (typeof window === "undefined" || !contractId) return;
  const prefix = `docusage_thread_${contractId}_pol`;
  const validIds = new Set(validPolicies.map((p) => p.id));
  const keysToRemove: string[] = [];
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    if (key && key.startsWith(prefix)) {
      const polIdStr = key.slice(prefix.length);
      const polId = Number(polIdStr);
      if (!Number.isFinite(polId) || !validIds.has(polId)) {
        keysToRemove.push(key);
      }
    }
  }
  keysToRemove.forEach((k) => localStorage.removeItem(k));
}

export default function ContractReviewPage() {
  const params = useParams();
  const router = useRouter();
  const rawId = params?.id;
  const contractId = Array.isArray(rawId) ? rawId[0] : (rawId as string) || "";

  const [contract, setContract] = useState<Contract | null>(null);
  const [contractError, setContractError] = useState<string | null>(null);
  const [clauses, setClauses] = useState<ContractClause[]>([]);
  const [policies, setPolicies] = useState<Policy[]>([]);
  const [policiesLoaded, setPoliciesLoaded] = useState(false);
  const [selectedPolicyId, setSelectedPolicyId] = useState<number | null>(null);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [graphState, setGraphState] = useState<GraphState | null>(null);
  const [awaitingHumanDecision, setAwaitingHumanDecision] = useState<boolean>(false);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [selectedClauseId, setSelectedClauseId] = useState<string | null>(null);
  const [activeCitationQuote, setActiveCitationQuote] = useState<string | null>(null);
  const [notice, setNotice] = useState<{
    msg: string;
    type: "success" | "error" | "info";
    source?: "policy" | "contract" | "graph" | "action";
  } | null>(null);
  const [isGrantModalOpen, setIsGrantModalOpen] = useState(false);
  const [mobileTab, setMobileTab] = useState<ReviewerViewTab>("document");
  const [retryingIngestion, setRetryingIngestion] = useState(false);

  const isIngestionComplete = contract?.ingestion_status?.toLowerCase() === "completed";
  const hasExportableAuditResult =
    Boolean(graphState) &&
    !graphState?.failure_reason &&
    !graphState?.error &&
    (EXPORT_READY_STATUSES.has(graphState!.status) || awaitingHumanDecision);
  const isExportDisabled =
    selectedPolicyId === null || !isIngestionComplete || !hasExportableAuditResult;
  const exportDisabledReason =
    selectedPolicyId === null
      ? "Select a policy to export audit results"
      : !isIngestionComplete
      ? `Export unavailable while contract ingestion is ${contract?.ingestion_status || "in progress"}`
      : "Export available once the compliance audit has completed or is awaiting review";

  const handleExportPdf = async () => {
    if (isExportDisabled || selectedPolicyId === null) return;
    try {
      setNotice({ msg: "Generating PDF Compliance Certificate...", type: "info" });
      const blob = await api.downloadExportPdf(contractId, selectedPolicyId);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Docusage_Audit_${contract?.name || contractId}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
      setNotice({ msg: "PDF Compliance Certificate downloaded!", type: "success" });
    } catch (err: any) {
      setNotice({ msg: err?.message || "Failed to export PDF", type: "error" });
    }
  };

  const handleExportJson = async () => {
    if (isExportDisabled || selectedPolicyId === null) return;
    try {
      const data = await api.getAuditJson(contractId, selectedPolicyId);
      const jsonStr = JSON.stringify(data, null, 2);
      const blob = new Blob([jsonStr], { type: "application/json" });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Docusage_Audit_${contract?.name || contractId}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
      setNotice({ msg: "JSON Audit Payload downloaded!", type: "success" });
    } catch (err: any) {
      setNotice({ msg: err?.message || "Failed to export JSON", type: "error" });
    }
  };

  const [isPersonalWorkspace, setIsPersonalWorkspace] = useState(false);
  const [activeSetting, setActiveSetting] = useState<UserSetting | null>(null);
  const [settingsLoaded, setSettingsLoaded] = useState(false);

  // Load policies, provider settings, and workspace mode
  useEffect(() => {
    setPoliciesLoaded(false);
    api
      .getMe()
      .then((res) => setIsPersonalWorkspace(Boolean(res.user?.is_personal_workspace)))
      .catch(() => {});
    api
      .getSettings()
      .then((setting) => setActiveSetting(setting))
      .catch(() => setActiveSetting(null))
      .finally(() => setSettingsLoaded(true));
    api
      .listPolicies()
      .then((pols: Policy[]) => {
        const list = Array.isArray(pols) ? pols : [];
        pruneStaleThreadKeys(contractId, list);
        if (list.length > 0) {
          setPolicies(list);
          setSelectedPolicyId((prev) =>
            prev !== null && list.some((p) => p.id === prev) ? prev : list[0].id
          );
          setNotice((prev) => (prev?.type === "error" && prev.source === "policy" ? null : prev));
        } else {
          setPolicies([]);
          setSelectedPolicyId(null);
          setGraphState(null);
          setAwaitingHumanDecision(false);
        }
      })
      .catch(() => {
        setPolicies([]);
        setSelectedPolicyId(null);
        setGraphState(null);
        setAwaitingHumanDecision(false);
      })
      .finally(() => {
        setPoliciesLoaded(true);
      });
  }, [contractId]);

  useEffect(() => {
    if (!contractId) return;
    setContractError(null);

    // 1. Load contract details
    api
      .getContract(contractId)
      .then((c) => {
        if (c && c.id) {
          setContract(c);
          setContractError(null);
          setNotice((prev) => (prev?.type === "error" && prev.source === "contract" ? null : prev));
        } else {
          setContract(null);
          setContractError("Contract not found.");
        }
      })
      .catch((err) => {
        setContract(null);
        setContractError(err?.message || "Failed to load contract.");
      });

    // 2. Load actual extracted document chunks
    api
      .getContractClauses(contractId)
      .then((cls) => setClauses(cls || []))
      .catch(() => setClauses([]));
  }, [contractId]);

  const isProviderNotConfigured =
    Boolean(
      activeSetting &&
        (activeSetting.missing_credentials || activeSetting.is_configured === false)
    ) || graphState?.error_code === "PROVIDER_NOT_CONFIGURED";

  const providerBlockedReason =
    activeSetting?.status_reason ||
    graphState?.failure_reason ||
    "No LLM provider credentials configured. Configure a provider in Settings to run an audit.";

  const contractIngestionStatus = contract?.ingestion_status?.toLowerCase();
  useEffect(() => {
    if (!contractId || (contractIngestionStatus !== "queued" && contractIngestionStatus !== "processing")) {
      return;
    }
    const timer = setInterval(async () => {
      try {
        const refreshed = await api.getContract(contractId);
        if (refreshed && refreshed.id) {
          setContract(refreshed);
          if (refreshed.ingestion_status === "completed") {
            const cls = await api.getContractClauses(contractId).catch(() => []);
            setClauses(cls || []);
          }
        }
      } catch {
        // Keep polling on transient errors
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [contractId, contractIngestionStatus]);

  const handleRetryIngestion = async () => {
    if (!contract) return;
    setRetryingIngestion(true);
    setNotice(null);
    try {
      const updated = await api.retryIngestion(contract.id);
      setContract(updated);
      setNotice({ msg: "Ingestion re-queued. Processing contract...", type: "info" });
    } catch (err: any) {
      setNotice({ msg: err?.message || "Failed to retry ingestion.", type: "error" });
    } finally {
      setRetryingIngestion(false);
    }
  };

  // 3. Start or resume LangGraph review session with selected policy
  useEffect(() => {
    if (!contractId || !contract || !policiesLoaded || selectedPolicyId === null || !settingsLoaded) return;
    if (!policies.some((p) => p.id === selectedPolicyId)) return;

    const storageKey = `docusage_thread_${contractId}_pol${selectedPolicyId}`;
    const defaultThreadId = `contract-${contractId}-pol${selectedPolicyId}-session`;
    const rawSavedThreadId =
      typeof window !== "undefined" ? localStorage.getItem(storageKey) : null;
    const polMatch = rawSavedThreadId?.match(/-pol(\d+)-/);
    const isValidSaved =
      Boolean(rawSavedThreadId?.trim()) &&
      (!polMatch || Number(polMatch[1]) === selectedPolicyId);
    if (rawSavedThreadId && !isValidSaved && typeof window !== "undefined") {
      localStorage.removeItem(storageKey);
    }
    const savedThreadId = isValidSaved ? rawSavedThreadId : null;
    const lookupThreadId = savedThreadId || defaultThreadId;
    setThreadId(lookupThreadId);

    let cancelled = false;
    (async () => {
      try {
        const existing = await api.getAnalysisState(lookupThreadId);
        const statePolicyId = existing?.state?.policy_id;
        if (statePolicyId !== undefined && statePolicyId !== selectedPolicyId) {
          if (typeof window !== "undefined") {
            localStorage.removeItem(storageKey);
          }
        } else if (!cancelled) {
          const normalized = normalizeSessionState(existing);
          setGraphState(normalized);
          setAwaitingHumanDecision(isSessionAwaitingHumanDecision(normalized));
          setThreadId(existing.thread_id);
          setNotice((prev) => (prev?.type === "error" ? null : prev));
          return;
        }
      } catch {
        // No existing thread yet; clear stale saved thread id if any and start fresh
        if (savedThreadId && typeof window !== "undefined") {
          localStorage.removeItem(storageKey);
        }
      }

      if (cancelled) return;
      setThreadId(defaultThreadId);

      if (
        activeSetting &&
        (activeSetting.missing_credentials || activeSetting.is_configured === false)
      ) {
        setAwaitingHumanDecision(false);
        return;
      }

      try {
        const res = await api.startAnalysis(contractId, selectedPolicyId, defaultThreadId);
        if (!cancelled) {
          const normalized = normalizeSessionState(res);
          setGraphState(normalized);
          setAwaitingHumanDecision(isSessionAwaitingHumanDecision(normalized));
          setThreadId(res.thread_id);
          setNotice((prev) => (prev?.type === "error" ? null : prev));
          if (typeof window !== "undefined" && res.thread_id) {
            localStorage.setItem(storageKey, res.thread_id);
          }
        }
      } catch (err: any) {
        if (!cancelled) {
          setAwaitingHumanDecision(false);
          setNotice({
            msg: err?.message || "Failed to initialize AI compliance analysis.",
            type: "error",
            source: "graph",
          });
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [contractId, contract, policiesLoaded, policies, selectedPolicyId, settingsLoaded, activeSetting]);

  useEffect(() => {
    if (selectedPolicyId === null) {
      setPolicy(null);
      return;
    }
    const activePol = policies.find((p) => p.id === selectedPolicyId) || null;
    setPolicy(activePol);
  }, [policies, selectedPolicyId]);

  const handleDecision = async (action: "approve" | "reject" | "revise", feedback?: string) => {
    if (!threadId) return;
    setIsSubmitting(true);
    setNotice(null);

    try {
      const res = await api.submitReview(threadId, action, feedback);
      const normalized = normalizeSessionState(res);
      setGraphState(normalized);
      setAwaitingHumanDecision(isSessionAwaitingHumanDecision(normalized));

      if (action === "approve") {
        setNotice({ msg: "Contract successfully approved and audit finalized.", type: "success" });
      } else if (action === "revise") {
        setNotice({ msg: "Refinement loop initiated. Re-auditing with legal feedback...", type: "info" });
      } else {
        setNotice({ msg: "Contract rejected by legal counsel.", type: "error" });
      }
    } catch (err: any) {
      setNotice({
        msg: err?.message || `Failed to submit '${action.toUpperCase()}' decision.`,
        type: "error",
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  const highlightedClauses: ClauseHighlight[] = (graphState?.crag_findings || []).map((finding, idx) => {
    const primaryCitation = finding.citations?.[0];
    return {
      id: `finding-${idx}`,
      section: primaryCitation?.section_reference || finding.rule_name,
      text: primaryCitation?.exact_quote || finding.rationale,
      type: finding.status === "DEVIATION" || finding.status === "AUDIT_ERROR"
        ? "DEVIATION"
        : finding.status === "MISSING_COVENANT" || finding.status === "UNVERIFIED_COVENANT"
        ? "MISSING_COVENANT"
        : "SATISFIED",
      ruleName: finding.rule_name,
      confidence: typeof finding.confidence_score === "number" ? finding.confidence_score : 0,
      exactQuote: primaryCitation?.exact_quote,
      suggestedRedline: finding.suggested_redline,
      rationale: finding.rationale,
    };
  });

  if (contractError) {
    return (
      <div className="min-h-screen flex flex-col bg-canvas text-foreground">
        <Navbar />
        <div className="flex-1 flex items-center justify-center p-6">
          <div className="max-w-md w-full bg-surface border border-rose-500/30 rounded-xl p-6 text-center space-y-3">
            <h2 className="text-sm font-semibold text-rose-600 dark:text-rose-400">
              Unable to Open Contract
            </h2>
            <p className="text-xs font-mono text-foreground-secondary">{contractError}</p>
            <Link
              href="/contracts"
              className="inline-block px-4 py-2 rounded-lg bg-foreground text-canvas text-xs font-medium"
            >
              Back to Contracts
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (!contract) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-canvas text-xs font-mono text-foreground-secondary">
        Loading agreement...
      </div>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-foreground transition-colors duration-150">
      <Navbar />

      {/* Reviewer Header Breadcrumb & Actions Bar */}
      <div className="min-h-[48px] border-b border-border bg-surface px-4 sm:px-6 py-2 flex flex-wrap items-center justify-between gap-3 text-xs">
        <div className="flex items-center space-x-2 sm:space-x-3 min-w-0">
          <Link
            href="/contracts"
            className="flex items-center space-x-1 text-foreground-secondary hover:text-foreground transition-colors font-medium shrink-0"
          >
            <ArrowLeft className="w-4 h-4" />
            <span className="hidden sm:inline">Contracts</span>
          </Link>
          <span className="text-foreground-muted">/</span>
          <span className="text-foreground font-semibold truncate max-w-[180px] sm:max-w-xs">{contract.name}</span>
          {contract.ingestion_status && <IngestionStatusBadge status={contract.ingestion_status} />}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Policy Selector Dropdown */}
          <div className="flex items-center space-x-1.5 bg-surface-secondary border border-border rounded-lg px-2.5 py-1 text-xs font-mono shadow-xs">
            <ShieldCheck className="w-3.5 h-3.5 text-amber-500 shrink-0" />
            <span className="text-foreground-secondary text-[10px] uppercase tracking-wider hidden sm:inline">Policy:</span>
            {policies.length > 0 ? (
              <select
                value={selectedPolicyId ?? ""}
                onChange={(e) => {
                  const val = e.target.value;
                  setNotice((prev) => (prev?.type === "error" ? null : prev));
                  setGraphState(null);
                  setAwaitingHumanDecision(false);
                  setSelectedPolicyId(val ? Number(val) : null);
                }}
                aria-label="Select compliance policy"
                className="bg-transparent text-foreground text-xs font-sans focus:outline-none cursor-pointer pr-1"
              >
                {policies.map((p) => (
                  <option key={p.id} value={p.id} className="bg-surface text-foreground">
                    {p.name}
                  </option>
                ))}
              </select>
            ) : policiesLoaded ? (
              <Link
                href="/policies"
                className="text-amber-600 dark:text-amber-400 hover:underline font-sans text-xs pr-1"
              >
                No policies — Create a policy
              </Link>
            ) : (
              <span className="text-foreground-secondary font-sans text-xs pr-1">
                Loading policies...
              </span>
            )}
          </div>

          {!isPersonalWorkspace && (
            <button
              type="button"
              onClick={() => setIsGrantModalOpen(true)}
              className="flex items-center space-x-1 px-2.5 py-1 min-h-[30px] rounded-lg bg-surface-secondary hover:bg-surface-tertiary text-foreground border border-border transition-colors text-xs"
              title="Delegate access"
            >
              <UserPlus className="w-3.5 h-3.5 text-amber-500" />
              <span className="hidden sm:inline">Delegate</span>
            </button>
          )}

          <button
            type="button"
            onClick={handleExportPdf}
            disabled={isExportDisabled}
            className="flex items-center space-x-1 px-2.5 py-1 min-h-[30px] rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 disabled:opacity-50 disabled:cursor-not-allowed text-emerald-700 dark:text-emerald-300 border border-emerald-500/30 transition-colors font-mono text-[11px]"
            title={isExportDisabled ? exportDisabledReason : "Download PDF Compliance Certificate"}
          >
            <Download className="w-3.5 h-3.5 text-emerald-500" />
            <span>PDF</span>
          </button>

          <button
            type="button"
            onClick={handleExportJson}
            disabled={isExportDisabled}
            className="flex items-center space-x-1 px-2.5 py-1 min-h-[30px] rounded-lg bg-surface-secondary hover:bg-surface-tertiary disabled:opacity-50 disabled:cursor-not-allowed text-foreground border border-border transition-colors font-mono text-[11px]"
            title={isExportDisabled ? exportDisabledReason : "Download JSON Audit Findings"}
          >
            <FileCode className="w-3.5 h-3.5 text-amber-500" />
            <span>JSON</span>
          </button>
        </div>
      </div>

      {/* Provider not configured banner */}
      {isProviderNotConfigured && (
        <div
          data-testid="provider-not-configured-banner"
          className="px-4 sm:px-6 py-2.5 border-b bg-rose-500/10 border-rose-500/20 text-rose-700 dark:text-rose-300 text-xs flex items-center justify-between gap-3"
        >
          <span className="font-mono">
            LLM provider required before running or completing an audit: {providerBlockedReason}
          </span>
          <Link
            href="/settings"
            className="shrink-0 px-2.5 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 border border-rose-500/30 font-medium transition-colors"
          >
            Configure Provider
          </Link>
        </div>
      )}

      {/* Ingestion in-progress or failed banner */}
      {contract.ingestion_status &&
        ["queued", "processing", "failed"].includes(contract.ingestion_status.toLowerCase()) && (
          <div
            className={`px-4 sm:px-6 py-2.5 border-b text-xs flex items-center justify-between gap-3 ${
              contract.ingestion_status.toLowerCase() === "failed"
                ? "bg-rose-500/10 border-rose-500/20 text-rose-700 dark:text-rose-300"
                : "bg-blue-500/10 border-blue-500/20 text-blue-700 dark:text-blue-300"
            }`}
          >
            <span className="font-mono">
              {contract.ingestion_status.toLowerCase() === "failed"
                ? `Ingestion failed: ${
                    contract.ingestion_error ||
                    (contract.metadata?.ingestion_error as string | undefined) ||
                    "Unknown error"
                  }`
                : contract.ingestion_status.toLowerCase() === "processing"
                ? "Contract is currently being chunked and indexed..."
                : "Contract is queued for ingestion..."}
            </span>
            {contract.ingestion_status.toLowerCase() === "failed" && (
              <button
                type="button"
                onClick={handleRetryIngestion}
                disabled={retryingIngestion}
                className="shrink-0 inline-flex items-center space-x-1 px-2.5 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 disabled:opacity-50 border border-rose-500/30 font-medium transition-colors"
              >
                <RotateCw className={`w-3 h-3 ${retryingIngestion ? "animate-spin" : ""}`} />
                <span>{retryingIngestion ? "Retrying..." : "Retry Ingestion"}</span>
              </button>
            )}
          </div>
        )}

      {/* Empty-policy prompt banner */}
      {policiesLoaded && policies.length === 0 && (
        <div className="px-4 sm:px-6 py-2.5 border-b bg-amber-500/10 border-amber-500/20 text-amber-700 dark:text-amber-300 text-xs flex items-center justify-between gap-3">
          <span className="font-mono">
            No compliance policies exist in this workspace yet. Create or select a policy to start an audit.
          </span>
          <Link
            href="/policies"
            className="shrink-0 px-2.5 py-1 rounded bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/30 font-medium transition-colors"
          >
            Create Policy
          </Link>
        </div>
      )}

      {/* Notice Banner */}
      {notice && (
        <div
          className={`px-4 sm:px-6 py-2 border-b text-xs flex items-center justify-between ${
            notice.type === "success"
              ? "bg-emerald-500/10 border-emerald-500/20 text-emerald-700 dark:text-emerald-300"
              : notice.type === "error"
              ? "bg-rose-500/10 border-rose-500/20 text-rose-700 dark:text-rose-300"
              : "bg-amber-500/10 border-amber-500/20 text-amber-700 dark:text-amber-300"
          }`}
        >
          <span className="font-mono">{notice.msg}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-foreground-secondary hover:text-foreground text-xs ml-2">
            ✕
          </button>
        </div>
      )}

      {/* Mobile / Tablet Segmented Tab Control (< 1024px) */}
      <div className="lg:hidden px-4 pt-3 pb-1 bg-canvas border-b border-border">
        <div className="flex items-center p-1 bg-surface-secondary border border-border rounded-xl text-xs font-medium">
          <button
            type="button"
            onClick={() => setMobileTab("document")}
            className={`flex-1 py-1.5 min-h-[32px] rounded-lg transition-colors text-center ${
              mobileTab === "document"
                ? "bg-surface text-foreground shadow-xs font-semibold"
                : "text-foreground-secondary hover:text-foreground"
            }`}
          >
            📄 Document Clauses ({clauses.length})
          </button>
          <button
            type="button"
            onClick={() => setMobileTab("inspector")}
            className={`flex-1 py-1.5 min-h-[32px] rounded-lg transition-colors text-center ${
              mobileTab === "inspector"
                ? "bg-surface text-foreground shadow-xs font-semibold"
                : "text-foreground-secondary hover:text-foreground"
            }`}
          >
            🛡️ CRAG Inspector ({highlightedClauses.length})
          </button>
        </div>
      </div>

      {/* Main Workspace (Side-by-side on lg+, Tabbed on smaller screens) */}
      <main className="flex-1 flex flex-col lg:flex-row overflow-hidden p-3 sm:p-4 gap-4 max-w-7xl w-full mx-auto">
        <div className={`flex-1 ${mobileTab === "document" ? "block" : "hidden lg:flex lg:flex-1"}`}>
          <DocumentViewer
            contract={contract}
            clauses={clauses}
            highlightedClauses={highlightedClauses}
            selectedClauseId={selectedClauseId}
            activeCitationQuote={activeCitationQuote}
            onSelectClause={(id) => setSelectedClauseId(id)}
            onSelectCitation={(quote) => {
              setActiveCitationQuote(quote);
              setMobileTab("document");
            }}
          />
        </div>

        <div className={`w-full lg:w-96 ${mobileTab === "inspector" ? "block" : "hidden lg:block"}`}>
          <PolicyInspector
            policy={policy}
            graphState={graphState}
            isLoading={isSubmitting}
            onSelectCitation={(quote) => {
              setActiveCitationQuote(quote);
              setMobileTab("document");
            }}
          />
        </div>
      </main>

      {/* Floating Human-in-the-loop Decision Dock */}
      <DecisionDock
        onDecision={handleDecision}
        isSubmitting={isSubmitting}
        currentStatus={graphState?.status}
        awaitingHumanDecision={
          awaitingHumanDecision &&
          !["queued", "processing", "failed"].includes((contract?.ingestion_status || "").toLowerCase())
        }
        failureReason={graphState?.failure_reason || graphState?.error}
      />

      <AccessGrantModal
        contractId={String(contractId)}
        contractName={contract.name}
        isOpen={isGrantModalOpen}
        onClose={() => setIsGrantModalOpen(false)}
      />
    </div>
  );
}
