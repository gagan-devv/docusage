"use client";

import { useAuth } from "@clerk/nextjs";
import { setAuthTokenGetter } from "@/lib/api";

export function AuthTokenBridge() {
  const { getToken } = useAuth();
  setAuthTokenGetter(() => getToken());
  return null;
}
