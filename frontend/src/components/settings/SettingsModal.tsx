"use client";

import React, { useState, useEffect } from "react";
import { X, ShieldCheck, Key, Cpu, RefreshCw, Eye, EyeOff, CheckCircle2, AlertCircle, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import { ModelProvider, UserSetting, OllamaModelTag } from "@/types";
import { FundingModeBadge } from "./FundingModeBadge";
import { getProviderReadiness } from "./providerReadiness";

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({ isOpen, onClose }) => {
  const [providers, setProviders] = useState<ModelProvider[]>([]);
  const [selectedProviderId, setSelectedProviderId] = useState<string>("openai");
  const [selectedLlm, setSelectedLlm] = useState<string>("");
  const [selectedEmbedding, setSelectedEmbedding] = useState<string>("");
  const [apiKey, setApiKey] = useState<string>("");
  const [showApiKey, setShowApiKey] = useState<boolean>(false);
  const [activeSetting, setActiveSetting] = useState<UserSetting | null>(null);
  
  // Ollama specific state
  const [ollamaUrl, setOllamaUrl] = useState<string>("http://localhost:11434");
  const [ollamaModels, setOllamaModels] = useState<OllamaModelTag[]>([]);
  const [isOllamaLoading, setIsOllamaLoading] = useState<boolean>(false);
  const [ollamaConnected, setOllamaConnected] = useState<boolean>(false);

  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isDeleting, setIsDeleting] = useState<boolean>(false);
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<{ text: string; type: "success" | "error" } | null>(null);

  const loadData = async () => {
    setIsLoading(true);
    try {
      const [provRes, settingRes] = await Promise.all([
        api.getProviders(),
        api.getSettings(),
      ]);
      setProviders(provRes.providers || []);
      setActiveSetting(settingRes);
      
      if (settingRes) {
        setSelectedProviderId(settingRes.provider || "openai");
        setSelectedLlm(settingRes.selected_llm || "");
        setSelectedEmbedding(settingRes.selected_embedding || "");
        if (settingRes.ollama_base_url) {
          setOllamaUrl(settingRes.ollama_base_url);
        }
      }
    } catch (e: any) {
      setProviders([]);
      setStatusMsg({ text: e?.message || "Failed to load provider settings.", type: "error" });
    } finally {
      setIsLoading(false);
    }
  };

  const loadOllamaTags = async (targetUrl?: string) => {
    setIsOllamaLoading(true);
    try {
      const res = await api.getOllamaModels(targetUrl || ollamaUrl);
      setOllamaConnected(res.connected);
      setOllamaModels(res.models || []);
      if (res.models && res.models.length > 0 && selectedProviderId === "ollama") {
        if (!selectedLlm) {
          setSelectedLlm(res.models[0].name);
        }
      }
    } catch {
      setOllamaConnected(false);
      setOllamaModels([]);
    } finally {
      setIsOllamaLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadData();
    }
  }, [isOpen]);

  useEffect(() => {
    if (selectedProviderId === "ollama") {
      loadOllamaTags();
    } else {
      const currentProv = providers.find((p) => p.id === selectedProviderId);
      if (currentProv) {
        if (!selectedLlm && currentProv.llm_models.length > 0) {
          setSelectedLlm(currentProv.llm_models[0]);
        }
        if (!selectedEmbedding && currentProv.embedding_models.length > 0) {
          setSelectedEmbedding(currentProv.embedding_models[0]);
        }
      }
    }
  }, [selectedProviderId, providers]);

  if (!isOpen) return null;

  const currentProvider = providers.find((p) => p.id === selectedProviderId);
  const baseLlmOptions =
    selectedProviderId === "ollama" && ollamaModels.length > 0
      ? ollamaModels.map((m) => m.name)
      : currentProvider?.llm_models || [];
  const llmOptions =
    selectedLlm && !baseLlmOptions.includes(selectedLlm)
      ? [selectedLlm, ...baseLlmOptions]
      : baseLlmOptions;

  const baseEmbeddingOptions =
    selectedProviderId === "ollama" && ollamaModels.length > 0
      ? ollamaModels.map((m) => m.name)
      : currentProvider?.embedding_models || [];
  const embeddingOptions =
    selectedEmbedding && !baseEmbeddingOptions.includes(selectedEmbedding)
      ? [selectedEmbedding, ...baseEmbeddingOptions]
      : baseEmbeddingOptions;

  const handleSave = async () => {
    setIsSaving(true);
    setStatusMsg(null);
    try {
      const updated = await api.saveSettings({
        provider: selectedProviderId,
        selected_llm: selectedLlm,
        selected_embedding: selectedEmbedding,
        api_key: apiKey.trim() || undefined,
        ollama_base_url: selectedProviderId === "ollama" ? ollamaUrl : undefined,
      });
      setActiveSetting(updated);
      setApiKey("");
      setConfirmDelete(false);
      setStatusMsg({ text: "Model configuration & encrypted credentials saved successfully!", type: "success" });
      setTimeout(() => {
        onClose();
      }, 1200);
    } catch (e: any) {
      setStatusMsg({ text: e?.message || "Failed to save settings.", type: "error" });
    } finally {
      setIsSaving(false);
    }
  };

  const handleDelete = async () => {
    setIsDeleting(true);
    setStatusMsg(null);
    try {
      await api.deleteSettings();
      setApiKey("");
      setConfirmDelete(false);
      setActiveSetting(null);
      setStatusMsg({ text: "Stored provider credentials and settings deleted.", type: "success" });
      await loadData();
    } catch (e: any) {
      setStatusMsg({ text: e?.message || "Failed to delete provider credentials.", type: "error" });
    } finally {
      setIsDeleting(false);
    }
  };

  const { activeProviderName, isProviderReady, providerStatusLabel } = getProviderReadiness(
    providers,
    activeSetting,
  );

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-in fade-in duration-200">
      <div className="bg-surface border border-border w-full max-w-xl rounded-xl shadow-2xl overflow-hidden text-xs">
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border bg-surface-raised/40">
          <div className="flex items-center space-x-2.5">
            <div className="p-1.5 rounded bg-primary/10 text-primary border border-primary/20">
              <Cpu className="w-4 h-4" />
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <h3 className="text-sm font-semibold text-foreground">AI Model & Provider Configuration</h3>
                <FundingModeBadge fundingMode={activeSetting?.funding_mode} />
              </div>
              <p className="text-[11px] text-foreground-muted">Configure Cloud LLM providers, local Ollama models, and encrypted vault credentials</p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1 rounded text-foreground-muted hover:text-foreground hover:bg-surface-raised transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Content */}
        <div className="p-5 space-y-4">
          {activeSetting && (
            <div
              data-testid="active-provider-readiness"
              className={`p-3 rounded-lg border flex items-start justify-between gap-3 ${
                isProviderReady
                  ? "bg-emerald-500/5 border-emerald-500/25"
                  : "bg-amber-500/10 border-amber-500/30"
              }`}
            >
              <div className="space-y-0.5 min-w-0">
                <div className="flex items-center space-x-2">
                  <span className="text-[11px] text-foreground-muted">Active Provider:</span>
                  <span className="font-semibold text-foreground">{activeProviderName}</span>
                  {activeSetting.selected_llm && (
                    <span className="font-mono text-[10px] text-foreground-muted truncate">
                      ({activeSetting.selected_llm})
                    </span>
                  )}
                </div>
                {activeSetting.status_reason && (
                  <p className="text-[11px] text-amber-700 dark:text-amber-300">
                    {activeSetting.status_reason}
                  </p>
                )}
              </div>
              <span
                className={`shrink-0 inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono border ${
                  isProviderReady
                    ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/30"
                    : "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/40"
                }`}
              >
                {providerStatusLabel}
              </span>
            </div>
          )}

          {statusMsg && (
            <div
              role={statusMsg.type === "error" ? "alert" : "status"}
              className={`p-3 rounded-md flex items-center space-x-2 text-xs ${
                statusMsg.type === "success"
                  ? "bg-emerald-500/10 border border-emerald-500/30 text-emerald-600 dark:text-emerald-400"
                  : "bg-rose-500/10 border border-rose-500/30 text-rose-600 dark:text-rose-400"
              }`}
            >
              {statusMsg.type === "success" ? (
                <CheckCircle2 className="w-4 h-4 flex-shrink-0 text-emerald-500" />
              ) : (
                <AlertCircle className="w-4 h-4 flex-shrink-0 text-rose-500" />
              )}
              <span>{statusMsg.text}</span>
            </div>
          )}

          {/* Provider Selection */}
          <div className="space-y-1.5">
            <label className="block text-foreground-muted font-medium">Select Model Provider</label>
            <select
              value={selectedProviderId}
              onChange={(e) => {
                const nextProviderId = e.target.value;
                setSelectedProviderId(nextProviderId);
                const nextProv = providers.find((prov) => prov.id === nextProviderId);
                if (nextProv) {
                  setSelectedLlm(nextProv.llm_models[0] || "");
                  setSelectedEmbedding(nextProv.embedding_models[0] || "");
                }
              }}
              className="w-full bg-surface-raised border border-border rounded-lg px-3 py-2 text-foreground focus:outline-none focus:border-primary/50 font-sans"
            >
              {providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} {p.requires_api_key ? "(API Key Required)" : "(No Key Required)"}
                </option>
              ))}
            </select>
          </div>

          {/* LLM Model Selection */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="block text-foreground-muted font-medium">LLM Audit Model</label>
              <select
                value={selectedLlm}
                onChange={(e) => setSelectedLlm(e.target.value)}
                className="w-full bg-surface-raised border border-border rounded-lg px-3 py-2 text-foreground focus:outline-none focus:border-primary/50 font-mono"
              >
                {llmOptions.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>

            {/* Embedding Model Selection */}
            <div className="space-y-1.5">
              <label className="block text-foreground-muted font-medium">Vector Embedding Model</label>
              <select
                value={selectedEmbedding}
                onChange={(e) => setSelectedEmbedding(e.target.value)}
                className="w-full bg-surface-raised border border-border rounded-lg px-3 py-2 text-foreground focus:outline-none focus:border-primary/50 font-mono"
              >
                {embeddingOptions.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Ollama Connection Section */}
          {selectedProviderId === "ollama" && (
            <div className="p-3.5 border border-border rounded-lg bg-surface-raised/50 space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center space-x-2">
                  <span className="font-medium text-foreground">Ollama Local Instance</span>
                  <span
                    className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono ${
                      ollamaConnected
                        ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30"
                        : "bg-amber-500/10 text-amber-600 dark:text-amber-400 border border-amber-500/30"
                    }`}
                  >
                    {ollamaConnected ? "● Online" : "○ Disconnected"}
                  </span>
                </div>

                <button
                  onClick={() => loadOllamaTags(ollamaUrl)}
                  disabled={isOllamaLoading}
                  className="inline-flex items-center space-x-1 px-2.5 py-1 rounded bg-surface border border-border hover:bg-surface-raised text-foreground text-[11px] transition-colors"
                >
                  <RefreshCw className={`w-3 h-3 ${isOllamaLoading ? "animate-spin" : ""}`} />
                  <span>Refresh Models</span>
                </button>
              </div>

              <div className="flex items-center space-x-2">
                <input
                  type="text"
                  value={ollamaUrl}
                  onChange={(e) => setOllamaUrl(e.target.value)}
                  placeholder="http://localhost:11434"
                  className="flex-1 bg-surface border border-border rounded px-2.5 py-1.5 text-foreground font-mono text-[11px] focus:outline-none focus:border-primary/50"
                />
              </div>
              <p className="text-[10px] text-foreground-muted">
                Discovers local models pulled via <code className="text-foreground">ollama pull llama3.2</code> or <code className="text-foreground">nomic-embed-text</code>.
              </p>
            </div>
          )}

          {/* API Key Vault Input */}
          {currentProvider?.requires_api_key && (
            <div className="space-y-2 p-3.5 border border-border rounded-lg bg-surface-raised/50">
              <div className="flex items-center justify-between">
                <label className="text-foreground font-medium flex items-center space-x-1.5">
                  <Key className="w-3.5 h-3.5 text-primary" />
                  <span>{currentProvider.name} API Key</span>
                </label>
                <div className="inline-flex items-center space-x-1 text-[10px] text-emerald-600 dark:text-emerald-400 font-mono">
                  <ShieldCheck className="w-3 h-3" />
                  <span>AES-256 Encrypted Vault</span>
                </div>
              </div>

              {activeSetting?.has_api_key && (
                <div className="text-[11px] text-foreground-muted font-mono flex items-center space-x-2 bg-surface p-2 rounded border border-border">
                  <span className="text-foreground-muted">Stored Key:</span>
                  <span className="text-foreground">{activeSetting.api_key_masked}</span>
                  <span className="text-emerald-600 dark:text-emerald-400 text-[10px] ml-auto">✓ Active</span>
                </div>
              )}

              <div className="relative">
                <input
                  type={showApiKey ? "text" : "password"}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={activeSetting?.has_api_key ? "Enter new API key to update stored secret..." : "Paste API Key (sk-...)"}
                  className="w-full bg-surface border border-border rounded-lg pl-3 pr-9 py-2 text-foreground font-mono placeholder:text-foreground-muted/50 focus:outline-none focus:border-primary/50"
                />
                <button
                  type="button"
                  onClick={() => setShowApiKey(!showApiKey)}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 text-foreground-muted hover:text-foreground"
                >
                  {showApiKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between px-5 py-3 border-t border-border bg-surface-raised/30">
          <span className="text-[11px] text-foreground-muted">
            {activeSetting?.provider ? `Active: ${activeSetting.provider.toUpperCase()} (${activeSetting.selected_llm})` : "Default: LOCAL"}
          </span>
          <div className="flex items-center space-x-2">
            {activeSetting && !confirmDelete && (
              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                disabled={isSaving || isDeleting}
                className="inline-flex items-center space-x-1 px-3 py-1.5 rounded border border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300 hover:bg-rose-500/20 font-medium transition-colors disabled:opacity-50"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>Clear Credentials</span>
              </button>
            )}
            {activeSetting && confirmDelete && (
              <>
                <button
                  type="button"
                  onClick={handleDelete}
                  disabled={isDeleting || isSaving}
                  className="inline-flex items-center space-x-1 px-3 py-1.5 rounded bg-rose-600 hover:bg-rose-700 text-white font-medium transition-colors disabled:opacity-50"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>{isDeleting ? "Deleting..." : "Confirm Delete"}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  disabled={isDeleting}
                  className="px-2.5 py-1.5 rounded text-foreground-muted hover:text-foreground transition-colors disabled:opacity-50"
                >
                  Keep
                </button>
              </>
            )}
            <button
              onClick={onClose}
              className="px-3 py-1.5 rounded text-foreground-muted hover:text-foreground transition-colors"
            >
              Cancel
            </button>
            <button
              onClick={handleSave}
              disabled={isSaving || isDeleting}
              className="px-4 py-1.5 rounded bg-foreground text-canvas font-medium transition-colors shadow-sm disabled:opacity-50 hover:opacity-90"
            >
              {isSaving ? "Encrypting & Saving..." : "Save & Apply Settings"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
