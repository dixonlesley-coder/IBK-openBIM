// Settings › Account & AI: 1-click browser sign-in for Google (Gemini) & Claude, optional Vertex AI
// configuration, Gemini & Claude model selection, connecting your own AI agent through MCP (including 1-click
// Google Antigravity), and privacy settings. Zero API keys are used.
import { useCallback, useEffect, useState } from "react";
import { api } from "../api.js";
import Notice from "./Notice.jsx";
import UsageSetting from "./UsageSetting.jsx";
import { useDesktopUsage } from "../lib/desktopUsage.js";
import { openExternal, refreshAccount, signOut, startSignIn, useAccount } from "../lib/account.js";
import {
  accountAuthProvider,
  accountProviderLabel,
  accountRequiresProject,
  shouldShowCodeInput,
  useBrowserSignIn,
} from "../lib/browserSignIn.js";
import { signedInAs } from "../lib/signedInAs.js";
import { refreshAiAccount, useAiAccount } from "../hooks/useAiAccount.js";
import { useHostedWorkspace } from "../lib/hostedWorkspace.js";
import "../styles/account.css";
import { tx, appLocale } from "../i18n/index.js";
import { Tx } from "../i18n/Tx.jsx";

const VERTEX_LOCATIONS = ["global", "us-central1", "us-east5", "us-east1", "us-west1", "europe-west1", "europe-west4", "asia-southeast1", "asia-northeast1"];

const VERTEX_MODELS = [
  { id: "gemini-2.5-flash", name: "Gemini 2.5 Flash", family: "gemini" },
  { id: "gemini-2.5-pro", name: "Gemini 2.5 Pro", family: "gemini" },
  { id: "gemini-2.5-flash-lite", name: "Gemini 2.5 Flash-Lite", family: "gemini" },
  { id: "gemini-3-flash-preview", name: "Gemini 3 Flash Preview", family: "gemini" },
  { id: "gemini-3.1-pro-preview", name: "Gemini 3.1 Pro Preview", family: "gemini" },
  { id: "claude-sonnet-4-5@20250929", name: "Claude Sonnet 4.5", family: "claude" },
  { id: "claude-opus-4-5@20251101", name: "Claude Opus 4.5", family: "claude" },
  { id: "claude-haiku-4-5@20251001", name: "Claude Haiku 4.5", family: "claude" },
  { id: "claude-3-7-sonnet@20250219", name: "Claude 3.7 Sonnet", family: "claude" },
];

function Section({ id, title, sub, children }) {
  return (
    <section className="ot-card" aria-labelledby={id}>
      <div className="ot-card-head"><div style={{ minWidth: 0 }}><h2 id={id}>{title}</h2>{sub && <p>{sub}</p>}</div></div>
      <div className="ot-card-body">{children}</div>
    </section>
  );
}

function cliLabel(source) {
  if (source === "gcloud_adc" || source === "env_adc") return "gcloud ADC";
  if (source === "gemini_cli") return "Gemini CLI";
  return source || "local CLI";
}

function BrowserAuthPending({ auth }) {
  const job = auth.activeJob;
  if (!job) return null;
  const showCode = shouldShowCodeInput(job);
  return (
    <div className="aa-sub" data-testid="aa-browser-auth-pending" role="status"
      style={{ marginTop: 10, padding: "10px 12px", border: "1px solid var(--ink-faint, #ddd)", borderRadius: 8 }}>
      <div className="aa-row" style={{ justifyContent: "space-between" }}>
        <b>{job.message || tx("Complete sign-in in your browser…")}</b>
        <button type="button" className="ot-btn ot-btn-sm" onClick={() => auth.cancel()}>{tx("Cancel")}</button>
      </div>
      {job.authorize_url && (
        <div className="aa-row">
          <button type="button" className="ot-btn" onClick={() => openExternal(job.authorize_url)}>
            {tx("Open sign-in page in browser")}
          </button>
        </div>
      )}
      {showCode && (
        <div className="aa-row">
          <input
            type="text"
            className="ot-input"
            value={auth.codeInput}
            onChange={(e) => auth.setCodeInput(e.target.value)}
            placeholder={tx("Paste verification code from browser (if shown)")}
            aria-label={tx("Verification code")}
            onKeyDown={(e) => { if (e.key === "Enter" && auth.codeInput.trim()) auth.submitCode(); }}
          />
          <button type="button" className="ot-btn ot-btn-primary" disabled={!auth.codeInput.trim()} onClick={() => auth.submitCode()}>
            {tx("Submit code")}
          </button>
        </div>
      )}
    </div>
  );
}

function AccountCard({ isAdmin, teams }) {
  const view = useAiAccount();
  const hosted = useHostedWorkspace();
  const a = useAccount();
  const [gcfg, setGcfg] = useState(null);
  const [projects, setProjects] = useState([]);
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [projectId, setProjectId] = useState("");
  const [location, setLocation] = useState("global");
  const [oauthOpen, setOauthOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [retry, setRetry] = useState(null);
  const inside = a.state === "signed_in" || a.state === "offline";
  const p = a.profile || {};
  const isClaude = accountAuthProvider(a) === "claude";
  const requiresProject = accountRequiresProject(a);

  const loadGoogle = useCallback(async () => {
    const cfg = await api.googleConfig().catch(() => null);
    if (!cfg) return;
    setGcfg(cfg);
    setClientId(cfg.client_id || "");
    setProjectId(cfg.project_id || cfg.local_cli?.detected_project_id || "");
    setLocation(cfg.location || "global");
    if (inside || cfg.signed_in) {
      api.googleProjects().then((r) => setProjects(r?.projects || [])).catch(() => {});
    } else {
      setProjects([]);
    }
  }, [inside]);

  useEffect(() => { loadGoogle(); }, [loadGoogle, a.state]);

  const auth = useBrowserSignIn({ onSignedIn: () => loadGoogle() });
  const busyProvider = auth.busyProvider;

  const go = async (intent) => {
    setErr(""); setMsg(""); setRetry(null); auth.clearNotice();
    try { await startSignIn(intent); }
    catch (e) {
      setErr(e.message);
      setRetry(e.retryIntent || null);
      if (String(e?.detail?.code || "").startsWith("oauth_client_missing")) setOauthOpen(true);
    }
  };

  const localSignIn = async () => {
    setBusy(true); setErr(""); setMsg(""); setRetry(null); auth.clearNotice();
    try {
      await api.googleLocalSignIn();
      await refreshAccount(true);
      await refreshAiAccount();
      await loadGoogle();
      setMsg(tx("Signed in with local Google credentials."));
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };

  const saveProject = async () => {
    setBusy(true); setErr(""); setMsg(""); auth.clearNotice();
    try {
      await api.saveGoogleConfig({ project_id: projectId.trim(), location });
      await refreshAccount(true);
      await refreshAiAccount();
      await loadGoogle();
      setMsg(tx("Saved Google Cloud project settings."));
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };

  const saveOauth = async (e) => {
    e.preventDefault();
    setBusy(true); setErr(""); setMsg(""); auth.clearNotice();
    try {
      const body = {
        client_id: clientId.trim(),
        project_id: projectId.trim(),
        location,
      };
      if (clientSecret.trim()) body.client_secret = clientSecret.trim();
      await api.saveGoogleConfig(body);
      setClientSecret("");
      await refreshAccount(true);
      await refreshAiAccount();
      await loadGoogle();
      setMsg(tx("Saved Google OAuth settings."));
    } catch (e2) { setErr(e2.message); }
    setBusy(false);
  };

  const locations = gcfg?.locations?.length ? gcfg.locations : VERTEX_LOCATIONS;
  const shownMsg = auth.msg || msg;
  const shownErr = auth.err || err;

  return (
    <Section id="aa-account" title={tx("Google (Gemini) & Claude Sign-In")}
      sub={inside
        ? (isClaude
          ? tx("Signed in with Claude. All in-app AI features run through your Claude account.")
          : tx("Signed in with Google. Gemini, in-app AI features, and Google Drive Backup scope are active with no API keys."))
        : tx("Sign in with your Google account (for Gemini and Google Drive Backup) or your Claude account directly in your browser — no API keys or manual OAuth Client ID setup needed.")}>
      {inside ? (<>
        <dl className="aa-kv" data-testid="aa-who">
          <dt>{tx("Signed in as")}</dt><dd>{signedInAs(p)}</dd>
          <dt>{tx("Provider")}</dt><dd>{accountProviderLabel(p)}</dd>
          {requiresProject ? (<>
            <dt>{tx("Google Cloud project")}</dt>
            <dd>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <div className="aa-row">
                  {projects.length > 0 && (
                    <select className="ot-input" aria-label={tx("Google Cloud project")} value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                      <option value="">{tx("Select a discovered project…")}</option>
                      {projects.map((proj) => (
                        <option key={proj.project_id} value={proj.project_id}>
                          {proj.name ? `${proj.name} (${proj.project_id})` : proj.project_id}
                        </option>
                      ))}
                    </select>
                  )}
                  <input className="ot-input" type="text" placeholder={tx("my-gcp-project-id")} aria-label={tx("Google Cloud project ID")}
                    value={projectId} onChange={(e) => setProjectId(e.target.value)} />
                  <select className="ot-input" aria-label={tx("Vertex AI region")} value={location} onChange={(e) => setLocation(e.target.value)} style={{ flex: "0 1 160px" }}>
                    {locations.map((loc) => <option key={loc} value={loc}>{loc}</option>)}
                  </select>
                  <button type="button" className="ot-btn ot-btn-primary" disabled={busy || !projectId.trim()} onClick={saveProject}>
                    {busy ? tx("Saving…") : tx("Save project")}
                  </button>
                </div>
                {!gcfg?.project_id && (
                  <p className="ot-help" style={{ margin: 0 }}>{tx("Enter or select your Google Cloud project ID above to enable Gemini and Claude on Vertex AI.")}</p>
                )}
              </div>
            </dd>
            <dt>{tx("Authentication")}</dt><dd>{tx("OAuth 2.0 — no API keys stored")}</dd>
          </>) : (<>
            <dt>{tx("Status")}</dt><dd>{tx("Ready — connected via browser sign-in")}</dd>
          </>)}
        </dl>
        {a.state === "offline" && <Notice tone="warn">{tx("Google Cloud can't be reached right now. You keep working on your last known session.")}</Notice>}
        <div className="aa-row" style={{ marginTop: 12 }}>
          {isClaude ? (
            <button type="button" className="ot-btn" data-testid="aa-switch-google" disabled={busy || !!busyProvider}
              onClick={() => auth.start("google")}>
              {busyProvider === "google" ? tx("Signing in with Google…") : tx("Switch to Google (Gemini)")}
            </button>
          ) : (
            <button type="button" className="ot-btn" data-testid="aa-switch-claude" disabled={busy || !!busyProvider}
              onClick={() => auth.start("claude")}>
              {busyProvider === "claude" ? tx("Signing in with Claude…") : tx("Switch to Claude")}
            </button>
          )}
          <button type="button" className="ot-btn" disabled={busy || !!busyProvider} onClick={async () => {
            setBusy(true); setErr(""); setMsg(""); auth.clearNotice();
            try { await signOut(); await refreshAiAccount(); await loadGoogle(); }
            catch (e) { setErr(e.message); }
            setBusy(false);
          }}>{tx("Sign out")}</button>
        </div>
        <BrowserAuthPending auth={auth} />
      </>) : (<>
        {a.state === "not_allowed" && <Notice tone="warn"><b>{tx("Your account can't use this app yet.")}</b> {a.message}</Notice>}
        <div className="aa-row">
          <button type="button" className="ot-btn ot-btn-primary" data-testid="aa-signin-google" disabled={!!busyProvider} onClick={() => auth.start("google")}>
            {busyProvider === "google" ? tx("Signing in with Google…") : tx("Sign in with Google (Gemini)")}
          </button>
          <button type="button" className="ot-btn ot-btn-primary" data-testid="aa-signin-claude" disabled={!!busyProvider} onClick={() => auth.start("claude")}>
            {busyProvider === "claude" ? tx("Signing in with Claude…") : tx("Sign in with Claude")}
          </button>
        </div>
        <BrowserAuthPending auth={auth} />
        <details className="aa-advanced" style={{ marginTop: 12 }} open={oauthOpen} onToggle={(e) => setOauthOpen(e.currentTarget.open)}>
          <summary>{tx("Advanced: Google Cloud Vertex AI Project & Custom OAuth Client ID")}</summary>
          <form onSubmit={saveOauth} style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 10 }}>
            {gcfg?.local_cli?.available && (
              <div className="aa-row">
                <button type="button" className="ot-btn" disabled={busy || !!busyProvider} onClick={localSignIn}>
                  {busy ? tx("Signing in…") : tx("Use local Google / Gemini CLI credentials")}
                </button>
                <span className="ot-help" style={{ margin: 0 }}>
                  {tx("Detected local credentials: {{source}}", { source: cliLabel(gcfg.local_cli.source) })}
                  {gcfg.local_cli.detected_project_id ? ` · ${tx("project {{project}}", { project: gcfg.local_cli.detected_project_id })}` : ""}
                </span>
              </div>
            )}
            <div className="ot-field">
              <label className="ot-label" htmlFor="google-client-id">{tx("Google OAuth Client ID")}</label>
              <input id="google-client-id" className="ot-input" type="text" placeholder="xxxx.apps.googleusercontent.com"
                value={clientId} onChange={(e) => setClientId(e.target.value)} />
              <p className="ot-help">{tx("Desktop App OAuth 2.0 Client ID from Google Cloud Console (no API keys used; includes Google Drive Backup permission).")}</p>
            </div>
            <div className="ot-field">
              <label className="ot-label" htmlFor="google-client-secret">{tx("Google OAuth Client Secret")} <span className="ot-opt">{tx("optional")}</span></label>
              <input id="google-client-secret" className="ot-input" type="password"
                placeholder={gcfg?.has_client_secret ? tx("Saved (leave blank to keep)") : tx("Optional for Desktop OAuth clients")}
                value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} />
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) 180px", gap: 10 }}>
              <div className="ot-field">
                <label className="ot-label" htmlFor="google-project-id">{tx("Default Google Cloud Project ID")}</label>
                <input id="google-project-id" className="ot-input" type="text" placeholder={tx("my-vertex-project")}
                  value={projectId} onChange={(e) => setProjectId(e.target.value)} />
              </div>
              <div className="ot-field">
                <label className="ot-label" htmlFor="google-vertex-location">{tx("Vertex AI Region")}</label>
                <select id="google-vertex-location" className="ot-input" value={location} onChange={(e) => setLocation(e.target.value)}>
                  {locations.map((loc) => <option key={loc} value={loc}>{loc}</option>)}
                </select>
              </div>
            </div>
            <div className="aa-row">
              <button type="submit" className="ot-btn ot-btn-primary" disabled={busy}>{busy ? tx("Saving…") : tx("Save Google OAuth settings")}</button>
              {gcfg?.oauth_configured && (
                <button type="button" className="ot-btn" disabled={busy} onClick={() => go("signin")}>{tx("Sign in with Google OAuth")}</button>
              )}
            </div>
          </form>
        </details>
      </>)}
      {hosted && view.features?.teams && teams}
      {shownMsg && <Notice tone="positive" onClose={() => { setMsg(""); auth.clearNotice(); }}>{shownMsg}</Notice>}
      {shownErr && <Notice tone={retry ? "warn" : "danger"} onClose={() => { setErr(""); setRetry(null); auth.clearNotice(); }}>{shownErr}
        {retry && <> <button type="button" className="ot-btn ot-btn-sm" onClick={() => go(retry)}>{tx("Retry")}</button></>}</Notice>}
    </Section>
  );
}

function jobLabelText(jobId, fallbackLabel) {
  switch (jobId) {
    case "assistant": return tx("Assistant Chat & Takeoff Agent");
    case "plan_indexer": return tx("Plan Indexing & Schedule Extraction");
    case "scale_read": return tx("Auto-Scale & DWG Sheet Verification");
    case "rebar_detail": return tx("Structural Rebar & Detail Extraction");
    case "vision_takeoff": return tx("AI Vision Takeoff");
    case "document_extract": return tx("Specs, Price Lists & Mail Extraction");
    case "reasoning": return tx("Estimate & Scope Reasoning");
    default: return fallbackLabel || jobId;
  }
}

function jobDescText(jobId, fallbackDesc) {
  switch (jobId) {
    case "assistant": return tx("In-app chat assistant, agentic takeoff workflows, and Q&A.");
    case "plan_indexer": return tx("Reading drawing lists, title blocks, rooms, legends, and schedules.");
    case "scale_read": return tx("Reading drawing scales, multi-view detail boxes, and Model-Space sheet frames.");
    case "rebar_detail": return tx("Parsing columns, beams, tie beams, footings, slabs, bar specs, and stirrups.");
    case "vision_takeoff": return tx("Detecting doors, windows, walls, rooms, and sheet views on plans.");
    case "document_extract": return tx("Reading specification manuals, supplier quotes, and job-mail bid documents.");
    case "reasoning": return tx("Normalizing scope, estimating reasoning, and bid assembly decisions.");
    default: return fallbackDesc || "";
  }
}

const FALLBACK_AI_JOBS = [
  "assistant",
  "plan_indexer",
  "scale_read",
  "rebar_detail",
  "vision_takeoff",
  "document_extract",
  "reasoning",
];

function AiModel({ isAdmin }) {
  const a = useAccount();
  const view = useAiAccount();
  const [s, setS] = useState(null);
  const [model, setModel] = useState("gemini-2.5-flash");
  const [customMode, setCustomMode] = useState(false);
  const [customModel, setCustomModel] = useState("");
  const [jobModels, setJobModels] = useState({});
  const [jobCustomMode, setJobCustomMode] = useState({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState({});

  const catalog = s?.models?.length ? s.models : VERTEX_MODELS;
  const geminiModels = catalog.filter((m) => (m.family || (String(m.id).startsWith("claude-") ? "claude" : "gemini")) === "gemini");
  const claudeModels = catalog.filter((m) => (m.family || (String(m.id).startsWith("claude-") ? "claude" : "gemini")) === "claude");

  const syncFromStatus = useCallback((v) => {
    setS(v);
    const current = v.model || "gemini-2.5-flash";
    const list = v.models?.length ? v.models : VERTEX_MODELS;
    const knownIds = new Set(list.map((m) => m.id));
    if (knownIds.has(current)) {
      setModel(current);
      setCustomMode(false);
    } else {
      setModel("__custom__");
      setCustomMode(true);
      setCustomModel(current);
    }
    const nextJobs = {};
    const nextCustom = {};
    const rawJobs = v.job_models || {};
    for (const [jid, mval] of Object.entries(rawJobs)) {
      if (!mval) continue;
      nextJobs[jid] = mval;
      if (!knownIds.has(mval)) {
        nextCustom[jid] = true;
      }
    }
    setJobModels(nextJobs);
    setJobCustomMode(nextCustom);
  }, []);

  useEffect(() => {
    api.assistantProviderStatus().then(syncFromStatus).catch((e) => setMsg({ tone: "danger", text: e.message }));
  }, [a.state, a.profile?.source, view.signed_in, view.hosted_models, syncFromStatus]);

  const on = !!s?.configured;
  const chosenModel = customMode ? customModel.trim() : model;
  const jobs = s?.jobs?.length
    ? s.jobs
    : FALLBACK_AI_JOBS.map((id) => ({ id, label: id, description: "" }));

  const cleanedJobPayload = (overrides = jobModels) => {
    const out = {};
    for (const j of jobs) {
      const val = String(overrides[j.id] || "").trim();
      if (val) out[j.id] = val;
    }
    return out;
  };

  const save = async () => {
    if (!chosenModel) return;
    setBusy(true); setMsg({});
    try {
      const v = await api.assistantProviderConfigure({
        provider: "google_vertex",
        model: chosenModel,
        job_models: cleanedJobPayload(),
      });
      syncFromStatus(v);
      window.dispatchEvent(new CustomEvent("otp:ai-provider-changed"));
      const overrideCount = Object.keys(cleanedJobPayload()).length;
      setMsg({
        tone: "positive",
        text: overrideCount > 0
          ? tx("Saved default and per-job AI models.")
          : tx("Saved. Every AI task uses this model."),
      });
    } catch (e) { setMsg({ tone: "danger", text: e.message }); }
    setBusy(false);
  };

  const resetJobs = async () => {
    if (!chosenModel) return;
    setBusy(true); setMsg({});
    try {
      const v = await api.assistantProviderConfigure({
        provider: "google_vertex",
        model: chosenModel,
        job_models: {},
      });
      syncFromStatus(v);
      window.dispatchEvent(new CustomEvent("otp:ai-provider-changed"));
      setMsg({ tone: "positive", text: tx("Reset all jobs to use the default model.") });
    } catch (e) { setMsg({ tone: "danger", text: e.message }); }
    setBusy(false);
  };

  const hasOverrides = Object.values(jobModels).some((val) => String(val || "").trim().length > 0);

  return (
    <Section id="aa-assistant" title={tx("Gemini & Claude Model")}
      sub={tx("Set your default Gemini or Claude model, or pick a specific model for each AI job below.")}>
      {!s ? <p className="ot-help">…</p> : !on ? (
        <p data-testid="aa-current" style={{ margin: 0 }}><b>{tx("Sign in with Google or Claude above to enable Gemini & Claude.")}</b></p>
      ) : (<>
        <p data-testid="aa-current" style={{ margin: "0 0 10px" }}>
          <Tx k={"On: <0>{{label}}</0>"} c={[<b />]} values={{ label: s.label || "Google Gemini & Claude" }} />{s.model ? <> · <code>{s.model}</code></> : null}
        </p>
        <div className="aa-row">
          <select className="ot-input" aria-label={tx("Default Gemini & Claude model")}
            data-testid="aa-default-model"
            value={customMode ? "__custom__" : model}
            onChange={(e) => {
              const v = e.target.value;
              if (v === "__custom__") { setCustomMode(true); }
              else { setCustomMode(false); setModel(v); }
            }}
            disabled={!isAdmin}>
            {geminiModels.length > 0 && (
              <optgroup label={tx("Google Gemini")}>
                {geminiModels.map((m) => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}
              </optgroup>
            )}
            {claudeModels.length > 0 && (
              <optgroup label={tx("Anthropic Claude")}>
                {claudeModels.map((m) => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}
              </optgroup>
            )}
            <option value="__custom__">{tx("Custom model ID…")}</option>
          </select>
          {customMode && (
            <input className="ot-input" type="text" placeholder="gemini-2.5-flash" aria-label={tx("Custom model ID")}
              value={customModel} onChange={(e) => setCustomModel(e.target.value)} disabled={!isAdmin} />
          )}
          <button type="button" className="ot-btn ot-btn-primary" data-testid="aa-save-models"
            disabled={busy || !isAdmin || !chosenModel} onClick={save}>{tx("Save models")}</button>
          {hasOverrides && (
            <button type="button" className="ot-btn" data-testid="aa-reset-job-models"
              disabled={busy || !isAdmin} onClick={resetJobs}>{tx("Reset jobs to default")}</button>
          )}
        </div>
        <div data-testid="aa-job-models" style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8 }}>
            <strong style={{ fontSize: 13 }}>{tx("Model per job")}</strong>
            <span className="ot-help" style={{ margin: 0 }}>{tx("Leave a job on Default to follow the main model above.")}</span>
          </div>
          {jobs.map((job) => {
            const jid = job.id;
            const isCust = !!jobCustomMode[jid];
            const val = jobModels[jid] || "";
            const inCatalog = catalog.some((m) => m.id === val);
            const selVal = isCust ? "__custom__" : (!val ? "" : (inCatalog ? val : "__custom__"));
            return (
              <div key={jid} data-testid={`aa-job-row-${jid}`}
                style={{
                  display: "grid",
                  gridTemplateColumns: "minmax(0, 1.3fr) minmax(220px, 1fr)",
                  gap: 10,
                  alignItems: "center",
                  padding: "8px 10px",
                  border: "1px solid var(--ink-faint, #e2e4e8)",
                  borderRadius: 6,
                }}>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600, fontSize: 13 }}>{jobLabelText(jid, job.label)}</div>
                  <div className="ot-help" style={{ margin: 0, fontSize: 12 }}>{jobDescText(jid, job.description)}</div>
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <select
                    className="ot-input"
                    aria-label={jobLabelText(jid, job.label)}
                    data-testid={`aa-job-select-${jid}`}
                    value={selVal}
                    disabled={!isAdmin}
                    onChange={(e) => {
                      const next = e.target.value;
                      if (next === "__custom__") {
                        setJobCustomMode((old) => ({ ...old, [jid]: true }));
                      } else {
                        setJobCustomMode((old) => ({ ...old, [jid]: false }));
                        setJobModels((old) => {
                          const copy = { ...old };
                          if (!next) delete copy[jid];
                          else copy[jid] = next;
                          return copy;
                        });
                      }
                    }}
                  >
                    <option value="">{tx("Use default ({{model}})", { model: chosenModel || s.model || "gemini-2.5-flash" })}</option>
                    {geminiModels.length > 0 && (
                      <optgroup label={tx("Google Gemini")}>
                        {geminiModels.map((m) => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}
                      </optgroup>
                    )}
                    {claudeModels.length > 0 && (
                      <optgroup label={tx("Anthropic Claude")}>
                        {claudeModels.map((m) => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}
                      </optgroup>
                    )}
                    <option value="__custom__">{tx("Custom model ID…")}</option>
                  </select>
                  {selVal === "__custom__" && (
                    <input
                      className="ot-input"
                      type="text"
                      placeholder="gemini-2.5-pro"
                      aria-label={tx("Custom model ID for {{job}}", { job: jobLabelText(jid, job.label) })}
                      value={val}
                      disabled={!isAdmin}
                      onChange={(e) => setJobModels((old) => ({ ...old, [jid]: e.target.value }))}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>
        <p className="ot-help" style={{ margin: "8px 0 0" }}>
          {tx("Applies immediately after saving.")}{!isAdmin ? " " + tx("Only an admin changes it.") : ""}
        </p>
      </>)}
      <Notice tone={msg.tone || "info"} onClose={() => setMsg({})}>{msg.text}</Notice>
    </Section>
  );
}

// A person's own AI subscription is not an app setting: they connect their own agent to the opentakeoff MCP server.
// Connect mints this install's agent token (backend mcp_api.py). In the local app it goes straight into the file the
// MCP server reads (~/.opentakeoff/mcp.json), so the install command carries no secret; a hosted install shows the
// token once to paste into the agent's config.
function Copy({ text, label }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className="ot-btn" onClick={async () => { try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* select and copy by hand */ } }}>
      {done ? tx("Copied") : label || tx("Copy")}
    </button>
  );
}

function Snippet({ title, text, testid }) {
  return (
    <div className="aa-snippet" data-testid={testid}>
      <div className="aa-row" style={{ justifyContent: "space-between" }}><b>{title}</b><Copy text={text} /></div>
      <pre className="aa-pre" style={{ whiteSpace: "pre-wrap", wordBreak: "break-all", margin: "4px 0 0" }}><code>{text}</code></pre>
    </div>
  );
}

// What each one-click card says about Claude Desktop (backend claude_desktop.status: connected / outdated / not_connected).
function desktopLine(d) {
  if (!d) return { tone: "muted", text: tx("Checking…") };
  if (d.refused) return { tone: "muted", text: tx("Available in the OpenTakeoff desktop app.") };
  if (!d.available) return { tone: "muted", text: tx("This copy of OpenTakeoff has no built-in connector. Use the setup under Advanced.") };
  if (d.state === "connected") return { tone: "positive", text: tx("Connected to Claude Desktop") };
  if (!d.installed) return { tone: "muted", text: tx("Claude Desktop isn't installed on this computer.") };
  if (d.state === "outdated") return { tone: "warning", text: tx("Claude Desktop has an older OpenTakeoff connection. Update it to use the one in this app.") };
  return { tone: "muted", text: tx("Not connected yet") };
}

function antigravityLine(d) {
  if (!d) return { tone: "muted", text: tx("Checking…") };
  if (d.refused) return { tone: "muted", text: tx("Available in the OpenTakeoff desktop app.") };
  if (!d.available) return { tone: "muted", text: tx("This copy of OpenTakeoff has no built-in connector. Use the setup under Advanced.") };
  if (d.config_unreadable) return { tone: "warning", text: tx("Antigravity's settings file couldn't be read. Fix or check {{file}}.", { file: d.config_file || "~/.gemini/config/mcp_config.json" }) };
  if (d.state === "connected") return { tone: "positive", text: tx("Connected to Google Antigravity") };
  if (d.state === "outdated") return { tone: "warning", text: tx("Google Antigravity has an older OpenTakeoff connection. Update it to use the one in this app.") };
  return { tone: "muted", text: tx("Not connected yet") };
}

function Status({ tone, children, testid }) {
  return <p className="aa-status" data-tone={tone} data-testid={testid}><span className="aa-status-dot" aria-hidden="true" />{children}</p>;
}

function ConnectCard({ id, title, what, status, foot, children }) {
  return (
    <div className="aa-connect-card" data-testid={id} role="group" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{title}</h3>
      <p className="aa-connect-what">{what}</p>
      {status}
      {children}
      <div className="aa-card-foot">{foot}</div>
    </div>
  );
}

// A copy button that first makes sure this install has an agent token (local app: Connect writes it to mcp.json).
function CopyStep({ text, label, before, testid, primary, link }) {
  const [done, setDone] = useState(false);
  const cls = link ? "aa-linkbtn" : primary ? "ot-btn ot-btn-primary" : "ot-btn";
  return (
    <button type="button" className={cls} data-testid={testid} disabled={!text} onClick={async () => {
      try { if (before) await before(); await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* the Advanced section shows the text to copy by hand */ }
    }}>{done ? tx("Copied") : label}</button>
  );
}

function AntigravityCard({ local, command, jsonConfig, before, connectedNow }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [verifyRes, setVerifyRes] = useState(null);
  const [msg, setMsg] = useState({});
  const load = () => api.antigravityStatus().then(setD).catch((e) => setD(e.status === 403 || e.status === 404 ? { refused: true } : { available: false, error: e.message }));
  useEffect(() => {
    if (!local) { setD({ refused: true }); return undefined; }
    load();
    const again = () => { if (document.visibilityState !== "hidden") load(); };
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [local]);   // eslint-disable-line react-hooks/exhaustive-deps
  const connect = async () => {
    setBusy(true); setMsg({}); setVerifyRes(null);
    try {
      const r = await api.antigravityConnect();
      if (r.status) setD(r.status);
      else await load();
      connectedNow();
      setMsg({
        tone: "positive",
        text: r.changed
          ? tx("Done. Restart Google Antigravity if it's open to pick up OpenTakeoff. Both IDE and CLI configs were synced.")
          : tx("Already connected to Google Antigravity."),
      });
    } catch (e) {
      setMsg({ tone: "danger", text: e.message });
    }
    setBusy(false);
  };
  const verify = async () => {
    setVerifying(true); setMsg({});
    try {
      const r = await api.antigravityVerify();
      if (r.status) setD(r.status);
      setVerifyRes(r);
      if (r.ok) {
        connectedNow();
        setMsg({ tone: "positive", text: tx("Verified: Antigravity MCP server, discovery token, and config files are ready.") });
      } else {
        setMsg({ tone: "warning", text: tx("Some Antigravity MCP checks failed. Click Connect Antigravity or Connect again to repair.") });
      }
    } catch (e) {
      setMsg({ tone: "danger", text: e.message });
    }
    setVerifying(false);
  };
  const line = antigravityLine(d);
  const usable = d && !d.refused && d.available;
  const download = d?.download_url || "https://antigravity.google/download";
  const jsonText = jsonConfig ? JSON.stringify(jsonConfig, null, 2) : "";
  return (
    <ConnectCard id="aa-antigravity" title={tx("Google Antigravity")} what={tx("Use Google Antigravity (App, IDE or agy CLI) on your plans.")}
      status={<Status tone={line.tone} testid="aa-antigravity-state">{line.text}</Status>}
      foot={usable ? (
        <>
          <button type="button" className={d.state === "connected" ? "ot-btn" : "ot-btn ot-btn-primary"} disabled={busy || verifying}
            data-testid="aa-antigravity-connect" onClick={connect}>
            {d.state === "connected" ? tx("Connect again") : d.state === "outdated" ? tx("Update connection") : tx("Connect Antigravity")}
          </button>
          <button type="button" className="ot-btn" disabled={busy || verifying} data-testid="aa-antigravity-verify" onClick={verify}>
            {verifying ? tx("Checking…") : tx("Verify connection")}
          </button>
          {jsonText && (
            <CopyStep text={jsonText} label={tx("Copy MCP JSON")} before={before} testid="aa-antigravity-copy-json" link />
          )}
          {command && (
            <CopyStep text={command} label={tx("Copy agy command")} before={before} testid="aa-antigravity-copy" link />
          )}
          {d.installed === false && d.state !== "connected" && (
            <button type="button" className="aa-linkbtn" onClick={() => openExternal(download)}>
              {tx("Download Antigravity")}
            </button>
          )}
        </>
      ) : null}>
      {usable && (d.ide_config_file || d.config_file) && (
        <p className="ot-help" style={{ margin: "4px 0 0", fontSize: 11, wordBreak: "break-all" }}>
          {tx("Config files: {{ide}} · {{cli}}", {
            ide: d.ide_config_file || "~/.gemini/antigravity/mcp_config.json",
            cli: d.config_file || "~/.gemini/config/mcp_config.json",
          })}
        </p>
      )}
      {verifyRes?.checks?.length > 0 && (
        <ul data-testid="aa-antigravity-checks" style={{ margin: "6px 0 0", paddingLeft: 16, fontSize: 12 }}>
          {verifyRes.checks.map((c) => (
            <li key={c.id} style={{ color: c.ok ? "var(--c-positive, #157347)" : "var(--c-danger, #b02a37)" }}>
              <strong>{c.ok ? "✓" : "✗"} {c.label}</strong>{c.detail ? `: ${c.detail}` : ""}
            </li>
          ))}
        </ul>
      )}
      <Notice tone={msg.tone || "info"} onClose={() => setMsg({})}>{msg.text}</Notice>
    </ConnectCard>
  );
}

function ClaudeDesktopCard({ local, connectedNow }) {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState({});
  const load = () => api.claudeDesktopStatus().then(setD).catch((e) => setD(e.status === 403 || e.status === 404 ? { refused: true } : { available: false, error: e.message }));
  useEffect(() => {
    if (!local) { setD({ refused: true }); return undefined; }
    load();
    // the install happens in Claude Desktop: look again when the person comes back to this window
    const again = () => { if (document.visibilityState !== "hidden") load(); };
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [local]);   // eslint-disable-line react-hooks/exhaustive-deps
  const go = async (method) => {
    setBusy(true); setMsg({});
    try {
      const r = await api.claudeDesktopConnect(method);
      if (r.status) setD(r.status);
      connectedNow();
      if (r.method === "config") setMsg({ tone: "positive", text: r.changed ? tx("Done. Quit Claude Desktop and open it again to finish. Your previous settings were saved next to the file.") : tx("Already set up. If you don't see OpenTakeoff in Claude Desktop, quit it and open it again.") });
      else if (r.opened) setMsg({ tone: "info", text: tx("Claude Desktop is asking to install OpenTakeoff. Click Install there, then start a new chat.") });
      else setMsg({ tone: "warning", text: tx("Claude Desktop didn't open the installer. Add OpenTakeoff to Claude Desktop's settings file instead."), retry: true });
    } catch (e) {
      if (e.detail?.code === "claude_desktop_missing") setD((old) => ({ ...(old || {}), installed: false }));
      setMsg({ tone: "danger", text: e.message });
    }
    setBusy(false);
  };
  const line = desktopLine(d);
  const usable = d && !d.refused && d.available;
  const download = d?.download_url || "https://claude.ai/download";
  return (
    <ConnectCard id="aa-claude-desktop" title={tx("Claude Desktop")} what={tx("Use your Claude subscription in Claude Desktop.")}
      status={<Status tone={line.tone} testid="aa-claude-desktop-state">{line.text}</Status>}
      foot={usable && (d.installed === false && d.state !== "connected"
        ? <><button type="button" className="ot-btn ot-btn-primary" onClick={() => openExternal(download)}>{tx("Download Claude Desktop")}</button>
            <button type="button" className="aa-linkbtn" disabled={busy} onClick={load}>{tx("Check again")}</button></>
        : <><button type="button" className={d.state === "connected" ? "ot-btn" : "ot-btn ot-btn-primary"} disabled={busy} data-testid="aa-claude-desktop-connect" onClick={() => go("auto")}>
              {d.state === "connected" ? tx("Connect again") : d.state === "outdated" ? tx("Update connection") : tx("Connect Claude Desktop")}</button>
            <button type="button" className="aa-linkbtn" disabled={busy} onClick={() => go("config")}>{tx("Use the settings file instead")}</button></>)}>
      <Notice tone={msg.tone || "info"} onClose={() => setMsg({})}>{msg.text}</Notice>
    </ConnectCard>
  );
}

function ChatGptCard({ codex, before }) {
  const [steps, setSteps] = useState(false);
  return (
    <ConnectCard id="aa-chatgpt" title={tx("ChatGPT")} what={tx("Use your ChatGPT plan through Codex.")}
      status={<Status tone="muted">{tx("Codex comes with ChatGPT plans")}</Status>}
      foot={<><CopyStep text={codex} label={tx("Copy Codex setup")} before={before} testid="aa-chatgpt-copy" primary />
        <button type="button" className="aa-linkbtn" aria-expanded={steps} onClick={() => setSteps((v) => !v)}>{steps ? tx("Hide the steps") : tx("How to set it up")}</button></>}>
      {steps && (
        <ol className="aa-steps" data-testid="aa-chatgpt-steps">
          <li>{tx("Install Codex (the app, the command line or the editor extension) and sign in with your ChatGPT account.")}</li>
          <li><Tx k={"Paste the copied setup at the end of Codex's settings file, <0>~/.codex/config.toml</0>."} c={[<code />]} /></li>
          <li>{tx("Restart Codex and ask it to list your OpenTakeoff projects.")}</li>
          <li className="aa-steps-note">{tx("The ChatGPT app itself only connects to online services, not to apps on your computer.")}</li>
        </ol>)}
    </ConnectCard>
  );
}

function ClaudeCodeCard({ command, before }) {
  const [show, setShow] = useState(false);
  return (
    <ConnectCard id="aa-claude-code" title={tx("Claude Code")} what={tx("Use Claude Code in your terminal.")}
      status={<Status tone="muted">{tx("For command-line users")}</Status>}
      foot={<><CopyStep text={command} label={tx("Copy command")} before={before} testid="aa-claude-code-copy" primary />
        <button type="button" className="aa-linkbtn" aria-expanded={show} onClick={() => setShow((v) => !v)}>{show ? tx("Hide the command") : tx("Show the command")}</button></>}>
      {show && <pre className="aa-cmd" data-testid="aa-claude-code-cmd">{command}</pre>}
    </ConnectCard>
  );
}

export function OwnAgent() {
  const [s, setS] = useState(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState({});
  useEffect(() => { api.mcpConnection().then(setS).catch((e) => setMsg({ tone: "danger", text: e.message })); }, []);
  const run = async (fn, ok) => {
    setBusy(true); setMsg({});
    try { const v = await fn(); setS((old) => ({ ...old, ...v })); setToken(v.token || ""); if (ok) setMsg({ tone: "positive", text: ok }); }
    catch (e) { setMsg({ tone: "danger", text: e.message }); }
    setBusy(false);
  };
  // the one-click cards: in the local app a copy or install first connects (the server reads the token from mcp.json)
  const ensure = async () => { if (s?.local && !s.connected) { const v = await api.mcpConnect(); setS((old) => ({ ...old, ...v })); } };
  const install = s?.install;
  const mine = install?.bundled || install;   // the copy inside this app when there is one
  const json = (cfg) => JSON.stringify(cfg, null, 2);
  return (
    <Section id="aa-agent" title={tx("Connect your own AI agent")} sub={tx("Optional. Use your own Google Antigravity, Claude or ChatGPT subscription to work on your plans.")}>
      <div data-testid="aa-own-agent" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <p className="ot-help" style={{ margin: 0 }}>{tx("Your AI assistant can read your plans, draft takeoffs and work on estimates here. What it draws lands as pencil for you to review, and estimate changes wait for your approval. We charge nothing for your AI subscription.")}</p>
        <div className="aa-connect">
          <AntigravityCard local={!!s?.local} command={mine?.antigravity_cli || ""} jsonConfig={mine?.json_config || null} before={ensure} connectedNow={() => setS((old) => old && ({ ...old, connected: true }))} />
          <ClaudeDesktopCard local={!!s?.local} connectedNow={() => setS((old) => old && ({ ...old, connected: true }))} />
          <ChatGptCard codex={mine?.codex || ""} before={ensure} />
          <ClaudeCodeCard command={mine?.claude_code || ""} before={ensure} />
        </div>
        <details className="aa-advanced" data-testid="aa-agent-advanced" open={s && !s.local ? true : undefined}>
          <summary>{tx("Advanced")}</summary>
          <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 10 }}>
            <p className="ot-help" style={{ margin: 0 }}><Tx k={"Your own AI agent can read your plans, draft takeoffs and work on estimates here through the <0>opentakeoff</0> MCP server. It runs on your own AI subscription, and we charge nothing for that LLM. What it draws lands as pencil for you to review, and estimate changes wait for your approval here. The local Plan Indexer and drawing tools run right on this computer."} c={[<b />]} /></p>
            {s && (
              <div className="aa-row">
                {s.connected
                  ? <><span data-testid="aa-agent-state">{tx("Connected")}{s.created ? ` since ${new Date(s.created).toLocaleDateString(appLocale())}` : ""}.</span>
                    <button type="button" className="ot-btn" disabled={busy} onClick={() => run(api.mcpConnect, tx("A new token replaced the old one."))}>{tx("Replace token")}</button>
                    <button type="button" className="ot-btn" disabled={busy} onClick={() => run(api.mcpDisconnect, tx("Disconnected. Your agent can no longer reach this app."))}>{tx("Disconnect")}</button></>
                  : <button type="button" className="ot-btn ot-btn-primary" disabled={busy} data-testid="aa-agent-connect"
                      onClick={() => run(api.mcpConnect, s.local ? tx("Connected. Now add the server to your agent with one of the commands below.") : tx("Connected. Copy the token now: it is shown only once."))}>
                      {tx("Connect your own AI agent")}</button>}
              </div>
            )}
            {token && !s?.local && (
              <div className="aa-snippet" data-testid="aa-agent-token">
                <div className="aa-row" style={{ justifyContent: "space-between" }}><b>{tx("Agent token (shown once)")}</b><Copy text={token} /></div>
                <p className="ot-help" style={{ margin: 0 }}>{tx("Put it in your agent's config as OPENTAKEOFF_AGENT_TOKEN. Treat it like a password.")}</p>
              </div>
            )}
            {s?.connected && s.local && <p className="ot-help" style={{ margin: 0 }}><Tx k={"The server finds this app and its token on its own (in <0/>): nothing to paste."} c={[s.discovery_file || "~/.opentakeoff/mcp.json"]} /></p>}
            {install && s?.connected && (<>
              {install.bundled ? (<>
                {/* the copy inside this app has the premium tools and updates with the app: every format runs it */}
                <p className="ot-help" style={{ margin: 0 }}>{tx("These run the copy of the server inside this app: it updates with the app and needs no download.")}</p>
                {install.bundled.antigravity_cli && <Snippet title={tx("Google Antigravity CLI")} text={install.bundled.antigravity_cli} testid="aa-agent-bundled-agy" />}
                <Snippet title={tx("Claude Code")} text={install.bundled.claude_code} testid="aa-agent-bundled" />
                <Snippet title={tx("Codex (~/.codex/config.toml)")} text={install.bundled.codex} testid="aa-agent-bundled-codex" />
                <Snippet title={tx("Google Antigravity, Cursor, Claude Desktop and other MCP clients (JSON config)")} text={json(install.bundled.json_config)} testid="aa-agent-bundled-json" />
                <details data-testid="aa-agent-npm">
                  <summary className="ot-help">{tx("Or use the open-source version from npm (without this app's premium tools)")}</summary>
                  <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 8 }}>
                    {install.antigravity_cli && <Snippet title={tx("Google Antigravity CLI, open-source version from npm")} text={install.antigravity_cli} testid="aa-agent-agy" />}
                    <Snippet title={tx("Claude Code, open-source version from npm")} text={install.claude_code} testid="aa-agent-claude-code" />
                    <Snippet title={tx("Codex, open-source version from npm")} text={install.codex} />
                    <Snippet title={tx("JSON config, open-source version from npm")} text={json(install.json_config)} />
                  </div>
                </details>
              </>) : (<>
                {install.antigravity_cli && <Snippet title={tx("Google Antigravity CLI")} text={install.antigravity_cli} testid="aa-agent-agy" />}
                <Snippet title={tx("Claude Code")} text={install.claude_code} testid="aa-agent-claude-code" />
                <Snippet title={tx("Codex (~/.codex/config.toml)")} text={install.codex} />
                <Snippet title={tx("Google Antigravity, Cursor, Claude Desktop and other MCP clients (JSON config)")} text={json(install.json_config)} />
              </>)}
              <p className="ot-help" style={{ margin: 0 }}>{tx("--scope user adds the server for every folder, not only the one you run the command in.")}</p>
              <p className="ot-help" style={{ margin: 0 }}><Tx k={"Claude Desktop can also install the published <0>opentakeoff-mcp bundle</0> (the open-source version)."} c={[<a href={install.claude_desktop_bundle} onClick={(e) => { e.preventDefault(); openExternal(install.claude_desktop_bundle); }} />]} /></p>
            </>)}
            <Notice tone={msg.tone || "info"} onClose={() => setMsg({})}>{msg.text}</Notice>
          </div>
        </details>
      </div>
    </Section>
  );
}

function Privacy() {
  const [usage, change] = useDesktopUsage();
  if (!usage.available) return null;   // only the desktop app has anything to send
  return (
    <Section id="aa-privacy" title={tx("What OpenTakeoff sends")} sub={tx("Your plans and projects stay on this computer.")}>
      <UsageSetting usage={usage} change={change} />
    </Section>
  );
}

export default function AccountAiTab({ isAdmin, teams }) {
  const a = useAccount();
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }} data-testid="account-ai">
      {!a.loaded ? null : a.available ? <AccountCard isAdmin={isAdmin} teams={teams} />
        : <Section id="aa-account" title={tx("Google (Gemini) & Claude Sign-In")} sub={tx("Sign-in is disabled in this environment. Manual takeoff, local plan indexing, and estimates still work.")} />}
      <AiModel isAdmin={isAdmin} />
      <OwnAgent />
      <Privacy />
    </div>
  );
}
