import { useEffect, useState } from "react";
import { authedFetch } from "../authToken.js";
import { Icon } from "../brand/icons.jsx";
import Notice from "./Notice.jsx";
import { tx } from "../i18n/index.js";
import { buildUploadProgressView } from "../lib/sheetPreviewModel.js";

function LiveSheetThumb({ sheet, onOpen }) {
  const [src, setSrc] = useState(null);
  useEffect(() => {
    if (!sheet?.preview_url) return undefined;
    let live = true;
    let objUrl = null;
    authedFetch(sheet.preview_url)
      .then((r) => (r.ok ? r.blob() : null))
      .then((blob) => {
        if (live && blob) {
          objUrl = URL.createObjectURL(blob);
          setSrc(objUrl);
        }
      })
      .catch(() => {});
    return () => {
      live = false;
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [sheet?.preview_url]);

  const code = sheet.sheet_no || sheet.layout || tx("p.{{page}}", { page: sheet.page });
  return (
    <button
      type="button"
      className="ds-up-live-card"
      onClick={onOpen}
      title={tx("Preview {{code}}", { code })}
    >
      <span className="ds-up-live-pic">
        {src ? (
          <img src={src} alt={tx("Preview of {{code}}", { code })} />
        ) : (
          <svg viewBox="0 0 48 36" aria-hidden="true">
            <rect x="3" y="3" width="42" height="30" />
            <rect x="31" y="25" width="14" height="8" />
          </svg>
        )}
        <span className="ds-up-live-zoom" aria-hidden="true"><Icon name="zoomIn" size={14} /></span>
      </span>
      <span className="ds-up-live-cap">
        <span className="ds-no">{code}</span>
        {sheet.sheet_title && <span className="ds-title">{sheet.sheet_title}</span>}
      </span>
    </button>
  );
}

function stageText(id, fallback) {
  switch (id) {
    case "upload": return tx("Upload");
    case "converting_dwg": return tx("Convert DWG");
    case "detecting_sheets": return tx("Detect sheets");
    case "rendering_sheets": return tx("Render sheets");
    case "saving": return tx("Save PDF");
    default: return fallback || id;
  }
}

function StagesRow({ stages }) {
  return (
    <ol className="ds-up-stages">
      {stages.map((st) => (
        <li key={st.id} data-state={st.state}>{stageText(st.id, st.label)}</li>
      ))}
    </ol>
  );
}

export default function UploadProgressPanel({
  uploading = false,
  uploadProg = null,
  uploadMsg = "",
  onCancelUpload = null,
  cadJobs = [],
  onCancelCadJob = null,
  onDismissCadJob = null,
  onPreviewLiveSheets = null,
}) {
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);
  const hasRunningJobs = (cadJobs || []).some((j) => j && (j.state === "queued" || j.state === "running"));

  useEffect(() => {
    if (!hasRunningJobs) return undefined;
    setNowSec(Date.now() / 1000);
    const id = setInterval(() => setNowSec(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, [hasRunningJobs]);

  const view = buildUploadProgressView({ uploading, uploadProg, cadJobs, nowSec });
  if (!view.hasActivity && !uploadMsg) return null;

  return (
    <div className="ds-up-wrap" data-testid="upload-progress-panel">
      {view.upload && (
        <div className="ds-up-card" role="status" aria-live="polite">
          <div className="ds-up-head">
            <div className="ds-up-title-group">
              <span className="rd-spinner" aria-hidden="true" />
              <span className="ds-up-title">
                {view.upload.file
                  ? tx("Uploading {{file}}", { file: view.upload.file })
                  : tx("Preparing upload…")}
                {view.upload.fileCount > 1 ? ` (${view.upload.fileIndex + 1}/${view.upload.fileCount})` : ""}
              </span>
              {view.upload.chunks > 1 && (
                <span className="ds-up-meta">
                  {tx("part {{chunk}}/{{chunks}}", { chunk: view.upload.chunk, chunks: view.upload.chunks })}
                </span>
              )}
            </div>
            <div className="ds-up-right">
              {view.upload.total > 0 && (
                <span className="ds-up-meta">
                  {tx("{{loaded}} / {{total}} MB", { loaded: view.upload.loadedMb, total: view.upload.totalMb })}
                </span>
              )}
              <span className="ds-up-pct">{view.upload.pct}%</span>
              {onCancelUpload && (
                <button type="button" className="ot-btn ot-btn-sm" onClick={onCancelUpload}>
                  {tx("Cancel")}
                </button>
              )}
            </div>
          </div>
          <div
            className={`ot-progress ds-up-bar${view.upload.indeterminate ? " is-indeterminate" : ""}`}
            role="progressbar"
            aria-label={tx("Upload progress")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={view.upload.pct}
          >
            <span style={{ width: `${view.upload.pct}%` }} />
          </div>
        </div>
      )}

      {view.activeJobs.map((job) => (
        <div key={job.job_id} className="ds-up-card" role="status" aria-live="polite" data-cad-job={job.job_id}>
          <div className="ds-up-head">
            <div className="ds-up-title-group">
              <span className="rd-spinner" aria-hidden="true" />
              <span className="ds-up-title">{tx("Converting {{file}}", { file: job.filename })}</span>
              <span className="ds-up-meta">{job.stageLabel}</span>
            </div>
            <div className="ds-up-right">
              {job.sheetsTotal > 0 && (
                <span className="ds-up-meta">
                  {tx("{{done}} of {{total}} sheets", { done: job.sheetsDone, total: job.sheetsTotal })}
                </span>
              )}
              {job.elapsedLabel && <span className="ds-up-meta">{job.elapsedLabel}</span>}
              <span className="ds-up-pct">{job.pct}%</span>
              {onCancelCadJob && (
                <button type="button" className="ot-btn ot-btn-sm" onClick={() => onCancelCadJob(job.job_id)}>
                  {tx("Cancel")}
                </button>
              )}
            </div>
          </div>
          <div
            className="ot-progress ds-up-bar"
            role="progressbar"
            aria-label={tx("CAD conversion progress")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={job.pct}
          >
            <span style={{ width: `${job.pct}%` }} />
          </div>
          <StagesRow stages={job.stages} />
          {job.liveSheets.length > 0 && (
            <div className="ds-up-live-section">
              <div className="ds-up-live-label">
                {tx("Converted sheets ready to preview ({{count}})", { count: job.liveSheets.length })}
              </div>
              <div className="ds-up-live-grid">
                {job.liveSheets.map((s, idx) => (
                  <LiveSheetThumb
                    key={`${job.job_id}-${s.page}`}
                    sheet={s}
                    onOpen={() => onPreviewLiveSheets?.(job.liveSheets, idx)}
                  />
                ))}
              </div>
            </div>
          )}
        </div>
      ))}

      {view.failedJobs.map((job) => (
        <Notice
          key={job.job_id}
          tone={job.state === "cancelled" ? "info" : "danger"}
          onClose={onDismissCadJob ? () => onDismissCadJob(job.job_id) : undefined}
        >
          <b>{job.filename}</b> — {job.error || tx("CAD conversion did not finish.")}
        </Notice>
      ))}

      {!uploading && uploadMsg && (
        <p className="pw-note" role="status">{uploadMsg}</p>
      )}
    </div>
  );
}
