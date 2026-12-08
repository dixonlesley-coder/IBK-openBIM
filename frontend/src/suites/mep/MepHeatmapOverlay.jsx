// Interactive View #1 — Live Pressure Heatmap Overlay & Hover Probe Legend.
import { useMemo } from "react";
import { tx } from "../../i18n/index.js";
import { probeHeatmapAt } from "./mepGeometry.js";
export { probeHeatmapAt };

function lerp(a, b, t) {
  return a + (b - a) * Math.max(0, Math.min(1, t));
}

function rampColor(kpa, minKpa, maxKpa, targetKpa) {
  // Anchor amber at target_residual_kpa so red = below SNI target, teal = healthy margin.
  const low = Math.min(minKpa, targetKpa * 0.6);
  const high = Math.max(maxKpa, targetKpa * 1.4, low + 20);
  if (kpa < targetKpa) {
    const t = targetKpa > low ? (kpa - low) / (targetKpa - low) : 0;
    return [
      Math.round(lerp(217, 224, t)), // #D93838 -> #E0A53A
      Math.round(lerp(56, 165, t)),
      Math.round(lerp(56, 58, t)),
    ];
  }
  const t = high > targetKpa ? (kpa - targetKpa) / (high - targetKpa) : 1;
  return [
    Math.round(lerp(224, 43, t)), // #E0A53A -> #2BB6A3
    Math.round(lerp(165, 182, t)),
    Math.round(lerp(58, 163, t)),
  ];
}

export function MepHeatmapSvg({ grid, targetKpa = 100, scale = 1, showLabels = true }) {
  const rendered = useMemo(() => {
    if (!grid || !grid.cols || !grid.rows || !Array.isArray(grid.values) || typeof document === "undefined") {
      return null;
    }
    const { cols, rows, values, cell_px: cellPx, origin_px: originPx = [0, 0], samples = [] } = grid;
    const canvas = document.createElement("canvas");
    canvas.width = cols;
    canvas.height = rows;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    const img = ctx.createImageData(cols, rows);
    const data = img.data;
    const minKpa = Number.isFinite(grid.min) ? grid.min : 0;
    const maxKpa = Number.isFinite(grid.max) ? grid.max : 200;
    // Corridor fade radius: ~8 cells or ~18% of span so blank corners fade cleanly
    const fadeR = Math.max(cellPx * 6, Math.hypot(cols * cellPx, rows * cellPx) * 0.22);

    for (let r = 0; r < rows; r++) {
      const py = originPx[1] + (r + 0.5) * cellPx;
      for (let c = 0; c < cols; c++) {
        const idx = r * cols + c;
        const val = Number(values[idx]);
        const pIdx = idx * 4;
        if (!Number.isFinite(val)) {
          data[pIdx + 3] = 0;
          continue;
        }
        let alpha = 195;
        if (samples.length > 0) {
          const px = originPx[0] + (c + 0.5) * cellPx;
          let dMin = Infinity;
          for (let i = 0; i < samples.length; i++) {
            const d = Math.hypot(samples[i].x - px, samples[i].y - py);
            if (d < dMin) dMin = d;
          }
          if (dMin > fadeR) {
            alpha = 0;
          } else if (dMin > fadeR * 0.55) {
            alpha = Math.round(195 * (1 - (dMin - fadeR * 0.55) / (fadeR * 0.45)));
          }
        }
        const [cr, cg, cb] = rampColor(val, minKpa, maxKpa, targetKpa);
        data[pIdx] = cr;
        data[pIdx + 1] = cg;
        data[pIdx + 2] = cb;
        data[pIdx + 3] = alpha;
      }
    }
    ctx.putImageData(img, 0, 0);
    return {
      url: canvas.toDataURL("image/png"),
      x: originPx[0],
      y: originPx[1],
      w: cols * cellPx,
      h: rows * cellPx,
    };
  }, [grid, targetKpa]);

  if (!grid || !rendered) return null;
  const z = Math.max(0.1, scale || 1);

  return (
    <g data-mep-heatmap="true" style={{ pointerEvents: "none" }}>
      <image
        href={rendered.url}
        x={rendered.x}
        y={rendered.y}
        width={rendered.w}
        height={rendered.h}
        preserveAspectRatio="none"
        opacity={0.62}
      />
      {(grid.samples || []).map((s) => {
        const pass = s.kpa >= targetKpa;
        return (
          <g key={s.node_id}>
            <circle
              cx={s.x}
              cy={s.y}
              r={5 / z}
              fill={pass ? "#2BB6A3" : "#D93838"}
              stroke="#ffffff"
              strokeWidth={1.5 / z}
            />
            {showLabels && z >= 0.35 && (
              <text
                x={s.x}
                y={s.y - 8 / z}
                textAnchor="middle"
                fontSize={10 / z}
                fontWeight={700}
                fontFamily="Space Mono, monospace"
                fill={pass ? "#0f5132" : "#991b1b"}
                stroke="#ffffff"
                strokeWidth={3 / z}
                paintOrder="stroke"
              >
                {`${Math.round(s.kpa)} kPa`}
              </text>
            )}
          </g>
        );
      })}
    </g>
  );
}

export function MepHeatmapLegend({ grid, targetKpa = 100, probe = null }) {
  if (!grid) return null;
  const minKpa = Number.isFinite(grid.min) ? grid.min : 0;
  const maxKpa = Number.isFinite(grid.max) ? grid.max : 0;
  const passAll = minKpa >= targetKpa;
  const low = Math.min(minKpa, targetKpa * 0.6);
  const high = Math.max(maxKpa, targetKpa * 1.4, low + 20);
  const targetPct = Math.max(4, Math.min(96, ((targetKpa - low) / (high - low)) * 100));

  return (
    <div className="mep-heatmap-legend" role="status" aria-label={tx("Pressure heatmap legend")}>
      <div className="mep-kv">
        <strong>{tx("Residual pressure")}</strong>
        <span className={`mep-badge ${passAll ? "mep-badge-ok" : "mep-badge-danger"}`}>
          {passAll ? tx("PASS") : tx("LOW")}
        </span>
      </div>
      <svg width="100%" height="14" viewBox="0 0 180 14" style={{ display: "block", margin: "5px 0 3px" }}>
        <defs>
          <linearGradient id="mep-hm-grad" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="#D93838" />
            <stop offset={`${targetPct.toFixed(1)}%`} stopColor="#E0A53A" />
            <stop offset="100%" stopColor="#2BB6A3" />
          </linearGradient>
        </defs>
        <rect x="0" y="2" width="180" height="8" rx="2" fill="url(#mep-hm-grad)" stroke="var(--ink-faint)" strokeWidth="0.8" />
        <line x1={(targetPct / 100) * 180} y1="0" x2={(targetPct / 100) * 180} y2="12" stroke="var(--ink)" strokeWidth="1.5" />
      </svg>
      <div className="mep-kv mep-mono">
        <span>{`${Math.round(minKpa)}`}</span>
        <span>{tx("Target {{v}} kPa", { v: Math.round(targetKpa) })}</span>
        <span>{`${Math.round(maxKpa)}`}</span>
      </div>
      {probe && (
        <div style={{ marginTop: 6, paddingTop: 5, borderTop: "1px solid var(--ink-faint)" }} className="mep-kv">
          <span className="mep-kv-label">{probe.nearest ? probe.nearest.node_id : tx("Probe")}</span>
          <span className={`mep-badge ${probe.kpa >= targetKpa ? "mep-badge-ok" : "mep-badge-danger"}`}>
            {`${probe.kpa.toFixed(1)} kPa`}
          </span>
        </div>
      )}
    </div>
  );
}
