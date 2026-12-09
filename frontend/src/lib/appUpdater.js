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

const STATUS_POLL_MS = 30 * 60 * 1000;
const DOWNLOAD_POLL_MS = 600;

function normVersion(v) {
  return String(v || "").trim().replace(/^v/i, "");
}

/** Decide what update action/badge to surface from backend status and Tauri signed-updater state. */
export function decideUpdateAction({ status = null, tauriReadyVersion = "" } = {}) {
  const tauriVer = normVersion(tauriReadyVersion);
  const statusVer = normVersion(status?.latest_version || status?.latest_tag);
  const releaseUrl = String(status?.release_url || "").trim();

  if (tauriVer) {
    return {
      visible: true,
      mode: "tauri_ready",
      version: tauriVer,
      percent: 100,
      releaseUrl,
    };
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
  const rawPct = Number(dl.percent);
  const percent = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, Math.round(rawPct))) : 0;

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
  return String(window.__OTP_DESKTOP_UPDATE_READY || "").trim();
}

let snapshot = {
  status: null,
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
  if (current && current !== snapshot.tauriReadyVersion) {
    setSnapshot({ tauriReadyVersion: current });
  }
  window.addEventListener("otp:desktop-update-ready", (e) => {
    const ver = String(e?.detail?.version || window.__OTP_DESKTOP_UPDATE_READY || "").trim();
    if (ver && ver !== snapshot.tauriReadyVersion) {
      setSnapshot({ tauriReadyVersion: ver });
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
  setSnapshot({
    status: nextStatus,
    checkedOnce: true,
    loading: false,
    error: nextStatus.error || "",
  });
  if (dlState === "downloading") {
    startDownloadPoll();
  } else {
    stopDownloadPoll();
    if (dlState === "ready" && autoInstallOnReady) {
      autoInstallOnReady = false;
      navigateTo(INSTALL_DOWNLOADED_PATH);
    } else if (dlState === "error" && autoInstallOnReady) {
      autoInstallOnReady = false;
      const msg = nextStatus.download?.error || nextStatus.error || tx("Could not download the update.");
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
    if (snapshot.checking) setSnapshot({ checking: false });
  }
}

export async function installUpdate() {
  const { status, tauriReadyVersion } = snapshot;
  if (normVersion(tauriReadyVersion)) {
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

  const action = decideUpdateAction({ status: snap.status, tauriReadyVersion: snap.tauriReadyVersion });
  return {
    ...snap,
    ...action,
    action,
    checkNow,
    installUpdate,
  };
}
