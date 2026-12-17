// Pure helpers for grouping, resolving, and formatting selectable AI models in the Assistant composer.

export function groupAvailableModels(status) {
  const models = Array.isArray(status?.models) ? status.models : [];
  if (!models.length) return [];

  const agy = [];
  const claudeCli = [];
  const vertexGemini = [];
  const vertexClaude = [];

  for (const raw of models) {
    if (!raw || !raw.id) continue;
    const id = String(raw.id);
    const name = String(raw.name || id);
    const low = id.toLowerCase();
    const family =
      raw.family ||
      (low.includes("claude") || low.includes("sonnet") || low.includes("opus") || low.includes("haiku")
        ? "claude"
        : "gemini");
    const backend =
      raw.backend ||
      (id.includes("@") || low.startsWith("gemini-2.") || low.startsWith("gemini-3")
        ? "vertex"
        : id === "agy-default" ||
            low.startsWith("agy-") ||
            (id.includes("(") && id.includes(")")) ||
            low.startsWith("gemini ")
          ? "antigravity_cli"
          : "claude_cli");
    const item = { id, name, family, backend };
    if (backend === "antigravity_cli") agy.push(item);
    else if (backend === "claude_cli") claudeCli.push(item);
    else if (family === "claude") vertexClaude.push(item);
    else vertexGemini.push(item);
  }

  const groups = [];
  if (agy.length) groups.push({ key: "antigravity_cli", label: "Antigravity", models: agy });
  if (claudeCli.length) groups.push({ key: "claude_cli", label: "Claude", models: claudeCli });
  if (vertexGemini.length) groups.push({ key: "vertex_gemini", label: "Google Gemini (Vertex AI)", models: vertexGemini });
  if (vertexClaude.length) groups.push({ key: "vertex_claude", label: "Anthropic Claude (Vertex AI)", models: vertexClaude });
  return groups;
}

export function resolveSelectedModel(preferredId, status) {
  const models = Array.isArray(status?.models) ? status.models : [];
  if (!models.length) return "";
  const valid = new Set(models.map((m) => m.id));
  if (preferredId && valid.has(preferredId)) return preferredId;
  const assistantJob = (status?.jobs || []).find((j) => j.id === "assistant");
  if (assistantJob?.effective_model && valid.has(assistantJob.effective_model)) {
    return assistantJob.effective_model;
  }
  if (status?.model && valid.has(status.model)) return status.model;
  return models[0]?.id || "";
}

export function shortModelLabel(modelId, models = []) {
  const id = String(modelId || "").trim();
  if (!id) return "";
  const found = (models || []).find((m) => m?.id === id);
  const raw = String(found?.name || id);
  return raw.replace(/\s*\(Vertex AI\)\s*$/i, "").trim();
}
