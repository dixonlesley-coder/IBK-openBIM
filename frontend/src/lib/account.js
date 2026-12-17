// The Google / Claude AI account this app is signed in to (backend ai_account_api.py). The page never sees a token:
// sign-in runs in the system browser and comes back to the local server's /auth/callback; this module only reads the account's state.
//
// Freshness: the account and AI extensions are asked again whenever the window regains focus (the person
// may have just signed in or updated Google Cloud / Drive permissions).
import { useEffect, useState } from "react";
import { api } from "../api.js";
import { refreshAiAccount } from "../hooks/useAiAccount.js";

export { SIGN_IN_UNAVAILABLE, signInUnavailable } from "./signInStart.js";
import { startThenOpen } from "./signInStart.js";

const EMPTY = { loaded: false, state: "signed_out", profile: null, first_run: false, skipped: false, message: "" };
let current = EMPTY;
let pending = null;
const listeners = new Set();

function publish(next) {
  current = { ...EMPTY, ...next, loaded: true };
  for (const l of listeners) l(current);
  window.dispatchEvent(new CustomEvent("otp:account", { detail: current }));
}

export function getAccount() { return current; }

export function refreshAccount(fresh = false) {
  pending = api.account(fresh).then(publish, () => publish({ state: current.state, profile: current.profile }));
  return pending;
}

export function useAccount() {
  const [view, setView] = useState(current);
  useEffect(() => {
    listeners.add(setView);
    if (!pending) refreshAccount();
    else setView(current);
    return () => { listeners.delete(setView); };
  }, []);
  return view;
}

/** Open a URL outside the app: the system browser in the desktop shell, a new tab in a browser. */
export function openExternal(url) {
  const t = typeof window !== "undefined" ? window.__TAURI__ : null;
  const open = t?.opener?.openUrl || t?.shell?.open;
  if (open) return Promise.resolve(open(url));
  // No window-features string (Linux desktop bug 2026-12-06): the Rust side intercepts this as a new-window request
  // and always hands the URL to the system browser instead of letting an in-app window open, so "noopener" buys
  // nothing here — and on WebKitGTK it can make the intercepted request's URL unreadable, silently dropping it.
  const w = window.open(url, "_blank");
  return Promise.resolve(w);
}

let watchUntil = 0;
let watchTimer = null;
function watchForChanges(ms = 3 * 60_000) {
  watchUntil = Date.now() + ms;
  if (watchTimer) return;
  watchTimer = setInterval(() => {
    if (Date.now() > watchUntil) { clearInterval(watchTimer); watchTimer = null; return; }
    refreshAccount(); refreshNow();
  }, 5_000);
}

/** Sign in with Google OAuth (RFC 8252 loopback callback): the local server makes the authorize URL (PKCE),
 *  and it opens TOP-LEVEL — the system browser in the desktop shell, a new tab in a browser. The account
 *  refreshes while the person signs in, so the app moves on by itself when the browser comes back to /auth/callback. */
export async function startSignIn(intent = "signin", next = "") {
  const url = await startThenOpen((i) => api.accountStart(i === "create" ? "create" : "signin", next), openExternal,
    intent === "create" ? "create" : "signin");
  watchForChanges();
  return url;
}

export async function signOut() { publish(await api.accountSignOut()); refreshNow(); }
export async function continueWithoutAccount() { publish(await api.accountSkip()); }

let lastFocus = 0;
export function refreshNow() {
  return refreshAiAccount();
}

function onFocus() {
  if (document.visibilityState === "hidden") return;
  const now = Date.now();
  if (now - lastFocus < 2_000) return;
  lastFocus = now;
  refreshAccount(true);
  refreshNow();
}

if (typeof window !== "undefined" && !window.__otpAccountFocus) {
  window.__otpAccountFocus = true;
  window.addEventListener("focus", onFocus);
  document.addEventListener("visibilitychange", onFocus);
}

export const SIGNED_IN = (a) => a.state === "signed_in" || a.state === "offline";
