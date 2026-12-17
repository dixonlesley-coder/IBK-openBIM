// AI feature sign-in / setup prompt (replaces legacy paid-feature lock).
// Shown where an AI/vision endpoint returns 402 (api.js puts the detail on error.paidFeature) or when
// Google (Gemini) / Claude sign-in is not active yet.
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { Icon } from "../brand/icons.jsx";
import { useAiAccount } from "../hooks/useAiAccount.js";
import { addFeatureAction, SETTINGS_AI_PATH } from "../lib/aiAccess.js";
import { refreshNow } from "../lib/account.js";
import { startBrowserSignIn } from "../lib/browserSignIn.js";
import { indexLockDetail, indexLocked } from "../lib/planContentGate.js";
import { toast } from "../lib/toast.js";
import "./paidFeatureLocked.css";
import "../styles/account.css";
import { tx } from "../i18n/index.js";

export const SIGNED_OUT_AI = "Sign in with Google or Claude to use Gemini & Claude.";

export const PAID_FEATURE_INFO = {
  plan_indexer: { name: "Plan Indexer", title: tx("Plan Indexer"),
    unlocks: "The local Plan Indexer reads schedules, rooms, tags, callouts and specifications right on this computer." },
  hosted_models: { name: "Google Gemini & Claude", title: tx("Sign in with Google or Claude"),
    unlocks: "The assistant and AI vision features run on Gemini or Claude via browser sign-in (or Google Cloud Vertex AI). To use your own AI subscription via MCP instead, connect your agent under Settings › Account & AI." },
  mail_ingestion: { name: "Google Gemini & Claude", title: tx("Sign in with Google or Claude"),
    unlocks: "Sign in with Google or Claude so the app reads your connected mailbox, filing bid invites, addenda and RFI replies to the right job on its own." },
  teams: { name: "Teams", title: tx("Teams"),
    unlocks: "Teams lets everyone in your company work on the same projects together, live." },
  cloud_backup: { name: "Google Drive Backup", title: tx("Connect Google Drive Backup"),
    unlocks: "Sign in with Google in Settings › Account & AI to back up your workspace directly to IBK-openBIM Backups in Google Drive." },
};

/** The 402 sign-in / feature detail an API error carries, or null. */
export const paidFeatureOf = (error) => (error && typeof error === "object" && error.paidFeature) || null;

/** The plan index summary says the Plan Indexer is not active. */
export const indexerLocked = (index) => indexLocked(index);
export { indexLockDetail };

/** Action for a feature that needs Google (Gemini) or Claude sign-in. */
export function AddFeatureAction({ feature, view: given = null, label, className = "ot-btn ot-btn-primary", signedIn: hint }) {
  const live = useAiAccount();
  const nav = useNavigate();
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const ai = given || live;
  const info = PAID_FEATURE_INFO[feature] || { title: tx("Open Account & AI") };
  const view = typeof hint === "boolean" && !ai.loaded ? { ...ai, signed_in: hint } : ai;
  const act = addFeatureAction(view, feature);
  if (act.kind === "sign_in") return (
    <button type="button" className={`${className} locked-cta`} data-locked-feature={feature} title={err || undefined} disabled={busy}
      onClick={() => {
        setErr(""); setBusy(true);
        startBrowserSignIn("google").then((reply) => {
          if (reply?.mode === "pending_browser") nav(SETTINGS_AI_PATH);
        }).catch((e) => {
          setErr(e?.message || "");
          nav(SETTINGS_AI_PATH);
        }).finally(() => setBusy(false));
      }}>
      {label || tx("Sign in with Google")}</button>
  );
  const text = label || (feature === "hosted_models" ? tx("Choose Google Cloud project") : info.title);
  return <Link className={`${className} locked-cta`} data-locked-feature={feature} to={act.href || SETTINGS_AI_PATH}><Icon name="sparkle" size={14} />{text}</Link>;
}

/** Inline Plan Indexer note (no-op when local Plan Indexer is active). */
export function PlanIndexerNote() {
  return null;
}

export function notePlanIndexer(text, kind = "action") {
  toast(text || tx("That isn't available yet. Measuring and counting by hand keep working."), { tone: "info", key: `plan-indexer-${kind}` });
}
const noted = new Set();
export function notePlanIndexerOnce(kind, text) {
  if (noted.has(kind)) return;
  noted.add(kind);
  notePlanIndexer(text, kind);
}

export default function PaidFeatureLocked({ feature, detail = null, compact = false, onClose, className = "" }) {
  const ai = useAiAccount();
  const [checking, setChecking] = useState(false);
  const key = detail?.feature || feature || "hosted_models";
  if (key === "plan_indexer" && !detail) return null;
  const info = PAID_FEATURE_INFO[key] || { name: key, title: tx("Sign in with Google or Claude"), unlocks: "" };
  const signedIn = typeof detail?.signed_in === "boolean" && !ai.loaded ? detail.signed_in : ai.signed_in;
  const aiOut = (key === "hosted_models" || key === "mail_ingestion" || key === "vision") && !signedIn;
  const title = aiOut ? tx("Sign in with Google or Claude to use this AI feature") : detail?.title || info.title;
  const message = aiOut ? tx("Sign in with Google (Gemini) or Claude in Settings › Account & AI to use this AI feature.") : detail?.message || tx(info.unlocks);
  const check = async () => {
    setChecking(true);
    try { await refreshNow(); } finally { setChecking(false); }
  };
  return (
    <section className={`pf-locked${compact ? " is-compact" : ""}${className ? ` ${className}` : ""}`} role="region"
      aria-labelledby={`pf-locked-${key}`} data-paid-feature-locked={key}>
      <div className="pf-locked-head">
        <Icon name="sparkle" size={16} />
        <h2 id={`pf-locked-${key}`}>{title}</h2>
        {onClose && <button type="button" className="pf-locked-x" aria-label={tx("Close")} onClick={onClose}>×</button>}
      </div>
      {message && <p>{message}</p>}
      {ai.error === "unreachable" && <p className="pf-locked-note" role="status">{tx("AI status can't be reached right now. Check again in a moment.")}</p>}
      <div className="pf-locked-actions">
        <AddFeatureAction feature={key} signedIn={signedIn} />
        <button type="button" className="ot-btn" onClick={check} disabled={checking}>{checking ? tx("Checking…") : tx("Check again")}</button>
      </div>
    </section>
  );
}
