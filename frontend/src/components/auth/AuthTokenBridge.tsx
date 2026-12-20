"use client";

import { useEffect } from "react";
import { useAuth } from "@clerk/nextjs";
import { resetAuthTokenReadiness, setAuthTokenGetter } from "@/lib/api";

export function AuthTokenBridge() {
  const { getToken, isLoaded } = useAuth();

  useEffect(() => {
    if (!isLoaded) {
      resetAuthTokenReadiness();
      return;
    }
    setAuthTokenGetter(() => getToken());
    return () => {
      setAuthTokenGetter(null);
    };
  }, [isLoaded, getToken]);

  return null;
}
