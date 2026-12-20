// Optional Playwright E2E smoke test for Fog Mode frontend.
// Usage:
//   npm install -D playwright && npx playwright install chromium
//   APP_URL=http://localhost:8000 node tests/e2e/smoke.spec.mjs

import assert from "node:assert/strict";
import { chromium } from "playwright";

const APP_URL = process.env.APP_URL || "http://localhost:8000";

const browser = await chromium.launch();
const page = await browser.newPage();
const consoleErrors = [];
const failedRequests = [];

page.on("console", (msg) => {
  if (msg.type() === "error") consoleErrors.push(msg.text());
});
page.on("requestfailed", (req) => {
  failedRequests.push(`${req.method()} ${req.url()}: ${req.failure()?.errorText}`);
});

try {
  await page.goto(APP_URL, { waitUntil: "networkidle" });
  const title = await page.title();
  assert.match(title, /Fog Mode/i, `Unexpected page title: ${title}`);

  // Open the collapsible simulation demo dropdown before verifying #chart and #chaos.
  const simSummary = page.locator("#simDetails > summary");
  if (await simSummary.count()) await simSummary.click();

  // Verify replay SVG chart and live explanation container exist.
  await page.waitForSelector("#chart", { timeout: 5000 });
  await page.waitForSelector("#liveExplain", { state: "attached", timeout: 5000 });
  const normalSvg = await page.locator("#chart").innerHTML();
  assert.ok(normalSvg.length > 0, "Replay chart #chart rendered empty");

  // Toggle the actual #chaos checkbox and verify the replay chart updates.
  const chaosCheckbox = page.locator("#chaos");
  await chaosCheckbox.waitFor({ state: "visible", timeout: 5000 });
  await chaosCheckbox.check();
  assert.equal(await chaosCheckbox.isChecked(), true, "#chaos checkbox did not toggle on");
  await page.waitForTimeout(300);

  const chaosSvg = await page.locator("#chart").innerHTML();
  assert.notEqual(chaosSvg, normalSvg, "Toggling #chaos did not update replay #chart");

  const replayError = (await page.locator("#replayError").textContent())?.trim() || "";
  assert.equal(replayError, "", `Unexpected #replayError: ${replayError}`);

  assert.equal(consoleErrors.length, 0, `Console errors: ${consoleErrors.join("; ")}`);
  assert.equal(failedRequests.length, 0, `Failed requests: ${failedRequests.join("; ")}`);
  console.log(`Playwright E2E smoke PASSED for ${APP_URL}`);
} finally {
  await browser.close();
}
