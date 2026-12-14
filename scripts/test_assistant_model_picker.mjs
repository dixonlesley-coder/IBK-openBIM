import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  groupAvailableModels,
  resolveSelectedModel,
  shortModelLabel,
} from "../frontend/src/lib/assistantModels.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

// 1. Grouping across signed-in Antigravity, Claude CLI, and Vertex AI pools
const status = {
  model: "agy-default",
  models: [
    { id: "agy-default", name: "Antigravity (Auto)", backend: "antigravity_cli", family: "gemini" },
    { id: "Gemini 4 Neon (High)", name: "Gemini 4 Neon (High)", backend: "antigravity_cli", family: "gemini" },
    { id: "claude-sonnet-4-5", name: "Claude Sonnet 4.5", backend: "claude_cli", family: "claude" },
    { id: "gemini-2.5-pro", name: "Gemini 2.5 Pro (Vertex AI)", backend: "vertex", family: "gemini" },
    { id: "claude-sonnet-4-5@20250929", name: "Claude Sonnet 4.5 (Vertex AI)", backend: "vertex", family: "claude" },
  ],
  jobs: [{ id: "assistant", effective_model: "Gemini 4 Neon (High)" }],
};

const groups = groupAvailableModels(status);
assert.deepEqual(
  groups.map((g) => g.key),
  ["antigravity_cli", "claude_cli", "vertex_gemini", "vertex_claude"]
);
assert.deepEqual(
  groups[0].models.map((m) => m.id),
  ["agy-default", "Gemini 4 Neon (High)"]
);

// 2. Preference fallback order: preferredId -> assistant job effective_model -> status.model -> models[0].id
assert.equal(resolveSelectedModel("claude-sonnet-4-5", status), "claude-sonnet-4-5");
assert.equal(resolveSelectedModel("missing-model-id", status), "Gemini 4 Neon (High)");
assert.equal(
  resolveSelectedModel("", { ...status, jobs: [] }),
  "agy-default"
);
assert.equal(
  resolveSelectedModel("", { models: status.models, jobs: [], model: "gone" }),
  "agy-default"
);
assert.equal(resolveSelectedModel("anything", { models: [] }), "");

// 3. Compact trigger label strips redundant "(Vertex AI)" suffix
assert.equal(shortModelLabel("gemini-2.5-pro", status.models), "Gemini 2.5 Pro");
assert.equal(shortModelLabel("Gemini 4 Neon (High)", status.models), "Gemini 4 Neon (High)");

// 4. Static wiring verification across Composer, Assistant, CSS, api, and AccountAiTab
const composer = read("frontend/src/components/assistant/Composer.jsx");
for (const sym of [
  "assistant-model-picker",
  "assistant-model-menu",
  "onSelectModel",
  "onRefreshModels",
  "onOpenModelSettings",
]) {
  assert.ok(composer.includes(sym), `Composer.jsx missing ${sym}`);
}

const assistant = read("frontend/src/components/assistant/Assistant.jsx");
for (const sym of [
  "assistantProviderStatus",
  "otp:ai-provider-changed",
  "groupAvailableModels",
  "resolveSelectedModel",
  "model: activeModel",
]) {
  assert.ok(assistant.includes(sym), `Assistant.jsx missing ${sym}`);
}

const css = read("frontend/src/components/assistant/assistant.css");
for (const sym of [".as-model-btn", ".as-model-menu"]) {
  assert.ok(css.includes(sym), `assistant.css missing ${sym}`);
}

const apiJs = read("frontend/src/api.js");
assert.ok(apiJs.includes("?fresh=1"), "api.js missing ?fresh=1 support");

const accountAi = read("frontend/src/components/AccountAiTab.jsx");
assert.ok(
  accountAi.includes("otp:ai-provider-changed"),
  "AccountAiTab.jsx missing otp:ai-provider-changed dispatch"
);

console.log("assistant model picker ok");
