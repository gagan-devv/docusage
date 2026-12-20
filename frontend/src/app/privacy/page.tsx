import Link from "next/link";

export const metadata = {
  title: "Privacy Policy | Docusage",
  description: "Privacy Policy for the Docusage contract-compliance platform.",
};

export default function PrivacyPolicyPage() {
  return (
    <main className="min-h-screen bg-canvas text-foreground py-12 px-4 sm:px-6 lg:px-8">
      <div className="max-w-3xl mx-auto space-y-8 bg-surface border border-border rounded-2xl p-6 sm:p-10 shadow-sm">
        <header className="space-y-2 border-b border-border pb-6">
          <p className="text-xs font-mono uppercase tracking-wider text-foreground-muted">
            Docusage Legal &amp; Compliance
          </p>
          <h1 className="text-2xl sm:text-3xl font-semibold tracking-tight">
            Privacy Policy
          </h1>
          <p className="text-xs text-foreground-secondary font-mono">
            Effective Date: December 20, 2026
          </p>
        </header>

        <section className="space-y-3 text-sm leading-relaxed text-foreground-secondary">
          <h2 className="text-base font-semibold text-foreground">
            1. Overview
          </h2>
          <p>
            Docusage (&ldquo;we&rdquo;, &ldquo;our&rdquo;, or &ldquo;us&rdquo;)
            provides an AI-assisted contract analysis and policy compliance
            workbench. This Privacy Policy explains what data we collect when
            you sign in, upload contracts, configure compliance policies, or use
            our APIs, and how that data is processed and protected.
          </p>
        </section>

        <section className="space-y-3 text-sm leading-relaxed text-foreground-secondary">
          <h2 className="text-base font-semibold text-foreground">
            2. Information We Collect
          </h2>
          <ul className="list-disc pl-5 space-y-1.5">
            <li>
              <strong className="text-foreground">Account &amp; Identity Data:</strong>{" "}
              Authentication is handled by Clerk (including Google OAuth when
              selected). We receive your Clerk user identifier, name, email
              address, and optional profile metadata (such as title,
              department, timezone, and avatar URL) to provision your personal
              and organization workspaces.
            </li>
            <li>
              <strong className="text-foreground">Contracts, Policies &amp; Audit Results:</strong>{" "}
              Documents you upload, extracted clause text, vector embeddings,
              policy rules, and human-in-the-loop review decisions are stored
              scoped to your organization workspace.
            </li>
            <li>
              <strong className="text-foreground">Provider Credentials:</strong>{" "}
              If you configure an external AI provider (such as Google Gemini,
              OpenAI, or Anthropic), your API key is encrypted at rest using
              application-level symmetric encryption and never returned in
              plaintext.
            </li>
            <li>
              <strong className="text-foreground">Operational Telemetry:</strong>{" "}
              Standard HTTP request metrics, background job status, and audit
              logs used to maintain reliability and security.
            </li>
          </ul>
        </section>

        <section className="space-y-3 text-sm leading-relaxed text-foreground-secondary">
          <h2 className="text-base font-semibold text-foreground">
            3. How We Use Information
          </h2>
          <ul className="list-disc pl-5 space-y-1.5">
            <li>Authenticate your session and enforce workspace RBAC permissions.</li>
            <li>Ingest, index, and evaluate contracts against your configured policies.</li>
            <li>Send prompts and document excerpts to the AI model provider you select (or run locally when configured for offline/Ollama models).</li>
            <li>Prevent abuse, enforce tenant isolation, and monitor service health.</li>
          </ul>
        </section>

        <section className="space-y-3 text-sm leading-relaxed text-foreground-secondary">
          <h2 className="text-base font-semibold text-foreground">
            4. Storage, Subprocessors &amp; Security
          </h2>
          <p>
            Application data and vector indexes are stored in PostgreSQL
            (with pgvector), uploaded contract binaries may be stored in
            Cloudflare R2 or local encrypted storage, and authentication is
            managed via Clerk. All external traffic is served over HTTPS/TLS,
            and workspace data is isolated by organization ID.
          </p>
        </section>

        <section className="space-y-3 text-sm leading-relaxed text-foreground-secondary">
          <h2 className="text-base font-semibold text-foreground">
            5. Data Retention &amp; Deletion
          </h2>
          <p>
            You can delete contracts, policies, and provider credentials from
            within your workspace at any time. Deleting a contract removes its
            stored clauses, parent sections, and analysis threads. To request
            full account deletion, contact the workspace administrator or reach
            out via the project repository.
          </p>
        </section>

        <footer className="pt-6 border-t border-border flex items-center justify-between text-xs text-foreground-muted">
          <span>Docusage Contract Compliance Engine</span>
          <Link href="/signin" className="text-foreground hover:underline">
            Back to Sign In
          </Link>
        </footer>
      </div>
    </main>
  );
}
