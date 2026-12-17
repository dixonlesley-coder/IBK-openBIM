// Wave 11 Track 3 tests:
// 1. aiAccess.js pure helpers (getAiAccess, hostedModelsReady, addFeatureAction, aiSettingsPath).
// 2. api.js /api/ai/* and cloudBackupSaveSettings contracts + removal of legacy ka/portal/marketplace methods.
// 3. useAiAccount.js /api/ai/extensions & /api/ai/added-models fetch and refresh state.
// 4. Settings.jsx Google Drive Backup & RestoreBackupCard UI wiring + zero legacy billing/Marketplace strings.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { apiWithHeaders, paidFeatureDetail } from "../frontend/src/api.js";
import {
  SETTINGS_AI_PATH,
  addFeatureAction,
  aiSettingsPath,
  canAddFeatures,
  getAiAccess,
  hostedModelsReady,
} from "../frontend/src/lib/aiAccess.js";
import { refreshAiAccount } from "../frontend/src/hooks/useAiAccount.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const src = (p) => readFileSync(path.join(root, "frontend", "src", p), "utf8");

// ── 1. aiAccess.js ─────────────────────────────────────────────────────────────────────────────────────────
assert.equal(SETTINGS_AI_PATH, "/settings#account-ai");
assert.equal(aiSettingsPath("hosted_models"), "/settings#account-ai");
assert.deepEqual(getAiAccess(null), { visionReady: false, signedIn: false, state: "signed_out", provider: "" });
assert.deepEqual(
  getAiAccess({ visionReady: true, signed_in: true, provider: "google_oauth", state: "ready" }),
  { visionReady: true, signedIn: true, state: "ready", provider: "google_oauth" },
);
assert.equal(hostedModelsReady({ visionReady: true }), true);
assert.equal(hostedModelsReady({ features: { hosted_models: true } }), true);
assert.equal(hostedModelsReady({ signed_in: true, visionReady: false }), false);
assert.equal(canAddFeatures({}), true);
assert.deepEqual(addFeatureAction({ signed_in: false }, "hosted_models"), {
  kind: "sign_in",
  disabled: false,
  href: "/settings#account-ai",
  title: "",
});
assert.deepEqual(addFeatureAction({ signed_in: true }, "hosted_models"), {
  kind: "setup",
  disabled: false,
  href: "/settings#account-ai",
  title: "",
});

// ── 2. api.js contracts ────────────────────────────────────────────────────────────────────────────────────
assert.deepEqual(paidFeatureDetail(402, { code: "ai_sign_in_required", feature: "doors" }), {
  code: "ai_sign_in_required",
  feature: "doors",
});
assert.deepEqual(paidFeatureDetail(402, { code: "paid_feature_locked", feature: "hosted_models" }), {
  code: "paid_feature_locked",
  feature: "hosted_models",
});
assert.equal(paidFeatureDetail(500, { code: "ai_sign_in_required" }), null);

{
  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, method: init?.method || "GET", body: init?.body ? JSON.parse(init.body) : null });
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  try {
    const client = apiWithHeaders({});
    for (const removed of [
      "kaAccount",
      "kaAddedModels",
      "ken" + "tuckyExtensions",
      "ken" + "tuckyRefresh",
      "portalInfo",
      "portalOpen",
      "accountWebLink",
      "marketplace",
      "marketplaceStacks",
      "marketplaceBilling",
      "askOwnerForCard",
      "addMarketplaceStack",
    ]) {
      assert.equal(client[removed], undefined, `api.${removed} must be removed`);
    }

    await client.aiAccount();
    await client.aiSignOut();
    await client.aiFirstRunSeen();
    await client.aiExtensions();
    await client.aiAddedModels();
    await client.cloudBackupSaveSettings({ enabled: true, nightly_hour: 3, keep_count: 14 });

    assert.deepEqual(calls, [
      { url: "/api/ai/account", method: "GET", body: null },
      { url: "/api/ai/sign-out", method: "POST", body: null },
      { url: "/api/ai/first-run-seen", method: "POST", body: null },
      { url: "/api/ai/extensions", method: "GET", body: null },
      { url: "/api/ai/added-models", method: "GET", body: null },
      { url: "/api/workspace/cloud-backup/settings", method: "POST", body: { enabled: true, nightly_hour: 3, keep_count: 14 } },
    ]);
  } finally {
    globalThis.fetch = origFetch;
  }
}

// ── 3. useAiAccount.js refreshAiAccount() against /api/ai/extensions & /api/ai/added-models ────────────────
{
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (url === "/api/ai/extensions") {
      return new Response(
        JSON.stringify({
          extensions: ["google_drive_backup", "gmail_ingest", "vision_takeoff", "local_plan_indexer"],
          items: [
            { id: "google_drive_backup", name: "Google Drive Backup", enabled: true },
            { id: "gmail_ingest", name: "Gmail Job-Mail Ingestion", enabled: true },
            { id: "vision_takeoff", name: "Claude / Gemini Vision Takeoff", enabled: true },
            { id: "local_plan_indexer", name: "Local Plan Indexer", enabled: true },
          ],
          vision_ready: true,
          drive_backup_ready: true,
          signed_in: true,
          provider: "google_oauth",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url === "/api/ai/added-models") {
      return new Response(
        JSON.stringify({
          added: { doors: true, windows: true, walls: true, rooms: true, views: true, price_list: true },
          models: [{ id: "doors", name: "Door Detector", available: true }],
          vision_ready: true,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response("{}", { status: 404 });
  };
  try {
    const view = await refreshAiAccount();
    assert.equal(view.visionReady, true);
    assert.equal(view.driveBackupReady, true);
    assert.equal(view.loading, false);
    assert.equal(view.signed_in, true);
    assert.equal(view.provider, "google_oauth");
    assert.equal(view.features.hosted_models, true);
    assert.equal(view.features.plan_indexer, true);
    assert.equal(view.features.cloud_backup, true);
    assert.equal(view.models.length, 1);
    assert.equal(view.extensions.length, 4);
  } finally {
    globalThis.fetch = origFetch;
  }
}

// ── 4. Settings.jsx Google Drive Backup & main.jsx /marketplace redirect ───────────────────────────────────
{
  const settings = src("pages/Settings.jsx");
  assert.match(settings, /tx\("Google Drive Backup"\)/);
  assert.match(settings, /IBK-openBIM Backups/);
  assert.match(settings, /tx\("SHA-256 verified"\)/);
  assert.match(settings, /tx\("Connect Google Drive in Account & AI"\)/);
  assert.match(settings, /api\.cloudBackupSaveSettings/);
  assert.match(settings, /data-cloud-backup-restore=\{b\.id\}/);
  assert.match(settings, /api\.restorePreviewCloud\(requestedCloudId\)/);
  assert.doesNotMatch(settings, /paid add-on|\$1 per extra 25 GB/i);

  const mainJsx = src("main.jsx");
  assert.match(mainJsx, /<Route path="\/marketplace" element=\{<Navigate to="\/settings#account-ai" replace \/>\} \/>/);
  assert.doesNotMatch(mainJsx, /MarketplaceGate/);
}

console.log("test_ai_account_and_drive_ui: all passed");
