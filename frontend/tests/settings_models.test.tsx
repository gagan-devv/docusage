import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import React from "react";
import { installFakeFetch, FakeHttpRouter } from "./helpers/fakeFetch";
import { SettingsModal } from "@/components/settings/SettingsModal";
import SettingsPage from "@/app/settings/page";
import { ThemeProvider } from "@/components/theme/ThemeProvider";

const mockPush = vi.fn();
const mockRefresh = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    refresh: mockRefresh,
  }),
  usePathname: () => "/settings",
}));

const PROVIDERS_FIXTURE = {
  providers: [
    {
      id: "openai",
      name: "OpenAI",
      requires_api_key: true,
      llm_models: ["gpt-4o", "gpt-4o-mini"],
      embedding_models: ["text-embedding-3-small"],
    },
    {
      id: "gemini",
      name: "Google Gemini",
      requires_api_key: true,
      llm_models: ["gemini-3.8-flash", "gemini-3.1-flash-lite", "gemini-1.5-pro"],
      embedding_models: ["gemini-embedding-001", "sentence-transformers/all-mpnet-base-v2"],
    },
  ],
};

describe("Settings Gemini model list & stored value preservation", () => {
  let router: FakeHttpRouter;

  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
    router = installFakeFetch();
    router.get("/health", { status: 200, json: { status: "healthy", service: "docusage" } });
    router.get("/auth/me", {
      status: 200,
      json: {
        user: {
          id: "u-1",
          email: "counsel@acme.com",
          name: "Jane Counsel",
          org_id: "org-1",
          role: "Counsel",
          priority: 50,
          is_admin: false,
        },
      },
    });
    router.get("/settings/providers", { status: 200, json: PROVIDERS_FIXTURE });
  });

  afterEach(() => {
    router.restore();
  });

  it("SettingsModal displays updated Gemini models and preserves stored unlisted model values", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 1,
        provider: "gemini",
        selected_llm: "gemini-custom-preview",
        selected_embedding: "gemini-embedding-custom",
        api_key_masked: "gem-***",
        has_api_key: true,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
      },
    });

    render(<SettingsModal isOpen={true} onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByDisplayValue("gemini-custom-preview")).toBeTruthy();
      expect(screen.getByDisplayValue("gemini-embedding-custom")).toBeTruthy();
    });

    expect(screen.getByRole("option", { name: "gemini-3.8-flash" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "gemini-3.1-flash-lite" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "gemini-embedding-001" })).toBeTruthy();
  });

  it("SettingsPage preserves stored unlisted model values instead of resetting to list[0]", async () => {
    router.get("/settings/", {
      status: 200,
      json: {
        id: 1,
        provider: "gemini",
        selected_llm: "gemini-custom-preview",
        selected_embedding: "gemini-embedding-custom",
        api_key_masked: "gem-***",
        has_api_key: true,
        ollama_base_url: "http://localhost:11434",
        is_active: true,
        updated_at: null,
      },
    });

    render(
      <ThemeProvider>
        <SettingsPage />
      </ThemeProvider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue("gemini-custom-preview")).toBeTruthy();
      expect(screen.getByDisplayValue("gemini-embedding-custom")).toBeTruthy();
    });

    expect(screen.getByRole("option", { name: "gemini-3.8-flash" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "gemini-3.1-flash-lite" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "gemini-embedding-001" })).toBeTruthy();
  });
});
