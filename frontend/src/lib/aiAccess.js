// AI sign-in readiness and Settings › Account & AI routing helpers.
// Pure module (no React, no fetch) so Node tests can import it directly.

export const SETTINGS_AI_PATH = "/settings#account-ai";

/** Route to configure AI sign-in or Google Drive Backup. */
export function aiSettingsPath() {
  return SETTINGS_AI_PATH;
}

/** Active Google Gemini / Claude sign-in readiness from useAiAccount / /api/ai/extensions. */
export function getAiAccess(view) {
  const visionReady = Boolean(
    view?.visionReady || view?.vision_ready || view?.features?.hosted_models || view?.hosted_models,
  );
  const signedIn = Boolean(view?.signed_in || view?.signedIn);
  const provider = String(view?.provider || view?.account?.provider || "");
  const state = String(
    view?.state || (signedIn ? (visionReady ? "ready" : "needs_project") : "signed_out"),
  );
  return { visionReady, signedIn, state, provider };
}

/** Whether Google Gemini or Claude is ready for in-app AI (assistant, AI reviews, vision takeoff). */
export const hostedModelsReady = (view) => getAiAccess(view).visionReady;

/** Local workspace configuration is available to signed-in users (or admins when gated). */
export function canAddFeatures(view) {
  if (!view || !(view.signed_in || view.signedIn)) return true;
  if (typeof view.can_add_features === "boolean") return view.can_add_features;
  if (typeof view.account?.can_add_features === "boolean") return view.account.can_add_features;
  return true;
}

/** Action for a feature that needs Google (Gemini) or Claude sign-in. */
export function addFeatureAction(view) {
  const { signedIn } = getAiAccess(view);
  return {
    kind: signedIn ? "setup" : "sign_in",
    disabled: false,
    href: SETTINGS_AI_PATH,
    title: "",
  };
}
