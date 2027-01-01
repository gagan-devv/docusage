"use client";

import React, { useState, useEffect } from "react";
import { Navbar } from "@/components/layout/Navbar";
import { useTheme } from "@/components/theme/ThemeProvider";
import { api } from "@/lib/api";
import { ModelProvider, UserSetting, OllamaModelTag } from "@/types";
import { FundingModeBadge } from "@/components/settings/FundingModeBadge";
import { getProviderReadiness } from "@/components/settings/providerReadiness";
import {
  Settings,
  Cpu,
  Key,
  ShieldCheck,
  RefreshCw,
  Eye,
  EyeOff,
  CheckCircle2,
  AlertCircle,
  Sun,
  Moon,
  Sparkles,
  Trash2,
} from "lucide-react";

export default function SettingsPage() {
  const { theme, setTheme } = useTheme();
  const [providers, setProviders] = useState<ModelProvider[]>([]);
  const [selectedProviderId, setSelectedProviderId] = useState<string>("openai");
  const [selectedLlm, setSelectedLlm] = useState<string>("");
  const [selectedEmbedding, setSelectedEmbedding] = useState<string>("");
  const [apiKey, setApiKey] = useState<string>("");
  const [showApiKey, setShowApiKey] = useState<boolean>(false);
  const [activeSetting, setActiveSetting] = useState<UserSetting | null>(null);

  // Ollama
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
      const [provResult, settingResult] = await Promise.allSettled([
        api.getProviders(),
        api.getSettings(),
      ]);

      if (provResult.status === "fulfilled") {
        setProviders(provResult.value.providers || []);
      } else {
        setProviders([]);
        setStatusMsg({
          text: provResult.reason?.message || "Failed to load AI provider settings.",
          type: "error",
        });
      }

      if (settingResult.status === "fulfilled") {
        const settingRes = settingResult.value;
        setActiveSetting(settingRes);
        if (settingRes) {
          setSelectedProviderId(settingRes.provider || "openai");
          setSelectedLlm(settingRes.selected_llm || "");
          setSelectedEmbedding(settingRes.selected_embedding || "");
          if (settingRes.ollama_base_url) {
            setOllamaUrl(settingRes.ollama_base_url);
          }
        }
      } else {
        setActiveSetting(null);
        if (provResult.status === "fulfilled") {
          setStatusMsg({
            text: settingResult.reason?.message || "Failed to load AI provider settings.",
            type: "error",
          });
        }
      }
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, []);

  useEffect(() => {
    const currentProv = providers.find((p) => p.id === selectedProviderId);
    if (currentProv) {
      if (!selectedLlm && currentProv.llm_models.length > 0) {
        setSelectedLlm(currentProv.llm_models[0]);
      }
      if (!selectedEmbedding && currentProv.embedding_models.length > 0) {
        setSelectedEmbedding(currentProv.embedding_models[0]);
      }
    }
  }, [selectedProviderId, providers]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSaving(true);
    setStatusMsg(null);
    try {
      await api.saveSettings({
        provider: selectedProviderId,
        selected_llm: selectedLlm,
        selected_embedding: selectedEmbedding,
        api_key: apiKey.trim() || undefined,
        ollama_base_url: selectedProviderId === "ollama" ? ollamaUrl.trim() : undefined,
      });
      setStatusMsg({ text: "AI Model configurations saved and encrypted.", type: "success" });
      setApiKey("");
      setConfirmDelete(false);
      loadData();
    } catch (err: any) {
      setStatusMsg({ text: err?.message || "Failed to update settings", type: "error" });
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
    } catch (err: any) {
      setStatusMsg({ text: err?.message || "Failed to delete provider credentials.", type: "error" });
    } finally {
      setIsDeleting(false);
    }
  };

  const currentProvider = providers.find((p) => p.id === selectedProviderId);
  const llmOptions = currentProvider
    ? selectedLlm && !currentProvider.llm_models.includes(selectedLlm)
      ? [selectedLlm, ...currentProvider.llm_models]
      : currentProvider.llm_models
    : [];
  const embeddingOptions = currentProvider
    ? selectedEmbedding && !currentProvider.embedding_models.includes(selectedEmbedding)
      ? [selectedEmbedding, ...currentProvider.embedding_models]
      : currentProvider.embedding_models
    : [];

  const { activeProviderName, isProviderReady, providerStatusLabel } = getProviderReadiness(
    providers,
    activeSetting,
  );

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-foreground transition-colors duration-150">
      <Navbar />

      <main className="flex-1 max-w-4xl w-full mx-auto p-4 sm:p-6 space-y-6">
        {/* Header */}
        <div className="pb-3 border-b border-border">
          <h1 className="text-lg font-semibold text-foreground flex items-center space-x-2">
            <Settings className="w-5 h-5 text-foreground-secondary" />
            <span>System & Model Configuration</span>
          </h1>
          <p className="text-xs text-foreground-secondary mt-0.5">
            Configure AI providers, encrypted credential vault, and interface display preferences
          </p>
        </div>

        {/* Appearance & Theme Preference */}
        <div className="bg-surface border border-border rounded-xl p-5 sm:p-6 space-y-4 shadow-xs">
          <div className="flex items-center space-x-2 pb-2 border-b border-border">
            <Sparkles className="w-4 h-4 text-amber-500" />
            <h2 className="text-sm font-semibold text-foreground">Interface Appearance & Theme</h2>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <button
              type="button"
              onClick={() => setTheme("light")}
              className={`p-4 rounded-xl border text-left flex items-start space-x-3 transition-all ${
                theme === "light"
                  ? "border-foreground bg-surface-secondary ring-1 ring-border-highlight shadow-sm"
                  : "border-border bg-surface hover:bg-surface-secondary"
              }`}
            >
              <div className="p-2 rounded-lg bg-surface border border-border text-amber-500 shrink-0">
                <Sun className="w-5 h-5" />
              </div>
              <div>
                <div className="text-xs font-semibold text-foreground">Bright Mode (Light)</div>
                <div className="text-[11px] text-foreground-secondary mt-0.5">
                  High-contrast slate canvas with crisp typography, optimized for daytime reading.
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={() => setTheme("dark")}
              className={`p-4 rounded-xl border text-left flex items-start space-x-3 transition-all ${
                theme === "dark"
                  ? "border-foreground bg-surface-secondary ring-1 ring-border-highlight shadow-sm"
                  : "border-border bg-surface hover:bg-surface-secondary"
              }`}
            >
              <div className="p-2 rounded-lg bg-surface border border-border text-foreground shrink-0">
                <Moon className="w-5 h-5" />
              </div>
              <div>
                <div className="text-xs font-semibold text-foreground">Titanium & Zinc (Dark)</div>
                <div className="text-[11px] text-foreground-secondary mt-0.5">
                  Deep charcoal slate designed to eliminate eye strain during extensive contract audits.
                </div>
              </div>
            </button>
          </div>
        </div>

        {/* AI Provider Configuration Form */}
        <form onSubmit={handleSave} className="bg-surface border border-border rounded-xl p-5 sm:p-6 space-y-5 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-border">
            <div className="flex items-center space-x-2">
              <Cpu className="w-4 h-4 text-emerald-500" />
              <h2 className="text-sm font-semibold text-foreground">AI Model Provider Setup</h2>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {activeSetting && (
                <div data-testid="active-provider-readiness" className="flex items-center space-x-2 text-xs">
                  <span className="text-foreground-secondary">Active:</span>
                  <span className="font-semibold text-foreground">{activeProviderName}</span>
                  <span
                    className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono border ${
                      isProviderReady
                        ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/30"
                        : "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/40"
                    }`}
                  >
                    {providerStatusLabel}
                  </span>
                </div>
              )}
              <FundingModeBadge fundingMode={activeSetting?.funding_mode} />
            </div>
          </div>

          {activeSetting && activeSetting.status_reason && (
            <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-300 text-xs flex items-center space-x-2">
              <AlertCircle className="w-4 h-4 shrink-0 text-amber-500" />
              <span>{activeSetting.status_reason}</span>
            </div>
          )}

          <div className="space-y-4">
            {/* Provider Selection */}
            <div>
              <label className="block text-xs font-medium text-foreground mb-1">
                Active Provider
              </label>
              <select
                value={selectedProviderId}
                onChange={(e) => {
                  setSelectedProviderId(e.target.value);
                  const p = providers.find((prov) => prov.id === e.target.value);
                  if (p?.llm_models && p.llm_models.length > 0) setSelectedLlm(p.llm_models[0]);
                  if (p?.embedding_models && p.embedding_models.length > 0) setSelectedEmbedding(p.embedding_models[0]);
                }}
                className="w-full bg-surface-secondary border border-border rounded-xl px-3.5 py-2 text-xs text-foreground focus:outline-none focus:border-border-highlight"
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id} className="bg-surface text-foreground">
                    {p.name}
                  </option>
                ))}
              </select>
            </div>

            {/* Models Dropdowns */}
            {currentProvider && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-foreground mb-1">
                    Auditor LLM Model
                  </label>
                  <select
                    value={selectedLlm}
                    onChange={(e) => setSelectedLlm(e.target.value)}
                    className="w-full bg-surface-secondary border border-border rounded-xl px-3.5 py-2 text-xs text-foreground focus:outline-none focus:border-border-highlight font-mono"
                  >
                    {llmOptions.map((m) => (
                      <option key={m} value={m} className="bg-surface text-foreground">
                        {m}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-medium text-foreground mb-1">
                    Vector Embedding Model
                  </label>
                  <select
                    value={selectedEmbedding}
                    onChange={(e) => setSelectedEmbedding(e.target.value)}
                    className="w-full bg-surface-secondary border border-border rounded-xl px-3.5 py-2 text-xs text-foreground focus:outline-none focus:border-border-highlight font-mono"
                  >
                    {embeddingOptions.map((m) => (
                      <option key={m} value={m} className="bg-surface text-foreground">
                        {m}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}

            {/* API Key */}
            {currentProvider?.requires_api_key && (
              <div>
                <label className="block text-xs font-medium text-foreground mb-1">
                  API Key (Stored with AES-256 GCM)
                </label>
                <div className="relative">
                  <input
                    type={showApiKey ? "text" : "password"}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={activeSetting?.api_key_masked || "Enter API token..."}
                    className="w-full bg-surface-secondary border border-border rounded-xl pl-9 pr-10 py-2 text-xs text-foreground placeholder:text-foreground-muted focus:outline-none focus:border-border-highlight font-mono"
                  />
                  <Key className="w-4 h-4 text-foreground-muted absolute left-3 top-1/2 -translate-y-1/2" />
                  <button
                    type="button"
                    onClick={() => setShowApiKey(!showApiKey)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-foreground-muted hover:text-foreground"
                  >
                    {showApiKey ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
            )}

            {/* Ollama URL */}
            {selectedProviderId === "ollama" && (
              <div>
                <label className="block text-xs font-medium text-foreground mb-1">
                  Local Ollama Base URL
                </label>
                <input
                  type="text"
                  value={ollamaUrl}
                  onChange={(e) => setOllamaUrl(e.target.value)}
                  placeholder="http://localhost:11434"
                  className="w-full bg-surface-secondary border border-border rounded-xl px-3.5 py-2 text-xs text-foreground font-mono focus:outline-none focus:border-border-highlight"
                />
              </div>
            )}
          </div>

          {statusMsg && (
            <div
              role={statusMsg.type === "error" ? "alert" : "status"}
              data-testid="settings-status-banner"
              className={`p-3.5 rounded-xl flex items-center space-x-2 text-xs ${
                statusMsg.type === "success"
                  ? "bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300"
                  : "bg-rose-500/10 border border-rose-500/30 text-rose-700 dark:text-rose-300"
              }`}
            >
              {statusMsg.type === "success" ? (
                <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-500" />
              ) : (
                <AlertCircle className="w-4 h-4 shrink-0 text-rose-500" />
              )}
              <span>{statusMsg.text}</span>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-border">
            <div>
              {activeSetting && !confirmDelete && (
                <button
                  type="button"
                  onClick={() => setConfirmDelete(true)}
                  disabled={isSaving || isDeleting}
                  className="inline-flex items-center space-x-1.5 px-3.5 py-2 min-h-[38px] rounded-lg border border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300 hover:bg-rose-500/20 font-medium text-xs transition-colors disabled:opacity-50"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Clear Credentials</span>
                </button>
              )}
              {activeSetting && confirmDelete && (
                <div className="flex items-center space-x-2">
                  <button
                    type="button"
                    onClick={handleDelete}
                    disabled={isDeleting || isSaving}
                    className="inline-flex items-center space-x-1.5 px-3.5 py-2 min-h-[38px] rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-medium text-xs transition-colors disabled:opacity-50"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    <span>{isDeleting ? "Deleting..." : "Confirm Delete"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmDelete(false)}
                    disabled={isDeleting}
                    className="px-3 py-2 min-h-[38px] rounded-lg border border-border text-foreground-secondary hover:text-foreground text-xs transition-colors disabled:opacity-50"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
            <button
              type="submit"
              disabled={isSaving || isDeleting}
              className="px-5 py-2 min-h-[38px] rounded-lg bg-foreground text-canvas font-medium text-xs transition-opacity hover:opacity-90 disabled:opacity-50 shadow-xs"
            >
              {isSaving ? "Encrypting & Saving..." : "Save Configuration"}
            </button>
          </div>
        </form>
      </main>
    </div>
  );
}
