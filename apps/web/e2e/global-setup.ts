import type { FullConfig } from "@playwright/test";

// The browser tests need the web server and, behind it, a local API (the ask-a-question test writes to it).
export default async function setup(config: FullConfig) {
  const response = await fetch(`${config.projects[0]?.use.baseURL ?? ""}/api/question-requests`).catch(() => null);
  if (!response?.ok) throw new Error(`Browser test API unavailable: HTTP ${response?.status ?? "no answer"}`);
}
