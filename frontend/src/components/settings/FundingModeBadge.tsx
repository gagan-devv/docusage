import React from "react";

interface FundingModeBadgeProps {
  fundingMode?: "platform" | "byok" | null;
}

/**
 * Badge indicating whether LLM execution uses platform-funded credentials or BYOK.
 */
export function FundingModeBadge({ fundingMode }: FundingModeBadgeProps) {
  if (!fundingMode) {
    return null;
  }

  return (
    <span
      data-testid="funding-mode-badge"
      className={`font-mono text-[10px] font-semibold px-2 py-0.5 rounded border ${
        fundingMode === "platform"
          ? "bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-500/30"
          : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30"
      }`}
    >
      {fundingMode === "platform" ? "Platform-Funded" : "BYOK"}
    </span>
  );
}
