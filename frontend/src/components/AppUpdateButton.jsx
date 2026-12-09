// Top-bar (and canvas floating) manual update button. Shows GitHub Release / Tauri
// signed update status first, falling back to the SPA bundle refresh chip when stale.
import { Icon } from "../brand/icons.jsx";
import { tx } from "../i18n/index.js";
import { useAppUpdater } from "../lib/appUpdater.js";

export default function AppUpdateButton({ floating = false, bundleStale = false, signedIn = true }) {
  const { visible, mode, version, percent, status, installUpdate } = useAppUpdater(signedIn);

  if (visible) {
    const cls = `ot-update-chip is-release-update${floating ? " is-floating" : ""}`;
    const isRestart = mode === "tauri_ready" || mode === "ready_to_install";
    const isDownloading = mode === "downloading";
    const label = isRestart
      ? tx("Restart to update · v{{version}}", { version })
      : isDownloading
        ? tx("Updating v{{version}} ({{percent}}%)", { version, percent })
        : tx("Update to v{{version}}", { version });
    const title = isRestart
      ? tx("Update v{{version}} is ready — click to restart and install", { version })
      : isDownloading
        ? tx("Downloading update v{{version}} ({{percent}}%)", { version, percent })
        : status?.desktop && status?.local && status?.asset
          ? tx("Download and install v{{version}}", { version })
          : tx("Open release v{{version}} on GitHub", { version });

    return (
      <button
        type="button"
        data-testid="top-update-btn"
        className={cls}
        onClick={installUpdate}
        disabled={isDownloading}
        title={title}
      >
        <Icon name={isRestart ? "refresh" : "download"} size={14} />{" "}
        {label}
      </button>
    );
  }

  if (bundleStale) {
    return (
      <button
        type="button"
        className={`ot-update-chip${floating ? " is-floating" : ""}`}
        onClick={() => window.location.reload()}
        title={tx("A newer version is live — reload to pick it up")}
      >
        <Icon name="sparkle" size={14} />{" "}{tx("New version — refresh")}
      </button>
    );
  }

  return null;
}
