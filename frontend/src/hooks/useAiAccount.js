// Unified AI account, extensions (/api/ai/extensions) and vision models (/api/ai/added-models) hook.
// Subscribes to otp:account events so Google / Claude sign-in updates all AI surfaces cleanly.
import { useCallback, useEffect, useState } from "react";
import { api, PAID_FEATURES } from "../api.js";
import { setPlanContentAllowed, setPlanContentLoader } from "../lib/planContentGate.js";

const OFF_FEATURES = Object.fromEntries(PAID_FEATURES.map((f) => [f, false]));
const INITIAL = {
  extensions: [],
  extensionIds: [],
  models: [],
  visionReady: false,
  driveBackupReady: false,
  loading: true,
  loaded: false,
  signed_in: false,
  state: "signed_out",
  provider: "",
  account: null,
  features: { ...OFF_FEATURES, plan_indexer: true },
  error: null,
  sign_in_url: "/settings#account-ai",
  ...OFF_FEATURES,
  plan_indexer: true,
};

let current = INITIAL;
let pending = null;
const listeners = new Set();

const NONE_ADDED = {
  loaded: false,
  doors: false,
  walls: false,
  windows: false,
  rooms: false,
  views: false,
  price_list: false,
  models: [],
  visionReady: false,
};
let addedNow = NONE_ADDED;
let addedPending = null;
const addedListeners = new Set();

function publish(extRaw, addedRaw, error = null) {
  const ext = extRaw && typeof extRaw === "object" ? extRaw : {};
  const added = addedRaw && typeof addedRaw === "object" ? addedRaw : {};
  const items = Array.isArray(ext.items) ? ext.items : [];
  const itemMap = new Map(items.filter((i) => i && i.id).map((i) => [i.id, i]));
  const extIds = Array.isArray(ext.extensions) ? ext.extensions : items.filter((i) => i.enabled).map((i) => i.id);
  const modelsList = Array.isArray(added.models) ? added.models : [];

  const visionReady = Boolean(ext.vision_ready ?? added.vision_ready ?? ext.features?.hosted_models);
  const driveBackupReady = Boolean(ext.drive_backup_ready ?? itemMap.get("google_drive_backup")?.enabled ?? ext.features?.cloud_backup);
  const signedIn = Boolean(ext.signed_in ?? visionReady);
  const provider = String(ext.provider || ext.account?.provider || "");
  const state = String(ext.state || (signedIn ? (visionReady ? "ready" : "needs_project") : "signed_out"));

  const features = {
    plan_indexer: itemMap.has("local_plan_indexer") ? Boolean(itemMap.get("local_plan_indexer").enabled) : (ext.features?.plan_indexer ?? true),
    hosted_models: visionReady,
    mail_ingestion: itemMap.has("gmail_ingest") ? Boolean(itemMap.get("gmail_ingest").enabled) : Boolean(ext.features?.mail_ingestion ?? visionReady),
    teams: Boolean(extIds.includes("teams") || ext.features?.teams || ext.teams),
    cloud_backup: driveBackupReady,
  };

  current = {
    ...INITIAL,
    ...ext,
    extensions: items,
    extensionIds: extIds,
    models: modelsList,
    visionReady,
    driveBackupReady,
    loading: false,
    loaded: true,
    signed_in: signedIn,
    state,
    provider,
    account: ext.account || null,
    features,
    error,
    sign_in_url: "/settings#account-ai",
    ...features,
  };

  setPlanContentAllowed(features.plan_indexer);
  for (const l of listeners) l(current);

  const aMap = added.added && typeof added.added === "object" ? added.added : {};
  addedNow = {
    loaded: true,
    doors: Boolean(aMap.doors ?? visionReady),
    walls: Boolean(aMap.walls ?? visionReady),
    windows: Boolean(aMap.windows ?? visionReady),
    rooms: Boolean(aMap.rooms ?? visionReady),
    views: Boolean(aMap.views ?? visionReady),
    price_list: Boolean(aMap.price_list ?? visionReady),
    models: modelsList,
    visionReady,
  };
  for (const l of addedListeners) l(addedNow);

  return current;
}

setPlanContentLoader(() => {
  if (!pending) refreshAiAccount();
});

export function refreshAddedModels() {
  addedPending = api.aiAddedModels().then(
    (r) => {
      const a = r?.added || {};
      const visionReady = Boolean(r?.vision_ready);
      addedNow = {
        loaded: true,
        doors: Boolean(a.doors ?? visionReady),
        walls: Boolean(a.walls ?? visionReady),
        windows: Boolean(a.windows ?? visionReady),
        rooms: Boolean(a.rooms ?? visionReady),
        views: Boolean(a.views ?? visionReady),
        price_list: Boolean(a.price_list ?? visionReady),
        models: Array.isArray(r?.models) ? r.models : [],
        visionReady,
      };
      for (const l of addedListeners) l(addedNow);
      return addedNow;
    },
    () => {
      addedNow = { ...NONE_ADDED, loaded: true };
      for (const l of addedListeners) l(addedNow);
      return addedNow;
    },
  );
  return addedPending;
}

export function refreshAiAccount() {
  pending = Promise.allSettled([api.aiExtensions(), api.aiAddedModels()]).then(([extRes, addedRes]) => {
    const extOk = extRes.status === "fulfilled";
    const addedOk = addedRes.status === "fulfilled";
    return publish(
      extOk ? extRes.value : {},
      addedOk ? addedRes.value : {},
      extOk ? null : "unreachable",
    );
  });
  return pending;
}

export function setAiAccount(view) {
  return publish(view || {}, {});
}

if (typeof window !== "undefined" && !window.__otpAiAccountSync) {
  window.__otpAiAccountSync = true;
  window.addEventListener("otp:account", () => {
    if (pending) void refreshAiAccount();
  });
}

export function useAiAccount() {
  const [view, setView] = useState(current);
  useEffect(() => {
    listeners.add(setView);
    if (!pending) refreshAiAccount();
    else setView(current);
    return () => {
      listeners.delete(setView);
    };
  }, []);
  const refresh = useCallback(() => refreshAiAccount(), []);
  return { ...view, refresh };
}

export function useAddedModels() {
  const [view, setView] = useState(addedNow);
  useEffect(() => {
    addedListeners.add(setView);
    if (!addedPending && !pending) refreshAiAccount();
    else setView(addedNow);
    return () => {
      addedListeners.delete(setView);
    };
  }, []);
  return view;
}

export const usePaidFeatures = useAiAccount;
export const refreshPaidFeatures = refreshAiAccount;
