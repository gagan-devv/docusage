"use client";

import { useEffect } from "react";
import { useAuth } from "@clerk/nextjs";
import { resetAuthTokenReadiness, setAuthTokenGetter } from "@/lib/api";

function isQaAuthBypassEnabled(): boolean {
  return (
    process.env.NEXT_PUBLIC_QA_AUTH_BYPASS === "1" &&
    process.env.ENVIRONMENT !== "production" &&
    process.env.NEXT_PUBLIC_ENVIRONMENT !== "production"
  );
}

export function AuthTokenBridge() {
  const { getToken, isLoaded } = useAuth();
  const qaBypass = isQaAuthBypassEnabled();

  useEffect(() => {
    if (qaBypass) {
      setAuthTokenGetter(async () => "qa-bypass-token");
      return () => {
        setAuthTokenGetter(null);
      };
    }
    if (!isLoaded) {
      resetAuthTokenReadiness();
      return;
    }
    setAuthTokenGetter(() => getToken());
    return () => {
      setAuthTokenGetter(null);
    };
  }, [qaBypass, isLoaded, getToken]);

  return null;
}
