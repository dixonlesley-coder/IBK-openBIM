// About OpenTakeoff — the product, credits and open-source licences, in one place. The
// everyday chrome names no people and no product families; authorship lives here, in the
// ported files' headers and NOTICE, and in the commits. Reached from the account menu and
// the 3D view's "Credits" link (#credits).
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api } from "../api.js";
import { useProduct } from "../product.jsx";
import { OpenTakeoffMark, OpenTakeoffWordmark } from "../brand/marks.jsx";
import { Icon } from "../brand/icons.jsx";
import TILE_NOTICE from "../suites/flooring/tile/NOTICE?raw";
import { tx } from "../i18n/index.js";
import { Tx } from "../i18n/Tx.jsx";
import { useAppUpdater } from "../lib/appUpdater.js";

const CREDITS = [
  {
    what: tx("Tile layout engine"),
    who: "Kevin N. Murphy",
    how: "The pattern generators, cell classification, origin optimizer, tile counts, cut sheet, grout, offcut reuse, interior bands, wall unwrap and developed elevations are ported from his tile-patterning work on the open-source OpenTakeoff project, and plugged into OpenTakeoff's conditions, wall model and waste ladder.",
    license: "Apache License 2.0 — NOTICE below",
  },
  {
    what: "3D view",
    who: "Kevin N. Murphy",
    how: "Based on the open-source OpenTakeoff 3D takeoff view — the floor, base and transition builder and the view itself — modified to render from the wall model, cut plans and tile layout.",
    license: "Apache License 2.0",
  },
  {
    what: tx("Shower and tub surround builder"),
    who: "OpenTakeoff",
    how: "The shower, tub and backsplash spec, the guided steps and the membrane-system bill of materials.",
    license: "OpenTakeoff",
  },
];

function layerLabel(layer) {
  switch (layer) {
    case "app_code": return tx("App & backend code");
    case "frontend_static": return tx("Web UI bundle");
    case "mcp_server": return tx("MCP server");
    case "python_deps": return tx("Python packages");
    case "dwg2dxf": return tx("DWG converter");
    case "shell_bin": return tx("Desktop shell");
    default: return layer;
  }
}

export default function About() {
  const prod = useProduct();
  const [ver, setVer] = useState(null);
  const updater = useAppUpdater(true);
  useEffect(() => { api.health().then(setVer).catch(() => setVer(null)); }, []);
  const isRestart = updater.mode === "tauri_ready" || updater.mode === "ready_to_install";
  const isDownloading = updater.mode === "downloading";
  const patch = updater.patch || {};
  const isDelta = Boolean(patch.isDelta);
  const sizeLabel = patch.sizeLabel || "";
  const changedLayers = Array.isArray(patch.changedLayers) ? patch.changedLayers : [];
  const currentVersion = updater.status?.current_version || updater.desktopState?.current_version || ver?.version || "";
  const releaseNotes = updater.status?.release_notes || patch.notes || "";
  return (
    <div className="ot-page is-narrow">
      <h1 className="ot-sr">{tx("About OpenTakeoff")}</h1>
      <section className="ot-card" style={{ padding: 28, display: "flex", gap: 20, alignItems: "center", flexWrap: "wrap", overflow: "hidden", position: "relative" }}>
        <OpenTakeoffMark size={40} />
        <div style={{ minWidth: 0, flex: 1 }}>
          <OpenTakeoffWordmark size={34} />
          <p className="ot-sub" style={{ marginTop: 8 }}>{tx("Construction takeoff, estimating and proposals across trades. Shared measurements and documents, with specialist trade suites.")}</p>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 6, alignItems: "flex-end" }}>
          {ver?.version && <span className="ot-badge no-dot">{tx("Version")}{" "}{ver.version}</span>}
          {prod.tenant && <span className="ot-help">{tx("Workspace:")}{" "}{prod.tenant}</span>}
        </div>
      </section>

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        <Link to="/guide" className="ot-btn"><Icon name="help" size={16} />{tx("User guide & shortcuts")}</Link>
        <a href={prod.terms_url || "/terms"} target="_blank" rel="noreferrer" className="ot-btn"><Icon name="document" size={16} />{tx("Terms of Service")}<Icon name="external" size={14} /></a>
      </div>

      <section className="ot-card" aria-labelledby="updates-heading">
        <div className="ot-card-head" style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap" }}>
          <div>
            <h2 id="updates-heading">{tx("Updates")}</h2>
            <p>
              {updater.visible
                ? isRestart
                  ? isDelta && sizeLabel
                    ? tx("Version {{version}} is ready ({{size}} patch).", { version: updater.version, size: sizeLabel })
                    : tx("Version {{version}} is ready to install.", { version: updater.version })
                  : isDownloading
                    ? tx("Downloading version {{version}} ({{percent}}%)…", { version: updater.version, percent: updater.percent })
                    : tx("Version {{version}} is available.", { version: updater.version })
                : updater.checking
                  ? tx("Checking for updates…")
                  : updater.error
                    ? updater.error
                    : updater.status?.enabled === false
                      ? tx("Update checks are disabled.")
                      : updater.checkedOnce
                        ? tx("Up to date")
                        : tx("Check for the latest OpenTakeoff release.")}
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <button
              type="button"
              data-testid="about-check-updates"
              className="ot-btn ot-btn-sm"
              onClick={updater.checkNow}
              disabled={updater.checking || isDownloading}
            >
              <Icon name="refresh" size={14} />
              {updater.checking ? tx("Checking…") : tx("Check for updates")}
            </button>
            {updater.visible && (
              <button
                type="button"
                className="ot-btn ot-btn-primary ot-btn-sm"
                onClick={updater.installUpdate}
                disabled={isDownloading}
              >
                <Icon name={isRestart ? "refresh" : "download"} size={14} />
                {isRestart
                  ? isDelta && sizeLabel
                    ? tx("Restart to update · v{{version}} ({{size}} patch)", { version: updater.version, size: sizeLabel })
                    : tx("Restart to update · v{{version}}", { version: updater.version })
                  : isDownloading
                    ? isDelta && sizeLabel
                      ? tx("Downloading patch v{{version}} · {{percent}}% ({{size}})", { version: updater.version, percent: updater.percent, size: sizeLabel })
                      : tx("Updating v{{version}} ({{percent}}%)", { version: updater.version, percent: updater.percent })
                    : isDelta && sizeLabel
                      ? tx("Update to v{{version}} ({{size}} patch)", { version: updater.version, size: sizeLabel })
                      : tx("Update to v{{version}}", { version: updater.version })}
              </button>
            )}
          </div>
        </div>
        <div className="ot-card-body" style={{ paddingTop: 12, gap: 10 }}>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
            <span className="ot-badge no-dot">
              {updater.visible
                ? isRestart
                  ? tx("Ready to restart")
                  : isDownloading
                    ? tx("Downloading update")
                    : tx("Update available")
                : updater.checkedOnce && !updater.error
                  ? tx("Up to date")
                  : tx("Version status")}
            </span>
            {updater.visible && patch.patchMode && (
              <span className="ot-badge no-dot" data-testid="about-patch-mode">
                {isDelta
                  ? sizeLabel
                    ? tx("Delta patch · {{size}}", { size: sizeLabel })
                    : tx("Delta patch")
                  : sizeLabel
                    ? tx("Full installer · {{size}}", { size: sizeLabel })
                    : tx("Full installer")}
              </span>
            )}
            {currentVersion && (
              <span className="ot-help">{tx("Installed: v{{version}}", { version: currentVersion })}</span>
            )}
            {updater.releaseUrl && (
              <a
                href={updater.releaseUrl}
                target="_blank"
                rel="noreferrer"
                className="ot-link"
                style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 13 }}
              >
                {tx("View release notes on GitHub")}
                <Icon name="external" size={13} />
              </a>
            )}
          </div>
          {isDownloading && (
            <div style={{ display: "flex", flexDirection: "column", gap: 5 }} data-testid="about-update-progress">
              <div
                role="progressbar"
                aria-valuenow={updater.percent}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label={tx("Update download progress")}
                style={{
                  height: 6,
                  borderRadius: "var(--r-1)",
                  background: "var(--surface-sunk)",
                  overflow: "hidden",
                  border: "1px solid var(--ink-faint)",
                }}
              >
                <div
                  style={{
                    height: "100%",
                    width: `${updater.percent}%`,
                    background: "var(--cobalt)",
                    transition: "width var(--t-fast) var(--ease)",
                  }}
                />
              </div>
              <span className="ot-help" style={{ fontFamily: "var(--f-mono)", fontSize: "var(--fs-xs)" }}>
                {patch.downloadedLabel && sizeLabel
                  ? tx("{{downloaded}} of {{total}} ({{percent}}%)", { downloaded: patch.downloadedLabel, total: sizeLabel, percent: updater.percent })
                  : tx("{{percent}}% downloaded in background", { percent: updater.percent })}
              </span>
            </div>
          )}
          {updater.visible && isDelta && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }} data-testid="about-delta-layers">
              <span className="ot-help" style={{ color: "var(--ink-soft)" }}>
                {tx("Applies automatically on next launch — no reinstall needed.")}
              </span>
              {changedLayers.length > 0 && (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="ot-help">{tx("Changed layers:")}</span>
                  {changedLayers.map((layer) => (
                    <span key={layer} className="ot-badge no-dot">{layerLabel(layer)}</span>
                  ))}
                </div>
              )}
            </div>
          )}
          {updater.visible && updater.status?.release_name && (
            <div style={{ font: "600 13.5px var(--f-body)", color: "var(--ink)" }}>{updater.status.release_name}</div>
          )}
          {updater.visible && releaseNotes && (
            <p className="ot-help" style={{ whiteSpace: "pre-wrap", color: "var(--ink-soft)" }}>{releaseNotes}</p>
          )}
        </div>
      </section>

      <section className="ot-card" aria-labelledby="credits">
        <div className="ot-card-head"><div><h2 id="credits">{tx("Credits")}</h2><p>{tx("Parts of OpenTakeoff are built on open-source work.")}</p></div></div>
        <div className="ot-card-body" style={{ gap: 0, paddingTop: 10 }} data-credits>
          {CREDITS.map((c, i) => (
            <div key={c.what} style={{ padding: "14px 0", borderTop: i ? "1px solid var(--divider-soft)" : "none" }}>
              <div style={{ font: "600 14px var(--f-body)", color: "var(--ink)" }}>{c.what} <span style={{ fontWeight: 400, color: "var(--ink-muted)" }}>— {c.who}</span></div>
              <div style={{ font: "13.5px/1.55 var(--f-body)", color: "var(--ink-soft)", marginTop: 4 }}>{c.how}</div>
              <div style={{ marginTop: 8 }}><span className="ot-badge no-dot">{c.license}</span></div>
            </div>
          ))}
        </div>
      </section>

      <section className="ot-card" aria-labelledby="licenses">
        <div className="ot-card-head"><div><h2 id="licenses">{tx("Licenses")}</h2>
          <p><Tx k={"The ported tile engine and 3D view are used under the Apache License, Version 2.0 (<0>apache.org/licenses/LICENSE-2.0</0>). The tile engine's NOTICE:"} c={[<a className="ot-link" href="https://www.apache.org/licenses/LICENSE-2.0" target="_blank" rel="noopener noreferrer" />]} /></p></div></div>
        <div className="ot-card-body">
          <pre data-notice style={{ whiteSpace: "pre-wrap", font: "12px/1.6 var(--f-mono)", color: "var(--ink-soft)", background: "var(--paper-bright)", border: "1px solid var(--ink-faint)", borderRadius: 10, padding: "14px 16px", margin: 0 }}>{TILE_NOTICE}</pre>
        </div>
      </section>
    </div>
  );
}
