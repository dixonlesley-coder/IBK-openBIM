// Plan content reading gate: reading plan sheets, sheet numbers, titles, scale notes, room numbers,
// tags, notes, specs, schedules, and legends via the local Plan Indexer.
//
// The account hook (hooks/useAiAccount.js) updates this gate from /api/ai/extensions.
// Pure module: no React and no fetch, so the Node suites can import it.
import { tx } from "../i18n/index.js";

let known = false;
let allowed = false;
let loader = null;
let waiters = [];
const listeners = new Set();

export const PLAN_INDEXER_LOCK = Object.freeze({
  code: "paid_feature_locked", feature: "plan_indexer", title: tx("Plan Indexer"),
  message: tx("The local Plan Indexer reads the whole set: sheet titles, every trade's schedules, legends, spec books and the project record. Page text, search, sheet numbers, the printed scale, room finish schedules and drawn doors are read free on this computer."),
});

/** What the open-source app reads for free, read free here too (backend/os_reading.py without the Plan Indexer). */
export const FREE_PLAN_READS = Object.freeze(["page text", "search", "sheet numbers", "printed scales", "sheet graph",
  "room-finish schedules", "room numbers", "drawn door swings",
  // the open-source Doors Suite (lib/os/doorSuite.ts, read in the browser): its door schedule and its door hardware sets
  // from spec 08 71 00 (owner 2026-12-01: only what the open-source app reads free; other trades' schedules, window
  // schedules, wall-type legends, floor finishes and the rest of the spec books stay Plan Indexer reads)
  "door schedule", "door hardware sets"]);

/** A free read (FREE_PLAN_READS) never waits on the account: it runs with or without the Plan Indexer. */
export const freePlanReadingAllowed = () => true;
export const freePlanReading = () => Promise.resolve(true);

/** The account answered: whether it has the Plan Indexer. */
export function setPlanContentAllowed(next) {
  const was = known && allowed;
  known = true;
  allowed = !!next;
  const w = waiters; waiters = [];
  for (const r of w) r(allowed);
  if (was !== allowed) for (const l of listeners) l(allowed);
}

/** How to ask the account when nobody has yet (the hook registers its refresh). */
export function setPlanContentLoader(fn) { loader = typeof fn === "function" ? fn : null; }

export const planContentKnown = () => known;
export const planContentAllowedNow = () => known && allowed;

export function planContentAllowed() {
  if (known) return Promise.resolve(allowed);
  const p = new Promise((r) => waiters.push(r));
  if (loader && waiters.length === 1) { try { loader(); } catch { /* the hook publishes an answer either way */ } }
  return p;
}

/** Called when the answer flips (e.g. "Check again" after adding the Plan Indexer). Returns an unsubscribe. */
export function onPlanContentChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }

/** A 402 paid_feature_locked for the Plan Indexer (api.js puts the detail on err.paidFeature). */
export const isPlanIndexerLocked = (e) => !!(e && e.paidFeature && (e.paidFeature.feature || "plan_indexer") === "plan_indexer");

/** The plan-index summary says the Plan Indexer is not added (state "locked", or the older indexer.state "locked"). */
export const indexLocked = (index) => !!index && (index.state === "locked" || index?.indexer?.state === "locked");

/** The locked detail the summary carries, else the generic one. */
export const indexLockDetail = (index) => (index && index.locked && typeof index.locked === "object" ? index.locked : PLAN_INDEXER_LOCK);
