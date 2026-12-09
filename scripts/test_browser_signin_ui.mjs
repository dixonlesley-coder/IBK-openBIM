// Wave 10 Track C tests:
// 1. api.js routes & payloads for browserSignIn, cliAuthStatus/SubmitCode/Cancel, and antigravityStatus/Connect.
// 2. browserSignIn.js imports cleanly under Node with zero DOM; pure reducers + controller lifecycle
//    (signed_in, oauth_url, pending_browser polling without double-opening browser, verification code submit, cancel, error).
// 3. AccountAiTab.jsx, Assistant.jsx, AccountChip.jsx, and PaidFeatureLocked.jsx wiring & SSR smoke checks.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { apiWithHeaders } from "../frontend/src/api.js";
import {
  accountAuthProvider,
  accountProviderLabel,
  accountRequiresProject,
  createBrowserSignInController,
  isPendingJobState,
  isTerminalJobState,
  reduceCliAuthStatus,
  reduceSignInStartReply,
  resetBrowserSignInStoreForTests,
  shouldShowCodeInput,
} from "../frontend/src/lib/browserSignIn.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const src = (p) => readFileSync(path.join(root, "frontend", "src", p), "utf8");

// ── 1. api.js endpoint contracts ───────────────────────────────────────────────────────────────────────────
{
  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, method: init?.method || "GET", body: init?.body ? JSON.parse(init.body) : null });
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  try {
    const client = apiWithHeaders({});
    await client.browserSignIn("claude", { force_browser: true });
    await client.cliAuthStatus("job/123");
    await client.cliAuthSubmitCode("job/123", "code-xyz");
    await client.cliAuthCancel("job/123");
    await client.antigravityStatus();
    await client.antigravityConnect();

    assert.deepEqual(calls, [
      { url: "/api/account/browser-signin", method: "POST", body: { provider: "claude", force_browser: true } },
      { url: "/api/account/cli-auth/status?job_id=job%2F123", method: "GET", body: null },
      { url: "/api/account/cli-auth/code", method: "POST", body: { job_id: "job/123", code: "code-xyz" } },
      { url: "/api/account/cli-auth/cancel", method: "POST", body: { job_id: "job/123" } },
      { url: "/api/mcp/connect/antigravity", method: "GET", body: null },
      { url: "/api/mcp/connect/antigravity", method: "POST", body: {} },
    ]);
  } finally {
    globalThis.fetch = origFetch;
  }
}

// ── 2. Pure state helpers ──────────────────────────────────────────────────────────────────────────────────
assert.equal(isPendingJobState("starting"), true);
assert.equal(isPendingJobState("installing"), true);
assert.equal(isPendingJobState("waiting_browser"), true);
assert.equal(isPendingJobState("signed_in"), false);
assert.equal(isTerminalJobState("signed_in"), true);
assert.equal(isTerminalJobState("error"), true);
assert.equal(isTerminalJobState("cancelled"), true);
assert.equal(isTerminalJobState("waiting_browser"), false);

assert.equal(shouldShowCodeInput(null), false);
assert.equal(shouldShowCodeInput({ state: "starting" }), false);
assert.equal(shouldShowCodeInput({ state: "installing" }), false);
assert.equal(shouldShowCodeInput({ state: "waiting_browser", awaiting_code: false }), true);
assert.equal(shouldShowCodeInput({ state: "waiting_browser", awaiting_code: true }), true);
assert.equal(shouldShowCodeInput({ state: "signed_in" }), false);

assert.equal(accountAuthProvider({ profile: { source: "claude_cli" } }), "claude");
assert.equal(accountAuthProvider({ profile: { source: "antigravity_cli" } }), "google");
assert.equal(accountAuthProvider({ profile: { auth_provider: "claude" } }), "claude");

assert.equal(accountRequiresProject({ profile: { source: "antigravity_cli" }, google: { requires_project: false } }), false);
assert.equal(accountRequiresProject({ profile: { source: "claude_cli" }, google: { requires_project: false } }), false);
assert.equal(accountRequiresProject({ profile: { source: "google_oauth" }, google: { requires_project: true } }), true);
assert.equal(accountRequiresProject({ profile: { source: "gcloud_adc" } }), true);

assert.equal(accountProviderLabel({ source: "claude_cli" }), "Claude");
assert.equal(accountProviderLabel({ source: "antigravity_cli" }), "Google (Gemini)");
assert.equal(accountProviderLabel({ source: "google_oauth" }), "Google Cloud Vertex AI");

// reduceSignInStartReply modes
assert.equal(reduceSignInStartReply({ mode: "signed_in", provider: "claude", via: "claude_cli" }).action, "signed_in");
assert.equal(
  reduceSignInStartReply({ mode: "oauth_url", provider: "google", authorize_url: "https://accounts.google.com/o/oauth2/v2/auth" }).action,
  "oauth_url",
);
assert.equal(
  reduceSignInStartReply({ mode: "oauth_url", provider: "google", authorize_url: "javascript:alert(1)" }).action,
  "error",
);
const pollStart = reduceSignInStartReply({
  mode: "pending_browser",
  provider: "google",
  via: "antigravity_cli",
  job_id: "j1",
  state: "starting",
  message: "Opening Google Sign-In in your browser…",
});
assert.equal(pollStart.action, "poll");
assert.equal(pollStart.activeJob.job_id, "j1");

// reduceCliAuthStatus transitions
const s1 = reduceCliAuthStatus({
  job_id: "j1",
  provider: "claude",
  state: "waiting_browser",
  authorize_url: "https://claude.ai/oauth/authorize?state=1",
  awaiting_code: true,
}, pollStart.activeJob);
assert.equal(s1.shouldContinuePolling, true);
assert.equal(s1.hasNewAuthorizeUrl, true);
const s2 = reduceCliAuthStatus({
  job_id: "j1",
  provider: "claude",
  state: "waiting_browser",
  authorize_url: "https://claude.ai/oauth/authorize?state=1",
  awaiting_code: true,
}, s1.job);
assert.equal(s2.hasNewAuthorizeUrl, false);
const s3 = reduceCliAuthStatus({ job_id: "j1", provider: "claude", state: "signed_in" }, s2.job);
assert.equal(s3.shouldContinuePolling, false);
assert.equal(s3.isSignedIn, true);

// ── 3. Controller async lifecycles ─────────────────────────────────────────────────────────────────────────
// 3a. Instant signed_in
{
  resetBrowserSignInStoreForTests();
  let acctRefreshes = 0;
  let kaRefreshes = 0;
  const ctrl = createBrowserSignInController({
    apiClient: { browserSignIn: async () => ({ mode: "signed_in", provider: "google", via: "antigravity_cli", account: {} }) },
    openUrl: async () => { throw new Error("should not open browser"); },
    refreshAcct: async () => { acctRefreshes++; },
    refreshKa: async () => { kaRefreshes++; },
  });
  const res = await ctrl.start("google");
  assert.equal(res.mode, "signed_in");
  assert.equal(acctRefreshes, 1);
  assert.equal(kaRefreshes, 1);
}

// 3b. oauth_url opens external URL once
{
  resetBrowserSignInStoreForTests();
  const opened = [];
  const ctrl = createBrowserSignInController({
    apiClient: { browserSignIn: async () => ({ mode: "oauth_url", provider: "google", authorize_url: "https://accounts.google.com/auth?x=1" }) },
    openUrl: async (u) => { opened.push(u); },
    refreshAcct: async () => {},
    refreshKa: async () => {},
  });
  await ctrl.start("google");
  assert.deepEqual(opened, ["https://accounts.google.com/auth?x=1"]);
  resetBrowserSignInStoreForTests();
}

// 3c. pending_browser polls without double-opening external browser, submits code, finishes signed_in
{
  resetBrowserSignInStoreForTests();
  const opened = [];
  const submitted = [];
  let pollCount = 0;
  let acctRefreshes = 0;
  let kaRefreshes = 0;
  const ctrl = createBrowserSignInController({
    pollMs: 10,
    apiClient: {
      browserSignIn: async () => ({
        mode: "pending_browser",
        provider: "claude",
        via: "claude_cli",
        job_id: "job-claude-1",
        state: "starting",
        message: "Opening Claude Sign-In in your browser…",
        authorize_url: "",
        awaiting_code: false,
      }),
      cliAuthStatus: async (jobId) => {
        assert.equal(jobId, "job-claude-1");
        pollCount++;
        if (submitted.length === 0) {
          return {
            job_id: jobId,
            provider: "claude",
            state: "waiting_browser",
            message: "Complete Claude Sign-In in your browser…",
            authorize_url: "https://claude.ai/oauth/authorize?foo=bar",
            awaiting_code: true,
          };
        }
        return {
          job_id: jobId,
          provider: "claude",
          state: "signed_in",
          message: "Signed in",
        };
      },
      cliAuthSubmitCode: async (jobId, code) => {
        submitted.push({ jobId, code });
        return { job_id: jobId, provider: "claude", state: "waiting_browser", message: "Verifying…" };
      },
      cliAuthCancel: async () => ({ state: "cancelled" }),
    },
    openUrl: async (u) => { opened.push(u); },
    refreshAcct: async () => { acctRefreshes++; },
    refreshKa: async () => { kaRefreshes++; },
  });
  await ctrl.start("claude");
  await new Promise((r) => setTimeout(r, 25));
  assert.equal(opened.length, 0, "pending_browser must not double-open system browser automatically");
  ctrl.setCodeInput("abc-123");
  await ctrl.submitCode();
  assert.deepEqual(submitted, [{ jobId: "job-claude-1", code: "abc-123" }]);
  await new Promise((r) => setTimeout(r, 40));
  assert.equal(acctRefreshes, 1);
  assert.equal(kaRefreshes, 1);
}

// 3d. cancel stops polling and invokes cliAuthCancel
{
  resetBrowserSignInStoreForTests();
  const cancelled = [];
  const ctrl = createBrowserSignInController({
    pollMs: 15,
    apiClient: {
      browserSignIn: async () => ({
        mode: "pending_browser",
        provider: "google",
        job_id: "job-cancel-1",
        state: "waiting_browser",
        message: "Waiting…",
      }),
      cliAuthStatus: async () => ({ job_id: "job-cancel-1", provider: "google", state: "waiting_browser" }),
      cliAuthCancel: async (id) => { cancelled.push(id); return { state: "cancelled" }; },
    },
    openUrl: async () => {},
    refreshAcct: async () => {},
    refreshKa: async () => {},
  });
  await ctrl.start("google");
  await ctrl.cancel();
  assert.deepEqual(cancelled, ["job-cancel-1"]);
}

// ── 4. UI wiring invariants ────────────────────────────────────────────────────────────────────────────────
{
  const accountTab = src("components/AccountAiTab.jsx");
  assert.match(accountTab, /data-testid="aa-signin-google"/);
  assert.match(accountTab, /data-testid="aa-signin-claude"/);
  assert.match(accountTab, /data-testid="aa-browser-auth-pending"/);
  assert.match(accountTab, /Open sign-in page in browser/);
  assert.match(accountTab, /Paste verification code from browser \(if shown\)/);
  assert.match(accountTab, /Submit code/);
  assert.match(accountTab, /Advanced: Google Cloud Vertex AI Project & Custom OAuth Client ID/);
  assert.doesNotMatch(accountTab, /if \(!cfg\.oauth_configured && !cfg\.local_cli\?\.available\) setOauthOpen\(true\)/);
  assert.match(accountTab, /data-testid="aa-antigravity-connect"/);
  assert.match(accountTab, /aa-agent-bundled-agy/);
  // AntigravityCard appears before ClaudeDesktopCard inside .aa-connect
  const connectIdx = accountTab.indexOf('<div className="aa-connect">');
  assert.ok(connectIdx > 0);
  const agyIdx = accountTab.indexOf("<AntigravityCard", connectIdx);
  const claudeIdx = accountTab.indexOf("<ClaudeDesktopCard", connectIdx);
  assert.ok(agyIdx > connectIdx && agyIdx < claudeIdx, "AntigravityCard must be first in .aa-connect");

  const assistant = src("components/assistant/Assistant.jsx");
  assert.match(assistant, /data-testid="assistant-signin-google"/);
  assert.match(assistant, /data-testid="assistant-signin-claude"/);
  assert.match(assistant, /data-testid="assistant-browser-auth-pending"/);
  assert.doesNotMatch(assistant, /oauth_client_missing/);

  const chip = src("components/AccountChip.jsx");
  assert.match(chip, /startBrowserSignIn\("google"\)/);
  assert.doesNotMatch(chip, /oauth_configured === false/);

  const locked = src("components/PaidFeatureLocked.jsx");
  assert.match(locked, /startBrowserSignIn\("google"\)/);
  assert.doesNotMatch(locked, /\bstartSignIn\(/);
}

console.log("browser signin UI: all passed");
