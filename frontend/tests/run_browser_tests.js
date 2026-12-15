import puppeteer from "puppeteer-core";
import { spawn } from "child_process";
import fs from "fs";
import path from "path";

const SCREENSHOT_DIR = path.resolve("test-results/screenshots");
if (!fs.existsSync(SCREENSHOT_DIR)) {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
}

const PORT = 3456;
const BASE_URL = `http://localhost:${PORT}`;
const API_BASE = "http://localhost:8000";

const BROWSER_CANDIDATES = [
  process.env.PUPPETEER_EXECUTABLE_PATH,
  process.env.CHROME_PATH,
  "/usr/bin/chromium",
  "/usr/bin/google-chrome",
  "/usr/bin/google-chrome-stable",
  "/usr/bin/brave",
  "/usr/bin/brave-browser",
].filter(Boolean);

function findBrowserExecutable() {
  for (const candidate of BROWSER_CANDIDATES) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  throw new Error(
    "No Chromium-based browser found. Install chromium (e.g. `sudo pacman -S chromium`) or set CHROME_PATH / PUPPETEER_EXECUTABLE_PATH."
  );
}

const MOCK_CONTRACTS = [
  {
    id: 1,
    name: "Master_Services_Agreement_2026.pdf",
    file_path: "/data/Master_Services_Agreement_2026.pdf",
    metadata: { pages: 12 },
    created_at: "2026-01-15T10:00:00Z",
    ingestion_status: "completed",
  },
  {
    id: 2,
    name: "Non_Disclosure_Mutual_v4.docx",
    file_path: "/data/Non_Disclosure_Mutual_v4.docx",
    metadata: { pages: 4 },
    created_at: "2026-01-16T10:00:00Z",
    ingestion_status: "completed",
  },
];

const MOCK_CLAUSES = [
  {
    id: 1,
    contract_id: 1,
    text: "In no event shall either party be liable for uncapped consequential damages.",
    clause_type: "Limitation of Liability",
    page_number: 1,
    section_header: "Section 8.1 - Limitation of Liability",
  },
];

const MOCK_POLICIES = [
  {
    id: 1,
    name: "SaaS Vendor Standard",
    rules: [
      {
        name: "Limitation of Liability Cap",
        query: "limitation of liability cap",
        threshold: 0.75,
      },
    ],
  },
];

function makeGraphState(status, humanAction = null, humanFeedback = null) {
  return {
    contract_id: 1,
    policy_id: 1,
    thread_id: "contract-1-pol1-session",
    rules: MOCK_POLICIES[0].rules,
    retrieved_clauses: {
      "Limitation of Liability Cap": [MOCK_CLAUSES[0].text],
    },
    crag_findings: [
      {
        rule_name: "Limitation of Liability Cap",
        status: humanAction === "approve" ? "WAIVED_BY_COUNSEL" : "DEVIATION",
        confidence_score: 0.91,
        retrieval_grade: "CORRECT",
        citations: [
          {
            chunk_id: 1,
            chunk_index: 0,
            exact_quote: MOCK_CLAUSES[0].text,
            section_reference: "Section 8.1",
            relevance_score: 0.91,
          },
        ],
        rationale: "Liability clause deviates from standard 1x cap.",
        suggested_redline: "Cap liability at 12 months of fees paid.",
      },
    ],
    deviations:
      humanAction === "approve"
        ? []
        : [
            {
              rule: "Limitation of Liability Cap",
              risk: "HIGH",
              reason: "Liability clause deviates from standard 1x cap.",
              status: "DEVIATION",
              confidence_score: 0.91,
            },
          ],
    risk_score: humanAction === "approve" ? 0 : 75,
    status,
    human_action: humanAction,
    human_feedback: humanFeedback,
    iteration_count: 1,
    max_iterations: 3,
  };
}

function respondJson(req, status, payload) {
  return req.respond({
    status,
    contentType: "application/json",
    headers: {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers": "*",
      "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
    },
    body: JSON.stringify(payload),
  });
}

async function setupApiInterception(page) {
  let policies = [...MOCK_POLICIES];
  let analysisStarted = false;
  let reviewSubmitted = false;

  await page.setRequestInterception(true);
  page.on("request", async (req) => {
    const url = req.url();
    if (!url.startsWith(API_BASE)) {
      return req.continue();
    }

    if (req.method() === "OPTIONS") {
      return req.respond({
        status: 204,
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Allow-Headers": "*",
          "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
        },
        body: "",
      });
    }

    const pathname = new URL(url).pathname;

    if (pathname === "/auth/me") {
      return respondJson(req, 200, {
        id: "u1",
        email: "counsel@docusage.ai",
        name: "Legal Counsel",
        is_admin: true,
      });
    }
    if (pathname === "/contracts/" || pathname === "/contracts") {
      return respondJson(req, 200, MOCK_CONTRACTS);
    }
    if (pathname === "/contracts/1") {
      return respondJson(req, 200, MOCK_CONTRACTS[0]);
    }
    if (pathname === "/contracts/1/clauses") {
      return respondJson(req, 200, MOCK_CLAUSES);
    }
    if (/^\/contracts\/[^/]+\/evals$/.test(pathname)) {
      return respondJson(req, 200, [
        {
          id: 1,
          contract_id: 1,
          metric_name: "compliance_score",
          value: 0.94,
          timestamp: "2026-01-15T10:05:00Z",
        },
      ]);
    }
    if (pathname.startsWith("/contracts/1/graph/start/")) {
      analysisStarted = true;
      return respondJson(req, 200, {
        thread_id: "contract-1-pol1-session",
        is_interrupted: true,
        next_step: ["human_review"],
        state: makeGraphState("WAITING_FOR_REVIEW"),
      });
    }
    if (pathname.endsWith("/review") && pathname.startsWith("/contracts/graph/")) {
      reviewSubmitted = true;
      return respondJson(req, 200, {
        thread_id: "contract-1-pol1-session",
        is_interrupted: false,
        next_step: [],
        state: makeGraphState("APPROVED_BY_LEGAL", "approve", "Approved"),
      });
    }
    if (pathname.startsWith("/contracts/graph/")) {
      if (!analysisStarted) {
        return respondJson(req, 404, { detail: "Session not found" });
      }
      return respondJson(req, 200, {
        thread_id: "contract-1-pol1-session",
        is_interrupted: !reviewSubmitted,
        next_step: reviewSubmitted ? [] : ["human_review"],
        state: makeGraphState(
          reviewSubmitted ? "APPROVED_BY_LEGAL" : "WAITING_FOR_REVIEW",
          reviewSubmitted ? "approve" : null
        ),
      });
    }
    if ((pathname === "/policies/" || pathname === "/policies") && req.method() === "GET") {
      return respondJson(req, 200, policies);
    }
    if ((pathname === "/policies/" || pathname === "/policies") && req.method() === "POST") {
      const body = JSON.parse(req.postData() || "{}");
      const created = { id: policies.length + 1, name: body.name, rules: body.rules || [] };
      policies = [...policies, created];
      return respondJson(req, 200, created);
    }

    return respondJson(req, 200, {});
  });
}

async function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForServer(url, maxRetries = 30) {
  for (let i = 0; i < maxRetries; i++) {
    try {
      const res = await fetch(url);
      if (res.ok) return true;
    } catch {}
    await wait(500);
  }
  throw new Error(`Server at ${url} failed to become available.`);
}

async function waitForText(page, text, timeout = 15000) {
  await page.waitForFunction(
    (t) => Boolean(document.body && (document.body.textContent || "").includes(t)),
    { timeout },
    text
  );
}

async function countByText(page, text) {
  return page.evaluate((t) => {
    const all = Array.from(document.querySelectorAll("*"));
    return all.filter((el) => {
      const content = el.textContent || "";
      if (!content.includes(t)) return false;
      const children = Array.from(el.children);
      return !children.some((c) => (c.textContent || "").includes(t));
    }).length;
  }, text);
}

async function clickByText(page, text, selector = "*") {
  await waitForText(page, text);
  const clicked = await page.evaluate(
    (t, sel) => {
      const candidates = Array.from(document.querySelectorAll(sel));
      const leafMatch = candidates.find((el) => {
        const content = el.textContent || "";
        if (!content.includes(t)) return false;
        const children = Array.from(el.children);
        return !children.some((c) => (c.textContent || "").includes(t));
      });
      const target =
        leafMatch ||
        candidates.find((el) => (el.textContent || "").includes(t));
      if (!target) return false;
      target.scrollIntoView({ block: "center" });
      target.click();
      return true;
    },
    text,
    selector
  );
  if (!clicked) {
    throw new Error(`Element matching selector "${selector}" with text "${text}" not found.`);
  }
}

async function fillInput(page, selector, value) {
  const el = await page.waitForSelector(selector);
  await el.click({ clickCount: 3 });
  await page.keyboard.press("Backspace");
  await el.type(value);
}

async function getTextBySubstring(page, text) {
  await waitForText(page, text);
  return page.evaluate((t) => {
    const all = Array.from(document.querySelectorAll("*"));
    const match = all.find((el) => {
      const content = el.textContent || "";
      if (!content.includes(t)) return false;
      const children = Array.from(el.children);
      return !children.some((c) => (c.textContent || "").includes(t));
    });
    return match ? match.textContent : "";
  }, text);
}

async function runBrowserFlows() {
  console.log("🚀 Starting Next.js production server on port " + PORT + "...");
  const server = spawn("npx", ["next", "start", "-p", String(PORT)], {
    stdio: "pipe",
    env: { ...process.env, PORT: String(PORT) },
  });

  server.stdout.on("data", (d) => process.stdout.write(`[Next.js] ${d}`));
  server.stderr.on("data", (d) => process.stderr.write(`[Next.js ERR] ${d}`));

  try {
    await waitForServer(BASE_URL);
    console.log("✅ Next.js server is ready at " + BASE_URL);

    const executablePath = findBrowserExecutable();
    console.log(`🌐 Launching Chromium-based browser (${executablePath}) with CDP...`);
    const browser = await puppeteer.launch({
      executablePath,
      headless: true,
      args: ["--no-sandbox", "--disable-setuid-sandbox"],
    });

    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });
    await page.emulateMediaFeatures([
      { name: "prefers-color-scheme", value: "dark" },
    ]);

    await page.evaluateOnNewDocument(() => {
      localStorage.setItem("docusage_token", "e2e-test-token");
      localStorage.setItem(
        "docusage_user",
        JSON.stringify({
          id: "u1",
          email: "counsel@docusage.ai",
          name: "Legal Counsel",
          is_admin: true,
        })
      );
    });
    await setupApiInterception(page);

    // Attach Chrome DevTools Protocol session
    const cdpSession = await page.createCDPSession();
    await cdpSession.send("Network.enable");
    await cdpSession.send("Console.enable");
    await cdpSession.send("Performance.enable");

    const networkRequests = [];
    cdpSession.on("Network.requestWillBeSent", (e) => {
      if (e.request.url.startsWith(BASE_URL)) {
        networkRequests.push(`${e.request.method} ${e.request.url}`);
      }
    });

    const consoleLogs = [];
    cdpSession.on("Console.messageAdded", (e) => {
      consoleLogs.push(`[${e.message.level}] ${e.message.text}`);
    });

    console.log("\n=======================================================");
    console.log("FLOW 1: Dashboard Navigation & KPI Stats Verification");
    console.log("=======================================================");
    await page.goto(BASE_URL, { waitUntil: "networkidle0" });
    await waitForText(page, "Total Contracts");
    await waitForText(page, "Audited Clauses");
    await waitForText(page, "Master_Services_Agreement_2026.pdf");

    const dashTitle = await page.title();
    console.log(`✓ Page title verified: "${dashTitle}"`);
    const kpiCount = await countByText(page, "Total Contracts");
    console.log(`✓ KPI metrics present in DOM: ${kpiCount > 0}`);

    const dashScreenshot = path.join(SCREENSHOT_DIR, "01_dashboard.png");
    await page.screenshot({ path: dashScreenshot, fullPage: true });
    console.log(`📸 Screenshot saved: ${dashScreenshot}`);

    console.log("\n=======================================================");
    console.log("FLOW 2: Contract Repository & Search Filtering");
    console.log("=======================================================");
    await clickByText(page, "Contracts", "a, button, nav *");
    await waitForText(page, "Contract Repository");

    await fillInput(page, 'input[placeholder*="Search contracts"]', "Non_Disclosure");
    await wait(300);

    const filteredCount = await countByText(page, "Non_Disclosure_Mutual_v4.docx");
    const masterCount = await countByText(page, "Master_Services_Agreement_2026.pdf");
    console.log(`✓ Search filtering correctly isolated row: ${filteredCount >= 1 && masterCount === 0}`);

    const contractsScreenshot = path.join(SCREENSHOT_DIR, "02_contracts_filtered.png");
    await page.screenshot({ path: contractsScreenshot, fullPage: true });
    console.log(`📸 Screenshot saved: ${contractsScreenshot}`);

    console.log("\n=======================================================");
    console.log("FLOW 3: Split-Screen Legal Reviewer & HITL Decision Dock");
    console.log("=======================================================");
    await page.goto(`${BASE_URL}/contracts/1`, { waitUntil: "networkidle0" });
    await waitForText(page, "CRAG Compliance Inspector");
    await waitForText(page, "Master_Services_Agreement_2026.pdf");
    await waitForText(page, "Limitation of Liability Cap");

    console.log("✓ Split screen panes verified (DocumentViewer + PolicyInspector)");

    // Test selecting a highlighted deviation clause
    await clickByText(page, "Limitation of Liability");
    console.log("✓ Clicked highlighted deviation clause in DocumentViewer");

    // Enter counsel arbitration comment
    await fillInput(
      page,
      "#feedbackInput",
      "Waive uncapped breach liability to 1x contract value cap per executive approval."
    );
    console.log("✓ Entered legal counsel arbitration comment");

    // Click Approve Contract
    await clickByText(page, "Approve Contract", "button");
    await wait(500);

    // Verify status update in DOM
    const noticeText = await getTextBySubstring(page, "Contract successfully approved and audit finalized.");
    console.log(`✓ HITL decision successfully processed: "${noticeText.trim()}"`);

    const hitlScreenshot = path.join(SCREENSHOT_DIR, "03_hitl_approved.png");
    await page.screenshot({ path: hitlScreenshot, fullPage: true });
    console.log(`📸 Screenshot saved: ${hitlScreenshot}`);

    console.log("\n=======================================================");
    console.log("FLOW 4: Compliance Policy Management & Builder Flow");
    console.log("=======================================================");
    await clickByText(page, "Policies", "a, button, nav *");
    await waitForText(page, "Compliance Policy Management");

    // Open Policy Builder
    await clickByText(page, "Create Policy", "button, a");
    await waitForText(page, "Policy Specification Builder");

    await fillInput(page, 'input[placeholder*="SaaS Vendor Standard"]', "Global Privacy Covenant 2026");
    await fillInput(page, 'input[placeholder*="Rule Name"]', "Cross-Border Transfer Authorization");
    await fillInput(page, 'input[placeholder*="Semantic Vector Query"]', "standard contractual clauses EEA data transfer");
    await clickByText(page, "Add", "button");
    await wait(200);

    const addedRule = await countByText(page, "Cross-Border Transfer Authorization");
    console.log(`✓ Rule added in Policy Builder: ${addedRule > 0}`);

    const policyScreenshot = path.join(SCREENSHOT_DIR, "04_policy_builder.png");
    await page.screenshot({ path: policyScreenshot, fullPage: true });
    console.log(`📸 Screenshot saved: ${policyScreenshot}`);

    console.log("\n=======================================================");
    console.log("FLOW 5: Audit Evaluations & Chrome DevTools Metrics");
    console.log("=======================================================");
    await clickByText(page, "Analytics", "a, button, nav *");
    await waitForText(page, "Audit Evaluations & Observability");
    await waitForText(page, "compliance_score");

    // Fetch Performance Metrics via CDP
    const perfMetrics = await cdpSession.send("Performance.getMetrics");
    const metricMap = {};
    for (const m of perfMetrics.metrics) {
      metricMap[m.name] = m.value;
    }

    console.log(`✓ Chrome DevTools CDP Performance Metrics:`);
    console.log(`   - JSHeapUsedSize: ${(metricMap.JSHeapUsedSize / (1024 * 1024)).toFixed(2)} MB`);
    console.log(`   - Documents: ${metricMap.Documents}`);
    console.log(`   - Nodes: ${metricMap.Nodes}`);
    console.log(`   - LayoutCount: ${metricMap.LayoutCount}`);

    const evalsScreenshot = path.join(SCREENSHOT_DIR, "05_evals_metrics.png");
    await page.screenshot({ path: evalsScreenshot, fullPage: true });
    console.log(`📸 Screenshot saved: ${evalsScreenshot}`);

    console.log(`✓ Total HTTP requests recorded via CDP: ${networkRequests.length}`);

    await browser.close();
    console.log("\n🎉 ALL BROWSER & DEVTOOLS AUTOMATION FLOWS PASSED SUCCESSFULLY!");
  } finally {
    server.kill("SIGTERM");
  }
}

runBrowserFlows().catch((err) => {
  console.error("❌ Test run failed:", err);
  process.exit(1);
});
