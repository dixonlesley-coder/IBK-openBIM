// Screenshots of the onboarding pieces: the sample project's recorded, cited Assistant answers and a citation
// opened on the sheet.
// Run from the repo root: node e2e/onboarding-sample-shots.mjs  (OTP_E2E_SHOTS: where the PNGs go)
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { randomBytes } from "node:crypto";

const require = createRequire(import.meta.url);
const ROOT = resolve(new URL("..", import.meta.url).pathname);
const PY = process.env.OTP_PYTHON || "python3";
const SHOTS = process.env.OTP_E2E_SHOTS || join(ROOT, "e2e-shots", "onboarding");
const { chromium } = require("playwright");
mkdirSync(SHOTS, { recursive: true });

function start(cmd, args, env, marker) {
  const child = spawn(cmd, args, { cwd: ROOT, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  return new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error(`${args.join(" ")} did not start:\n${log.slice(-2000)}`)), 90_000);
    const read = (b) => { log += b.toString(); const m = log.match(marker); if (m) { clearTimeout(timer); ok({ child, value: m[1] }); } };
    child.stdout.on("data", read); child.stderr.on("data", read);
    child.on("exit", (code) => { clearTimeout(timer); fail(new Error(`exited ${code}:\n${log.slice(-2000)}`)); });
  });
}

const workspace = mkdtempSync(join(tmpdir(), "otp-onboarding-"));
const noProxy = { NO_PROXY: "127.0.0.1,localhost", no_proxy: "127.0.0.1,localhost" };
process.env.OTP_LOCAL_TOKEN = randomBytes(24).toString("hex");
await import("./lib/local_token.mjs");
const app = await start(PY, ["backend/local_server.py", "--port", "0", "--log-level", "warning"], {
  ...noProxy, OTP_LOCAL: "1", OTP_REQUIRE_SIGN_IN: "0", OTP_LOCAL_TOKEN: process.env.OTP_LOCAL_TOKEN, SPLINE_WORKSPACE: workspace,
  SPLINE_SESSION_SECRET: randomBytes(24).toString("hex"), OTP_SECRET_KEY: randomBytes(16).toString("hex"),
}, /OTP_LOCAL_PORT=(\d+)/);
const APP = `http://127.0.0.1:${app.value}`;
const json = async (method, path, body) => (await fetch(APP + path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined })).json();

const browser = await chromium.launch();
try {
  for (let i = 0; i < 60; i++) { try { if ((await fetch(`${APP}/api/account`)).ok) break; } catch { /* booting */ } await new Promise((r) => setTimeout(r, 500)); }
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2,
    extraHTTPHeaders: { "X-OTP-Local-Token": process.env.OTP_LOCAL_TOKEN } });
  await ctx.addInitScript(() => { try { localStorage.setItem("spline_tour_seen", "1"); } catch { /* storage blocked */ } });
  const page = await ctx.newPage();
  await json("POST", "/api/settings", { trades_in_scope: ["flooring"] });
  const made = await json("POST", "/api/demo/reset");
  if (!made.ok) throw new Error("no sample: " + JSON.stringify(made));

  // 1. the sample project, its Assistant open on the recorded answers
  await page.goto(APP + "/projects/demo-tour");
  await page.waitForTimeout(3000);
  const launcher = page.locator('[data-tour="assistant"]');
  if (await launcher.count()) await launcher.click();
  await page.getByTestId("assistant-sample-banner").waitFor({ timeout: 30_000 });
  await page.getByText("What's on the takeoff").first().waitFor({ timeout: 30_000 });
  await page.waitForTimeout(1500);
  await page.screenshot({ path: join(SHOTS, "01-sample-assistant.png") });

  // 2. a citation opened: the source on the sheet
  const cite = page.locator(".as-cite-inline").first();
  if (await cite.count()) {
    await cite.click();
    await page.waitForTimeout(2500);
    await page.screenshot({ path: join(SHOTS, "02-citation-on-the-sheet.png") });
  }
  console.log("SHOTS=" + SHOTS);
} finally {
  await browser.close();
  app.child.kill();
}
