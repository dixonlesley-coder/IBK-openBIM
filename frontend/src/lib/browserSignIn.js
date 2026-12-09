// 1-Click Browser Sign-In state machine + React hook for Google (Gemini) & Claude.
// Pure helpers are Node-testable with zero DOM; useBrowserSignIn shares module state across surfaces
// (AccountAiTab, Assistant GoogleSetupCard, AccountChip, PaidFeatureLocked) so a sign-in started anywhere
// surfaces live progress, verification code submission, and cancellation cleanly.
import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import { api } from "../api.js";
import { openExternal, refreshAccount } from "./account.js";
import { refreshKentuckyExtensions } from "../hooks/useKentuckyExtensions.js";
import { tx } from "../i18n/index.js";

export const CLI_AUTH_POLL_MS = 1500;
export const PENDING_JOB_STATES = new Set(["starting", "installing", "waiting_browser"]);
export const TERMINAL_JOB_STATES = new Set(["signed_in", "error", "cancelled"]);

export function isPendingJobState(state) {
  return PENDING_JOB_STATES.has(String(state || ""));
}

export function isTerminalJobState(state) {
  return TERMINAL_JOB_STATES.has(String(state || ""));
}

export function normalizeCliAuthJob(raw, fallbackProvider = "google") {
  if (!raw || typeof raw !== "object") return null;
  return {
    job_id: String(raw.job_id || ""),
    provider: String(raw.provider || fallbackProvider || "google"),
    via: String(raw.via || ""),
    state: String(raw.state || "starting"),
    message: String(raw.message || ""),
    authorize_url: String(raw.authorize_url || ""),
    awaiting_code: !!raw.awaiting_code,
    error: String(raw.error || ""),
    account: raw.account || null,
  };
}

export function shouldShowCodeInput(job) {
  return Boolean(job && job.state === "waiting_browser");
}

export function accountAuthProvider(account) {
  const profile = account?.profile || {};
  if (profile.source === "claude_cli" || profile.auth_provider === "claude") return "claude";
  return "google";
}

export function accountRequiresProject(account) {
  const src = account?.profile?.source || account?.google?.source || "";
  if (src === "antigravity_cli" || src === "claude_cli") return false;
  if (account?.google?.requires_project === false) return false;
  return true;
}

export function accountProviderLabel(profile) {
  if (profile?.source === "claude_cli" || profile?.auth_provider === "claude") return tx("Claude");
  if (profile?.source === "antigravity_cli") return tx("Google (Gemini)");
  return tx("Google Cloud Vertex AI");
}

export function signedInSuccessMessage(provider = "google") {
  return provider === "claude" ? tx("Signed in with Claude.") : tx("Signed in with Google.");
}

/** Pure transition for POST /api/account/browser-signin. */
export function reduceSignInStartReply(reply, provider = "google") {
  const prov = reply?.provider || provider || "google";
  if (reply?.mode === "signed_in") {
    return {
      action: "signed_in",
      provider: prov,
      via: String(reply.via || ""),
      account: reply.account || null,
      activeJob: null,
      message: signedInSuccessMessage(prov),
    };
  }
  if (reply?.mode === "oauth_url" && typeof reply?.authorize_url === "string" && /^https?:\/\//.test(reply.authorize_url)) {
    return {
      action: "oauth_url",
      provider: prov,
      via: String(reply.via || "google_oauth"),
      authorizeUrl: reply.authorize_url,
      state: String(reply.state || ""),
      activeJob: null,
      message: tx("Complete Google Sign-In in your browser…"),
    };
  }
  if (reply?.mode === "pending_browser" && reply?.job_id) {
    return {
      action: "poll",
      provider: prov,
      activeJob: normalizeCliAuthJob(reply, prov),
    };
  }
  return {
    action: "error",
    provider: prov,
    activeJob: null,
    error: String(reply?.error || reply?.message || tx("Could not start sign-in.")),
  };
}

/** Pure transition for GET /api/account/cli-auth/status?job_id=... */
export function reduceCliAuthStatus(status, prevJob = null) {
  const job = normalizeCliAuthJob(status, prevJob?.provider || "google");
  if (!job) {
    return {
      job: null,
      shouldContinuePolling: false,
      isSignedIn: false,
      isError: true,
      isCancelled: false,
      hasNewAuthorizeUrl: false,
      error: tx("Could not check sign-in status."),
    };
  }
  const shouldContinuePolling = isPendingJobState(job.state);
  const isSignedIn = job.state === "signed_in";
  const isError = job.state === "error";
  const isCancelled = job.state === "cancelled";
  const hasNewAuthorizeUrl = Boolean(job.authorize_url && job.authorize_url !== (prevJob?.authorize_url || ""));
  return {
    job,
    shouldContinuePolling,
    isSignedIn,
    isError,
    isCancelled,
    hasNewAuthorizeUrl,
    message: isSignedIn ? signedInSuccessMessage(job.provider) : job.message,
    error: isError ? (job.error || job.message || tx("Sign-in failed.")) : "",
  };
}

// ── Shared module store (React 19 useSyncExternalStore + Node-safe controller) ─────────────────────────────────
const INITIAL_STATE = {
  activeJob: null,
  busyProvider: "",
  codeInput: "",
  err: "",
  msg: "",
};

let storeState = { ...INITIAL_STATE };
const storeListeners = new Set();
const signedInCallbacks = new Set();
let pollTimer = null;
let oauthWatchTimer = null;
let oauthWatchUntil = 0;
let runSeq = 0;

function emit(patch) {
  storeState = { ...storeState, ...patch };
  for (const l of storeListeners) l();
}

function getSnapshot() {
  return storeState;
}

function subscribe(listener) {
  storeListeners.add(listener);
  return () => { storeListeners.delete(listener); };
}

function clearTimers() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  if (oauthWatchTimer) { clearInterval(oauthWatchTimer); oauthWatchTimer = null; }
}

async function finalizeSignedIn(payload, deps) {
  clearTimers();
  const prov = payload?.provider || storeState.activeJob?.provider || "google";
  emit({
    activeJob: null,
    busyProvider: "",
    codeInput: "",
    err: "",
    msg: signedInSuccessMessage(prov),
  });
  await deps.refreshAcct(true);
  await deps.refreshKa();
  for (const cb of [...signedInCallbacks]) {
    try { await cb(payload); } catch { /* caller callback errors stay isolated */ }
  }
}

export function createBrowserSignInController(overrides = {}) {
  const deps = {
    apiClient: overrides.apiClient || api,
    openUrl: overrides.openUrl || openExternal,
    refreshAcct: overrides.refreshAcct || refreshAccount,
    refreshKa: overrides.refreshKa || refreshKentuckyExtensions,
    pollMs: Number.isFinite(overrides.pollMs) ? overrides.pollMs : CLI_AUTH_POLL_MS,
  };

  async function pollOnce(jobId, seq) {
    if (seq !== runSeq || !jobId) return;
    let status;
    try {
      status = await deps.apiClient.cliAuthStatus(jobId);
    } catch (e) {
      if (seq !== runSeq) return;
      clearTimers();
      emit({
        activeJob: null,
        busyProvider: "",
        err: e?.message || tx("Could not check sign-in status."),
      });
      return;
    }
    if (seq !== runSeq) return;
    const step = reduceCliAuthStatus(status, storeState.activeJob);
    if (step.isSignedIn) {
      await finalizeSignedIn(status, deps);
      return;
    }
    if (step.isError) {
      clearTimers();
      emit({ activeJob: null, busyProvider: "", err: step.error });
      return;
    }
    if (step.isCancelled) {
      clearTimers();
      emit({ activeJob: null, busyProvider: "", codeInput: "" });
      return;
    }
    emit({ activeJob: step.job });
    if (step.shouldContinuePolling) {
      pollTimer = setTimeout(() => { void pollOnce(jobId, seq); }, deps.pollMs);
    }
  }

  async function start(provider = "google", opts = {}) {
    const seq = ++runSeq;
    clearTimers();
    emit({ busyProvider: provider, err: "", msg: "", codeInput: "", activeJob: null });
    let reply;
    try {
      reply = await deps.apiClient.browserSignIn(provider, opts);
    } catch (e) {
      if (seq !== runSeq) return null;
      emit({ busyProvider: "", activeJob: null, err: e?.message || tx("Could not start sign-in.") });
      throw e;
    }
    if (seq !== runSeq) return reply;
    const transition = reduceSignInStartReply(reply, provider);
    if (transition.action === "signed_in") {
      await finalizeSignedIn(reply, deps);
      return reply;
    }
    if (transition.action === "oauth_url") {
      await deps.openUrl(transition.authorizeUrl);
      emit({ busyProvider: "", activeJob: null, msg: transition.message, err: "" });
      oauthWatchUntil = Date.now() + 3 * 60_000;
      oauthWatchTimer = setInterval(() => {
        if (Date.now() > oauthWatchUntil || seq !== runSeq) {
          if (oauthWatchTimer) { clearInterval(oauthWatchTimer); oauthWatchTimer = null; }
          return;
        }
        void deps.refreshAcct(true);
        void deps.refreshKa();
      }, 3000);
      return reply;
    }
    if (transition.action === "poll") {
      emit({ activeJob: transition.activeJob, busyProvider: transition.provider, err: "", msg: "" });
      pollTimer = setTimeout(() => { void pollOnce(transition.activeJob.job_id, seq); }, deps.pollMs);
      return reply;
    }
    emit({ busyProvider: "", activeJob: null, err: transition.error });
    return reply;
  }

  async function submitCode() {
    const job = storeState.activeJob;
    const code = storeState.codeInput.trim();
    if (!job?.job_id || !code) return null;
    const seq = runSeq;
    emit({ err: "" });
    try {
      const status = await deps.apiClient.cliAuthSubmitCode(job.job_id, code);
      if (seq !== runSeq) return status;
      emit({ codeInput: "" });
      const step = reduceCliAuthStatus(status, job);
      if (step.isSignedIn) {
        await finalizeSignedIn(status, deps);
      } else if (step.isError) {
        clearTimers();
        emit({ activeJob: null, busyProvider: "", err: step.error });
      } else if (step.isCancelled) {
        clearTimers();
        emit({ activeJob: null, busyProvider: "" });
      } else if (step.job) {
        emit({ activeJob: step.job });
      }
      return status;
    } catch (e) {
      if (seq === runSeq) emit({ err: e?.message || tx("Could not submit verification code.") });
      return null;
    }
  }

  async function cancel() {
    const jobId = storeState.activeJob?.job_id;
    runSeq++;
    clearTimers();
    emit({ activeJob: null, busyProvider: "", codeInput: "", err: "" });
    if (jobId) {
      await deps.apiClient.cliAuthCancel(jobId).catch(() => {});
    }
  }

  function setCodeInput(value) {
    emit({ codeInput: String(value ?? "") });
  }

  function clearNotice() {
    emit({ err: "", msg: "" });
  }

  return { start, submitCode, cancel, setCodeInput, clearNotice };
}

const defaultController = createBrowserSignInController();

export const startBrowserSignIn = (provider = "google", opts = {}) => defaultController.start(provider, opts);
export const cancelBrowserSignIn = () => defaultController.cancel();

/** For Node tests to reset singleton store cleanly between test cases. */
export function resetBrowserSignInStoreForTests() {
  runSeq++;
  clearTimers();
  storeState = { ...INITIAL_STATE };
  for (const l of storeListeners) l();
}

export function useBrowserSignIn({ onSignedIn } = {}) {
  const snap = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const cbRef = useRef(onSignedIn);
  cbRef.current = onSignedIn;

  useEffect(() => {
    const wrapper = (payload) => cbRef.current?.(payload);
    signedInCallbacks.add(wrapper);
    return () => { signedInCallbacks.delete(wrapper); };
  }, []);

  const start = useCallback((provider = "google", opts = {}) => {
    return defaultController.start(provider, opts).catch(() => null);
  }, []);
  const submitCode = useCallback(() => defaultController.submitCode(), []);
  const cancel = useCallback(() => defaultController.cancel(), []);
  const setCodeInput = useCallback((v) => defaultController.setCodeInput(v), []);
  const clearNotice = useCallback(() => defaultController.clearNotice(), []);

  return {
    activeJob: snap.activeJob,
    busyProvider: snap.busyProvider,
    codeInput: snap.codeInput,
    setCodeInput,
    err: snap.err,
    msg: snap.msg,
    start,
    submitCode,
    cancel,
    clearNotice,
  };
}
