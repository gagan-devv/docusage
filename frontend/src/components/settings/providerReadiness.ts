import type { ModelProvider, UserSetting } from "@/types";

export interface ProviderReadiness {
  activeProviderMeta: ModelProvider | undefined;
  activeProviderName: string;
  isProviderReady: boolean;
  providerStatusLabel: string;
}

/**
 * Compute display metadata and readiness status for the active provider setting.
 */
export function getProviderReadiness(
  providers: ModelProvider[],
  activeSetting: UserSetting | null | undefined,
): ProviderReadiness {
  const activeProviderMeta = providers.find((p) => p.id === activeSetting?.provider);
  const activeProviderName =
    activeProviderMeta?.name ||
    (activeSetting?.provider ? activeSetting.provider.toUpperCase() : "Local");
  const isProviderReady = activeSetting
    ? activeSetting.is_configured ?? !(activeSetting.missing_credentials ?? false)
    : true;
  const providerStatusLabel =
    activeSetting?.status_label || (isProviderReady ? "Ready" : "Missing API Key");

  return {
    activeProviderMeta,
    activeProviderName,
    isProviderReady,
    providerStatusLabel,
  };
}
