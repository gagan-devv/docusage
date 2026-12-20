"use client";

import { SignIn } from "@clerk/nextjs";
import { Logo } from "@/components/layout/Logo";
import { ThemeToggle } from "@/components/theme/ThemeToggle";

export default function LoginPage() {
  return (
    <div className="min-h-screen bg-canvas text-foreground flex flex-col justify-center items-center p-4 relative transition-colors duration-150">
      <div className="absolute top-4 right-4">
        <ThemeToggle />
      </div>
      <div className="mb-6">
        <Logo />
      </div>
      <SignIn path="/signin" routing="path" signUpUrl="/signup" />
    </div>
  );
}
