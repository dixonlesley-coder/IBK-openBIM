// App auto-update check, download polling, and desktop install orchestration.
// Pure helpers (decideUpdateAction) work under Node with zero DOM; the React hook
// useAppUpdater(enabled) shares a singleton module store via useSyncExternalStore so
// Shell.jsx and About.jsx never trigger duplicate startup fetches.
import { useEffect, useSyncExternalStore } from "react";
import { api } from "../api.js";
import { openExternal } from "./account.js";
import { toast } from "./toast.js";
import { pollWhileVisible } from "./visiblePoll.js";
import { tx } from "../i18n/index.js";

export const TAURI_RESTART_PATH = "/__otp_desktop/restart-to-update";
export const INSTALL_DOWNLOADED_PATH = "/__otp_desktop/install-downloaded-update";
export const TAURI_CHECK_UPDATES_PATH = "/__otp_desktop/check-updates";

const STATUS_POLL_MS = 30 * 60 * 1000;
const DOWNLOAD_POLL_MS = 600;

function normVersion(v) {
  return String(v || "").trim().replace(/^v/i, "");
}

function clampPercent(raw) {
  const n = Number(raw);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, Math.round(n))) : 0;
}

/** Human-readable byte size for update patches & installers (e.g. "3.4 MB", "420 KB"). */
export function formatPatchSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) {
    const kb = n / 1024;
    return kb < 10 ? `${kb.toFixed(1)} KB` : `${Math.round(kb)} KB`;
  }
  if (n < 1024 * 1024 * 1024) {
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** Extract unified delta/full patch metadata from Rust events and /api/app/update/status. */
export function summarizeUpdatePatch({ status = null, desktopState = null, tauriReadyMeta = null } = {}) {
  const ps = status?.patch_status && typeof status.patch_status === "object" ? status.patch_status : null;
  const ds = desktopState && typeof desktopState === "object" ? desktopState : null;
  const rm = tauriReadyMeta && typeof tauriReadyMeta === "object" ? tauriReadyMeta : null;
  const dl = status?.download && typeof status.download === "object" ? status.download : null;

  const rawMode = String(ds?.patch_mode || rm?.patch_mode || ps?.patch_mode || status?.patch_mode || "").trim().toLowerCase();
  const patchMode = rawMode === "delta" || rawMode === "full" ? rawMode : "";

  const layersRaw = ds?.changed_layers ?? rm?.changed_layers ?? ps?.changed_layers ?? status?.changed_layers ?? [];
  const changedLayers = Array.isArray(layersRaw)
    ? [...new Set(layersRaw.map((l) => String(l || "").trim()).filter(Boolean))]
    : [];

  const totalRaw = Number(
    ds?.total_bytes ??
    rm?.total_bytes ??
    ps?.total_bytes ??
    dl?.total_bytes ??
    status?.asset?.size ??
    0
  );
  const totalBytes = Number.isFinite(totalRaw) && totalRaw > 0 ? Math.round(totalRaw) : 0;

  const downloadedRaw = Number(
    ds?.download_bytes ??
    ps?.download_bytes ??
    dl?.downloaded_bytes ??
    0
  );
  const downloadBytes = Number.isFinite(downloadedRaw) && downloadedRaw > 0 ? Math.round(downloadedRaw) : 0;

  const state = String(ds?.state || ps?.state || dl?.state || "").trim().toLowerCase();
  const notes = String(ds?.notes || ps?.notes || status?.release_notes || "").trim();
  const isDelta = patchMode === "delta";
  const isDesktopPatch = Boolean(ds || ps || rm?.patch_mode || status?.patch_mode);

  return {
    patchMode,
    isDelta,
    changedLayers,
    downloadBytes,
    totalBytes,
    sizeLabel: formatPatchSize(totalBytes),
    downloadedLabel: formatPatchSize(downloadBytes),
    state,
    notes,
    isDesktopPatch,
  };
}

/** Decide what update action/badge to surface from backend status and Tauri signed-updater state. */
export function decideUpdateAction({ status = null, tauriReadyVersion = "", desktopState = null } = {}) {
  const ds = desktopState && typeof desktopState === "object" ? desktopState : null;
  const ps = status?.patch_status && typeof status.patch_status === "object" ? status.patch_status : null;
  const tauriVer = normVersion(tauriReadyVersion);
  const statusVer = normVersion(status?.latest_version || status?.latest_tag);
  const releaseUrl = String(status?.release_url || ds?.release_url || ps?.release_url || "").trim();

  if (tauriVer) {
    return {
      visible: true,
      mode: "tauri_ready",
      version: tauriVer,
      percent: 100,
      releaseUrl,
    };
  }

  // Live Rust delta-updater events take precedence when actively downloading or staged ready.
  if (ds) {
    const dsState = String(ds.state || "").toLowerCase();
    const dsReadyVer = normVersion(ds.ready_version || ds.latest_version);
    const dsLatestVer = normVersion(ds.latest_version);
    if (dsState === "ready" && dsReadyVer) {
      return {
        visible: true,
        mode: "tauri_ready",
        version: dsReadyVer,
        percent: 100,
        releaseUrl,
      };
    }
    if (dsState === "downloading" && dsLatestVer) {
      return {
        visible: true,
        mode: "downloading",
        version: dsLatestVer,
        percent: clampPercent(ds.percent),
        releaseUrl,
      };
    }
  }

  // Unified patch-status.json merged into /api/app/update/status by backend/github_updater.py.
  if (status && status.enabled !== false) {
    const psState = String(ps?.state || "").toLowerCase();
    const psReadyVer = normVersion(status.ready_version || ps?.ready_version || statusVer);
    if ((psState === "ready" || (status.patch_mode === "delta" && normVersion(status.ready_version))) && psReadyVer) {
      return {
        visible: true,
        mode: "tauri_ready",
        version: psReadyVer,
        percent: 100,
        releaseUrl,
      };
    }
    if (psState === "downloading" && (normVersion(ps?.latest_version) || statusVer)) {
      return {
        visible: true,
        mode: "downloading",
        version: normVersion(ps?.latest_version) || statusVer,
        percent: clampPercent(ps?.percent ?? status.download?.percent),
        releaseUrl,
      };
    }
  }

  if (!status || status.enabled === false || !status.update_available || !statusVer) {
    return {
      visible: false,
      mode: "none",
      version: statusVer,
      percent: 0,
      releaseUrl,
    };
  }

  const dl = status.download || {};
  const percent = clampPercent(dl.percent);

  if (dl.state === "ready") {
    return {
      visible: true,
      mode: "ready_to_install",
      version: statusVer,
      percent: 100,
      releaseUrl,
    };
  }

  if (dl.state === "downloading") {
    return {
      visible: true,
      mode: "downloading",
      version: statusVer,
      percent,
      releaseUrl,
    };
  }

  return {
    visible: true,
    mode: "available",
    version: statusVer,
    percent: 0,
    releaseUrl,
  };
}

function readTauriReadyVersion() {
  if (typeof window === "undefined") return "";
  const raw = window.__OTP_DESKTOP_UPDATE_READY;
  if (raw && typeof raw === "object") return String(raw.version || "").trim();
  return String(raw || "").trim();
}

function readDesktopUpdateState() {
  if (typeof window === "undefined") return null;
  const raw = window.__OTP_DESKTOP_UPDATE_STATE;
  return raw && typeof raw === "object" ? raw : null;
}

function isDesktopShell() {
  if (snapshot.status?.desktop || snapshot.desktopState) return true;
  if (typeof window === "undefined") return false;
  return Boolean(
    window.__OTP_DESKTOP_UPDATE_STATE !== undefined ||
    window.__OTP_DESKTOP_UPDATE_READY !== undefined ||
    "__TAURI_INTERNALS__" in window ||
    "__TAURI__" in window
  );
}

let snapshot = {
  status: null,
  desktopState: readDesktopUpdateState(),
  tauriReadyMeta: null,
  loading: false,
  checking: false,
  tauriReadyVersion: readTauriReadyVersion(),
  error: "",
  checkedOnce: false,
};

const listeners = new Set();
function emit() {
  for (const fn of listeners) fn();
}
function setSnapshot(patch) {
  snapshot = { ...snapshot, ...patch };
  emit();
}
function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
function getSnapshot() {
  return snapshot;
}

let tauriBound = false;
function ensureTauriListener() {
  if (tauriBound || typeof window === "undefined") return;
  tauriBound = true;
  const current = readTauriReadyVersion();
  const initialDesktop = readDesktopUpdateState();
  if ((current && current !== snapshot.tauriReadyVersion) || (initialDesktop && !snapshot.desktopState)) {
    setSnapshot({
      ...(current ? { tauriReadyVersion: current } : {}),
      ...(initialDesktop ? { desktopState: initialDesktop } : {}),
    });
  }
  window.addEventListener("otp:desktop-update-ready", (e) => {
    const detail = e?.detail && typeof e.detail === "object" ? e.detail : null;
    const ver = String(detail?.version || readTauriReadyVersion() || "").trim();
    const meta = detail
      ? {
          version: ver,
          patch_mode: detail.patch_mode || "",
          total_bytes: Number(detail.total_bytes || 0) || 0,
          changed_layers: Array.isArray(detail.changed_layers) ? detail.changed_layers : [],
        }
      : snapshot.tauriReadyMeta;
    setSnapshot({
      ...(ver ? { tauriReadyVersion: ver } : {}),
      tauriReadyMeta: meta,
      checking: false,
      checkedOnce: true,
    });
  });
  window.addEventListener("otp:desktop-update-state", (e) => {
    const detail = e?.detail && typeof e.detail === "object" ? e.detail : readDesktopUpdateState();
    if (!detail || typeof detail !== "object") return;
    const st = String(detail.state || "").toLowerCase();
    const readyVer = st === "ready" ? String(detail.ready_version || detail.latest_version || "").trim() : "";
    setSnapshot({
      desktopState: detail,
      checking: st === "checking",
      checkedOnce: st !== "idle" ? true : snapshot.checkedOnce,
      error: st === "error" ? String(detail.error || "") : "",
      ...(readyVer ? { tauriReadyVersion: readyVer } : {}),
    });
    if (st === "downloading" || st === "checking") {
      startDownloadPoll();
    } else if (st === "ready" || st === "up_to_date" || st === "error") {
      stopDownloadPoll();
    }
  });
}

let downloadTimer = null;
let downloadInFlight = false;
let autoInstallOnReady = false;
let statusInFlight = null;
let periodicStop = null;
let activeConsumers = 0;

function navigateTo(path) {
  if (typeof window !== "undefined" && window.location?.assign) {
    window.location.assign(path);
  }
}

function showDownloadErrorToast(message, releaseUrl) {
  toast.error(message || tx("Could not download the update."), {
    key: "app-update-error",
    ...(releaseUrl ? {
      action: {
        label: tx("Open GitHub release"),
        onClick: () => openExternal(releaseUrl),
      },
    } : {}),
  });
}

function stopDownloadPoll() {
  if (downloadTimer !== null) {
    clearInterval(downloadTimer);
    downloadTimer = null;
  }
}

function handleStatusResult(nextStatus) {
  if (!nextStatus || typeof nextStatus !== "object") return nextStatus;
  const dlState = nextStatus.download?.state;
  const psState = String(nextStatus.patch_status?.state || "").toLowerCase();
  const effectiveState = psState || dlState;
  const readyPatchVer =
    psState === "ready"
      ? String(nextStatus.ready_version || nextStatus.patch_status?.ready_version || nextStatus.latest_version || "").trim()
      : "";
  setSnapshot({
    status: nextStatus,
    checkedOnce: true,
    loading: false,
    checking: psState === "checking" ? true : false,
    error: nextStatus.error || nextStatus.patch_status?.error || "",
    ...(readyPatchVer && !snapshot.tauriReadyVersion ? { tauriReadyVersion: readyPatchVer } : {}),
  });
  if (effectiveState === "downloading" || effectiveState === "checking") {
    startDownloadPoll();
  } else {
    stopDownloadPoll();
    // Never auto-restart on background delta patch completion; only legacy user-clicked installer download auto-launches.
    if (dlState === "ready" && autoInstallOnReady && nextStatus.patch_mode !== "delta") {
      autoInstallOnReady = false;
      navigateTo(INSTALL_DOWNLOADED_PATH);
    } else if (effectiveState === "error" && autoInstallOnReady) {
      autoInstallOnReady = false;
      const msg = nextStatus.download?.error || nextStatus.patch_status?.error || nextStatus.error || tx("Could not download the update.");
      showDownloadErrorToast(msg, nextStatus.release_url || "");
    }
  }
  return nextStatus;
}

function startDownloadPoll() {
  if (downloadTimer !== null || typeof window === "undefined") return;
  downloadTimer = setInterval(() => {
    if (downloadInFlight) return;
    downloadInFlight = true;
    api.appUpdateStatus(false)
      .then((next) => handleStatusResult(next))
      .catch((err) => {
        stopDownloadPoll();
        if (autoInstallOnReady) {
          autoInstallOnReady = false;
          showDownloadErrorToast(err?.message || tx("Could not download the update."), snapshot.status?.release_url || "");
        }
      })
      .finally(() => {
        downloadInFlight = false;
      });
  }, DOWNLOAD_POLL_MS);
}

export function fetchAppUpdateStatus(force = false) {
  if (statusInFlight && !force) return statusInFlight;
  if (!snapshot.checkedOnce) setSnapshot({ loading: true });
  const req = api.appUpdateStatus(force)
    .then((next) => handleStatusResult(next))
    .catch((err) => {
      setSnapshot({
        loading: false,
        checkedOnce: true,
        error: err?.message || tx("Could not check for updates."),
      });
      return null;
    })
    .finally(() => {
      if (statusInFlight === req) statusInFlight = null;
    });
  if (!force) statusInFlight = req;
  return req;
}

export async function checkNow() {
  setSnapshot({ checking: true, error: "" });
  const desktop = isDesktopShell();
  if (desktop) {
    // Rust's on_navigation intercepts /__otp_desktop/check-updates (returns false, stays on page)
    // and silently checks patch-manifest.json in the background, updating patch-status.json + events.
    navigateTo(TAURI_CHECK_UPDATES_PATH);
    startDownloadPoll();
  }
  try {
    const next = await api.appUpdateCheck();
    handleStatusResult(next);
    return next;
  } catch (err) {
    setSnapshot({
      checking: false,
      checkedOnce: true,
      error: err?.message || tx("Could not check for updates."),
    });
    return null;
  } finally {
    const psState = String(snapshot.desktopState?.state || snapshot.status?.patch_status?.state || "").toLowerCase();
    if (snapshot.checking && psState !== "checking") setSnapshot({ checking: false });
  }
}

export async function installUpdate() {
  const { status, tauriReadyVersion, desktopState } = snapshot;
  const psState = String(desktopState?.state || status?.patch_status?.state || "").toLowerCase();
  if (
    normVersion(tauriReadyVersion) ||
    psState === "ready" ||
    (status?.patch_mode === "delta" && normVersion(status?.ready_version))
  ) {
    navigateTo(TAURI_RESTART_PATH);
    return;
  }

  if (status?.desktop && status?.local && status?.asset) {
    const dlState = status.download?.state;
    if (dlState === "ready") {
      navigateTo(INSTALL_DOWNLOADED_PATH);
      return;
    }
    autoInstallOnReady = true;
    if (dlState === "downloading") {
      startDownloadPoll();
      return;
    }
    try {
      const next = await api.appUpdateDownload();
      handleStatusResult(next);
      if (next?.download?.state !== "ready" && next?.download?.state !== "error") {
        startDownloadPoll();
      }
    } catch (err) {
      autoInstallOnReady = false;
      showDownloadErrorToast(err?.message || tx("Could not start update download."), status?.release_url || "");
    }
    return;
  }

  if (status?.release_url) {
    openExternal(status.release_url);
  }
}

export function useAppUpdater(enabled = true) {
  const snap = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

  useEffect(() => {
    ensureTauriListener();
    if (!enabled) return undefined;
    activeConsumers += 1;
    if (activeConsumers === 1) {
      if (!snapshot.checkedOnce && !statusInFlight) {
        fetchAppUpdateStatus(false);
      }
      if (!periodicStop) {
        periodicStop = pollWhileVisible(() => {
          fetchAppUpdateStatus(false);
        }, STATUS_POLL_MS);
      }
    }
    return () => {
      activeConsumers = Math.max(0, activeConsumers - 1);
      if (activeConsumers === 0) {
        if (periodicStop) {
          periodicStop();
          periodicStop = null;
        }
        stopDownloadPoll();
      }
    };
  }, [enabled]);

  const action = decideUpdateAction({
    status: snap.status,
    tauriReadyVersion: snap.tauriReadyVersion,
    desktopState: snap.desktopState,
  });
  const patch = summarizeUpdatePatch({
    status: snap.status,
    desktopState: snap.desktopState,
    tauriReadyMeta: snap.tauriReadyMeta,
  });
  return {
    ...snap,
    ...action,
    action,
    patch,
    checkNow,
    installUpdate,
  };
}
