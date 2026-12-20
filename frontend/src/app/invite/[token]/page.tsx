"use client";

import React, { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { useAuth } from "@clerk/nextjs";
import { api, setActiveOrgId } from "@/lib/api";
import { OrgInvitation } from "@/types";
import { Logo } from "@/components/layout/Logo";
import { Building2, CheckCircle2, AlertCircle, LogIn, ArrowRight } from "lucide-react";

export default function AcceptInvitePage() {
  const params = useParams<{ token: string }>();
  const router = useRouter();
  const { isLoaded, isSignedIn } = useAuth();
  const token = params?.token || "";

  const [invitation, setInvitation] = useState<OrgInvitation | null>(null);
  const [loading, setLoading] = useState(true);
  const [accepting, setAccepting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    api
      .previewInvitation(token)
      .then((res) => setInvitation(res.invitation))
      .catch((err: any) => setError(err.message || "Invitation not found or expired."))
      .finally(() => setLoading(false));
  }, [token]);

  const handleAccept = async () => {
    setAccepting(true);
    setError(null);
    try {
      const res = await api.acceptInvitationByToken(token);
      setActiveOrgId(res.org_id);
      router.push("/");
    } catch (err: any) {
      setError(err.message || "Failed to accept invitation.");
    } finally {
      setAccepting(false);
    }
  };

  return (
    <div className="min-h-screen bg-canvas text-foreground flex flex-col justify-center items-center p-4">
      <div className="w-full max-w-md space-y-6">
        <div className="flex justify-center">
          <Logo />
        </div>

        <div className="bg-surface border border-border rounded-xl p-6 shadow-xl space-y-5">
          {loading ? (
            <div className="text-xs text-foreground-secondary text-center py-6">
              Loading invitation details...
            </div>
          ) : error && !invitation ? (
            <div className="space-y-4 text-center">
              <AlertCircle className="w-8 h-8 text-rose-500 mx-auto" />
              <p className="text-xs text-rose-500">{error}</p>
              <Link
                href="/"
                className="inline-flex items-center space-x-1.5 px-4 py-2 rounded-lg bg-surface-secondary border border-border text-xs font-medium"
              >
                <span>Return to Workspace</span>
              </Link>
            </div>
          ) : invitation ? (
            <>
              <div className="flex items-center space-x-3">
                <div className="w-10 h-10 rounded-lg bg-primary/10 text-primary flex items-center justify-center">
                  <Building2 className="w-5 h-5" />
                </div>
                <div>
                  <h1 className="text-base font-semibold text-foreground">
                    Join {invitation.org_name}
                  </h1>
                  <p className="text-xs text-foreground-secondary">
                    Invited as <span className="font-medium text-foreground">{invitation.role_name}</span> ({invitation.email})
                  </p>
                </div>
              </div>

              {error && (
                <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-600 dark:text-rose-400">
                  {error}
                </div>
              )}

              {invitation.status !== "pending" ? (
                <div className="p-3 rounded-lg bg-surface-secondary border border-border text-xs text-foreground-secondary">
                  This invitation is currently <span className="font-semibold">{invitation.status}</span>.
                </div>
              ) : !isLoaded ? (
                <div className="text-xs text-foreground-secondary">Checking session...</div>
              ) : !isSignedIn ? (
                <div className="space-y-3">
                  <p className="text-xs text-foreground-secondary">
                    Sign in or create an account with <span className="font-mono text-foreground">{invitation.email}</span> to accept this invitation.
                  </p>
                  <div className="flex flex-col sm:flex-row gap-2">
                    <Link
                      href={`/signin?redirect_url=${encodeURIComponent(`/invite/${token}`)}`}
                      className="flex-1 py-2.5 px-4 rounded-xl bg-foreground text-canvas text-xs font-medium flex items-center justify-center space-x-2"
                    >
                      <LogIn className="w-4 h-4" />
                      <span>Sign In</span>
                    </Link>
                    <Link
                      href={`/signup?redirect_url=${encodeURIComponent(`/invite/${token}`)}`}
                      className="flex-1 py-2.5 px-4 rounded-xl bg-surface-secondary border border-border text-foreground text-xs font-medium flex items-center justify-center space-x-2"
                    >
                      <span>Create Account</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </Link>
                  </div>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={handleAccept}
                  disabled={accepting}
                  className="w-full py-2.5 px-4 rounded-xl bg-foreground text-canvas text-xs font-medium flex items-center justify-center space-x-2 disabled:opacity-50"
                >
                  <CheckCircle2 className="w-4 h-4" />
                  <span>{accepting ? "Joining Organization..." : `Accept & Join ${invitation.org_name}`}</span>
                </button>
              )}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
