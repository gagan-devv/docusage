import { NextResponse } from "next/server";
import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";

const isPublicRoute = createRouteMatcher([
  "/signin(.*)",
  "/signup(.*)",
  "/invite(.*)",
  "/logout(.*)",
  "/privacy(.*)",
  "/__clerk(.*)",
]);

function isQaAuthBypassEnabled(): boolean {
  return (
    process.env.NEXT_PUBLIC_QA_AUTH_BYPASS === "1" &&
    process.env.ENVIRONMENT !== "production" &&
    process.env.NEXT_PUBLIC_ENVIRONMENT !== "production"
  );
}

const clerkAuthMiddleware = clerkMiddleware(
  async (auth, request) => {
    if (!isPublicRoute(request)) {
      await auth.protect();
    }
  },
  {
    signInUrl: "/signin",
    signUpUrl: "/signup",
    frontendApiProxy: { enabled: true },
  },
);

export default function middleware(
  ...args: Parameters<typeof clerkAuthMiddleware>
) {
  if (isQaAuthBypassEnabled()) {
    return NextResponse.next();
  }
  return clerkAuthMiddleware(...args);
}

export const config = {
  matcher: [
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)(.*)",
    "/__clerk/:path*",
  ],
};
