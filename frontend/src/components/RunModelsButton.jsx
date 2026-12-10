// "Run models" on the canvas bar: the AI vision drawing models (walls, doors, windows), one click from the plan.
// Each entry hands off to the model suite for the sheet (otp:open-suite; TakeoffCanvas sets suiteForced / suiteChoice).
// reviews {kind: n}: a model's review still waiting on n items; the button shows the count and the menu reopens it
// (onReview) where it was left.
import { useEffect, useRef, useState } from "react";
import { useAddedModels } from "../hooks/useAiAccount.js";
import { ScanStar } from "../brand/marks.jsx";
import { tx } from "../i18n/index.js";
import "./aiTakeoffLauncher.css";

const MODELS = [
  { id: "walls" },
  { id: "doors" },
  { id: "windows" },
];

function label(id) {
  return { walls: tx("Walls"), doors: tx("Doors"), windows: tx("Windows") }[id];
}

function reviewLabel(id, n) {
  return { doors: tx("Review doors ({{n}} left)", { n }), walls: tx("Review walls ({{n}} left)", { n }),
    windows: tx("Review windows ({{n}} left)", { n }), floors: tx("Review floors ({{n}} left)", { n }) }[id];
}

export default function RunModelsButton({ projectId, sheetId, reviews = {}, onReview }) {
  const added = useAddedModels();
  const [open, setOpen] = useState(false);
  const wrap = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e) => { if (wrap.current && !wrap.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  if (!projectId || !sheetId) return null;
  const offered = MODELS.filter(({ id }) => added[id]);
  const waiting = Object.entries(reviews || {}).filter(([, n]) => n > 0);
  const waitingN = waiting.reduce((a, [, n]) => a + n, 0);
  const run = (id) => {
    setOpen(false);
    window.dispatchEvent(new CustomEvent("otp:open-suite", { detail: { projectId, kind: id, sheetId }, cancelable: true }));
  };
  return (
    <span ref={wrap} className="rm-wrap" style={{ position: "relative", display: "inline-flex" }}>
      <button type="button" className="ait-trigger" aria-haspopup="menu" aria-expanded={open} data-testid="run-models"
        title={tx("Run the AI vision drawing models on this sheet")} onClick={() => setOpen((o) => !o)}>
        <ScanStar size={13} /><span>{tx("Run models")}</span>
        {waitingN > 0 && <span data-testid="run-models-badge" aria-label={tx("{{n}} waiting for review", { n: waitingN })}
          style={{ minWidth: 18, height: 18, padding: "0 5px", borderRadius: 9, background: "var(--cobalt)", color: "var(--paper-bright)",
            font: "600 var(--fs-xs)/18px var(--f-body)", textAlign: "center" }}>{waitingN}</span>}
      </button>
      {open && (
        <div role="menu" className="rm-menu" data-testid="run-models-menu"
          style={{ position: "absolute", top: "calc(100% + 4px)", right: 0, zIndex: 400, width: 300, padding: "var(--sp-2)", background: "var(--paper-bright)",
            border: "1px solid var(--ink-faint)", borderRadius: "var(--r-1)", boxShadow: "var(--shadow-2)", display: "flex", flexDirection: "column", gap: 2 }}>
          {waiting.map(([id, n]) => (
            <button key={`review-${id}`} type="button" role="menuitem" className="ot-btn ot-btn-sm" data-testid={`run-models-review-${id}`}
              style={{ margin: "2px 8px 6px", justifyContent: "flex-start" }} onClick={() => { setOpen(false); onReview?.(id); }}>
              {reviewLabel(id, n)}
            </button>
          ))}
          {offered.map(({ id }) => (
            <div key={id} className="rm-item" data-model={id} style={{ padding: "6px 8px", borderRadius: "var(--r-1)" }}>
              <button type="button" role="menuitem" className="as-link-btn" onClick={() => run(id)}
                style={{ font: "600 var(--fs-m) var(--f-body)", padding: 0, textAlign: "left" }}>
                {label(id)}
              </button>
              <div style={{ font: "var(--fs-xs) var(--f-body)", color: "var(--ink-muted)" }}>
                {tx("Runs with your Google Gemini or Claude sign-in.")}
              </div>
            </div>
          ))}
          {added.loaded && !offered.length && (
            <a href="/settings#account-ai" role="menuitem" className="as-link-btn" data-testid="run-models-settings"
              style={{ padding: "6px 8px", font: "var(--fs-s) var(--f-body)" }}>{tx("Sign in with Google or Claude in Settings")}</a>
          )}
        </div>
      )}
    </span>
  );
}
