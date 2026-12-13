// Pure 1-point & 2-point visual sheet alignment math and payload builder.
// Mirrors backend/bim_levels.py::set_sheet_manual_alignment so live UI preview
// (rotation angle, scale, origin, pixel coordinates) matches server persistence 1:1.

export const CANVAS_PX_PER_PT = 2.0;

/** Split a canvas sheet key ("plans.pdf#2" or "plans.pdf") into { file, page }. */
export function parseSheetId(sheetId) {
  const raw = String(sheetId || "").trim();
  if (!raw) return { file: "", page: 1 };
  const hashIdx = raw.lastIndexOf("#");
  if (hashIdx > 0) {
    const pageNum = Number.parseInt(raw.slice(hashIdx + 1), 10);
    if (Number.isFinite(pageNum) && pageNum >= 1) {
      return { file: raw.slice(0, hashIdx), page: pageNum };
    }
  }
  return { file: raw, page: 1 };
}

/** Primary full-page rendered image URL (returns X-Sheet-Page-Pt + X-Sheet-Img-Px headers). */
export function sheetImageUrl(projectId, sheetId, px = 1400) {
  const q = new URLSearchParams({ sheet: String(sheetId || ""), px: String(px) });
  return `/api/projects/${encodeURIComponent(projectId)}/canvas/sheet-image?${q.toString()}`;
}

/** Fallback cached thumbnail URL for a source PDF page. */
export function sheetThumbUrl(projectId, sheetId, width = 1400) {
  const { file, page } = parseSheetId(sheetId);
  return `/api/projects/${encodeURIComponent(projectId)}/canvas/thumb/${encodeURIComponent(file)}?page=${page}&w=${width}`;
}

/** Parse "w_pt,h_pt" from X-Sheet-Page-Pt header into canvas pixel dimensions (2.0 px/pt). */
export function parsePagePtHeader(headerValue) {
  const parts = String(headerValue || "").split(",").map((s) => Number(s.trim()));
  if (parts.length < 2 || !Number.isFinite(parts[0]) || !Number.isFinite(parts[1])) return null;
  if (parts[0] <= 0 || parts[1] <= 0) return null;
  return {
    wPt: parts[0],
    hPt: parts[1],
    canvasW: parts[0] * CANVAS_PX_PER_PT,
    canvasH: parts[1] * CANVAS_PX_PER_PT,
  };
}

/** Normalize angle to (-180, 180] rounded to 4 decimals (parity with bim_levels._normalize_deg). */
export function normalizeAngleDeg(deg) {
  const n = Number(deg);
  if (!Number.isFinite(n)) return 0;
  const d = (((n + 180) % 360) + 360) % 360 - 180;
  return Math.abs(d + 180) < 1e-9 ? 180 : Math.round(d * 10000) / 10000;
}

/** Convert normalized [0..1] click position on the rendered image into 2.0 px/pt canvas pixels. */
export function clickToCanvasPx(normX, normY, canvasW, canvasH) {
  const u = Math.max(0, Math.min(1, Number(normX) || 0));
  const v = Math.max(0, Math.min(1, Number(normY) || 0));
  const w = Number(canvasW) > 0 ? Number(canvasW) : 1;
  const h = Number(canvasH) > 0 ? Number(canvasH) : 1;
  return [
    Math.round(u * w * 100) / 100,
    Math.round(v * h * 100) / 100,
  ];
}

/**
 * Compute live preview metrics for 1-point origin pin, 2-point X-axis alignment,
 * or 2-point full world-coordinate alignment.
 */
export function computeTwoPointAlignmentPreview({
  p1Px = null,
  p2Px = null,
  target1M = [0, 0],
  target2M = null,
  mode = "x_axis",
  currentMpp = 0,
  currentRotDeg = 0,
} = {}) {
  if (!Array.isArray(p1Px) || p1Px.length < 2 || !Number.isFinite(p1Px[0]) || !Number.isFinite(p1Px[1])) {
    return {
      valid: false,
      mode: "none",
      error: "Pick Point 1 on the sheet",
      pixelDistance: 0,
      worldDistanceM: null,
      rotationDeg: normalizeAngleDeg(currentRotDeg),
      metersPerPx: Number(currentMpp) > 0 ? Number(currentMpp) : null,
      originPx: null,
    };
  }

  const x1 = Number(p1Px[0]);
  const y1 = Number(p1Px[1]);
  const t1x = Array.isArray(target1M) && Number.isFinite(Number(target1M[0])) ? Number(target1M[0]) : 0;
  const t1y = Array.isArray(target1M) && Number.isFinite(Number(target1M[1])) ? Number(target1M[1]) : 0;
  const baseMpp = Number(currentMpp) > 0 ? Number(currentMpp) : 0;

  // 1-point origin pin
  if (!p2Px || mode === "one_point") {
    const rotDeg = normalizeAngleDeg(currentRotDeg);
    const theta = (rotDeg * Math.PI) / 180;
    let originPx = [x1, y1];
    if (baseMpp > 0) {
      const c = Math.cos(theta);
      const s = Math.sin(theta);
      originPx = [
        Math.round((x1 - (t1x * c + t1y * s) / baseMpp) * 100) / 100,
        Math.round((y1 - (-t1x * s + t1y * c) / baseMpp) * 100) / 100,
      ];
    }
    return {
      valid: true,
      mode: "one_point",
      error: "",
      pixelDistance: 0,
      worldDistanceM: null,
      rotationDeg: rotDeg,
      metersPerPx: baseMpp > 0 ? baseMpp : null,
      originPx,
    };
  }

  if (!Array.isArray(p2Px) || p2Px.length < 2 || !Number.isFinite(p2Px[0]) || !Number.isFinite(p2Px[1])) {
    return {
      valid: false,
      mode,
      error: "Invalid Point 2 pixel coordinates",
      pixelDistance: 0,
      worldDistanceM: null,
      rotationDeg: normalizeAngleDeg(currentRotDeg),
      metersPerPx: baseMpp > 0 ? baseMpp : null,
      originPx: null,
    };
  }

  const x2 = Number(p2Px[0]);
  const y2 = Number(p2Px[1]);
  const dpX = x2 - x1;
  const dpY = y2 - y1;
  const lenPx = Math.hypot(dpX, dpY);
  if (lenPx < 1e-6) {
    return {
      valid: false,
      mode,
      error: "Point 1 and Point 2 must be distinct",
      pixelDistance: 0,
      worldDistanceM: null,
      rotationDeg: normalizeAngleDeg(currentRotDeg),
      metersPerPx: baseMpp > 0 ? baseMpp : null,
      originPx: null,
    };
  }

  // 2-point full world target coordinates (sets origin, rotation, and scale)
  if (mode === "two_point_coords" && Array.isArray(target2M) && target2M.length >= 2) {
    const t2x = Number(target2M[0]);
    const t2y = Number(target2M[1]);
    if (!Number.isFinite(t2x) || !Number.isFinite(t2y)) {
      return {
        valid: false,
        mode: "two_point_coords",
        error: "Enter valid numeric world coordinates for Point 2",
        pixelDistance: Math.round(lenPx * 100) / 100,
        worldDistanceM: null,
        rotationDeg: normalizeAngleDeg(currentRotDeg),
        metersPerPx: baseMpp > 0 ? baseMpp : null,
        originPx: null,
      };
    }
    const dtX = t2x - t1x;
    const dtY = t2y - t1y;
    const lenM = Math.hypot(dtX, dtY);
    if (lenM < 1e-6) {
      return {
        valid: false,
        mode: "two_point_coords",
        error: "Target 1 and Target 2 must be distinct",
        pixelDistance: Math.round(lenPx * 100) / 100,
        worldDistanceM: 0,
        rotationDeg: normalizeAngleDeg(currentRotDeg),
        metersPerPx: baseMpp > 0 ? baseMpp : null,
        originPx: null,
      };
    }
    const mpp = lenM / lenPx;
    const anglePx = Math.atan2(dpY, dpX);
    const angleM = Math.atan2(dtY, dtX);
    const theta = angleM - anglePx;
    const rotDeg = normalizeAngleDeg((theta * 180) / Math.PI);
    const c = Math.cos(theta);
    const s = Math.sin(theta);
    const originPx = [
      Math.round((x1 - (t1x * c + t1y * s) / mpp) * 100) / 100,
      Math.round((y1 - (-t1x * s + t1y * c) / mpp) * 100) / 100,
    ];
    return {
      valid: true,
      mode: "two_point_coords",
      error: "",
      pixelDistance: Math.round(lenPx * 100) / 100,
      worldDistanceM: Math.round(lenM * 1000) / 1000,
      rotationDeg: rotDeg,
      metersPerPx: Math.round(mpp * 1e6) / 1e6,
      originPx,
    };
  }

  // 2-point origin + X-axis direction (p1 -> p2 aligns to world +X axis)
  const theta = -Math.atan2(dpY, dpX);
  const rotDeg = normalizeAngleDeg((theta * 180) / Math.PI);
  let originPx = [x1, y1];
  if (baseMpp > 0) {
    const c = Math.cos(theta);
    const s = Math.sin(theta);
    originPx = [
      Math.round((x1 - (t1x * c + t1y * s) / baseMpp) * 100) / 100,
      Math.round((y1 - (-t1x * s + t1y * c) / baseMpp) * 100) / 100,
    ];
  }
  return {
    valid: true,
    mode: "x_axis",
    error: "",
    pixelDistance: Math.round(lenPx * 100) / 100,
    worldDistanceM: baseMpp > 0 ? Math.round(lenPx * baseMpp * 1000) / 1000 : null,
    rotationDeg: rotDeg,
    metersPerPx: baseMpp > 0 ? baseMpp : null,
    originPx,
  };
}

/**
 * Build the JSON payload for PUT /api/projects/{id}/bim/align-sheets/{sheet_id}.
 */
export function buildSheetAlignmentPayload({
  p1Px = null,
  p2Px = null,
  target1M = [0, 0],
  target2M = null,
  mode = "x_axis",
  floorIndex = null,
} = {}) {
  if (!Array.isArray(p1Px) || p1Px.length < 2) {
    throw new Error("Point 1 is required");
  }
  const t1x = Number(target1M?.[0] ?? 0);
  const t1y = Number(target1M?.[1] ?? 0);
  if (!Number.isFinite(t1x) || !Number.isFinite(t1y)) {
    throw new Error("Target 1 coordinates must be finite numbers");
  }

  const payload = {
    p1_px: [Number(p1Px[0]), Number(p1Px[1])],
    target1_m: [t1x, t1y],
  };

  if (mode !== "one_point" && Array.isArray(p2Px) && p2Px.length >= 2) {
    payload.p2_px = [Number(p2Px[0]), Number(p2Px[1])];
    if (mode === "two_point_coords" && Array.isArray(target2M) && target2M.length >= 2) {
      const t2x = Number(target2M[0]);
      const t2y = Number(target2M[1]);
      if (!Number.isFinite(t2x) || !Number.isFinite(t2y)) {
        throw new Error("Target 2 coordinates must be finite numbers");
      }
      payload.target2_m = [t2x, t2y];
    }
  }

  if (floorIndex !== null && floorIndex !== undefined && Number.isInteger(Number(floorIndex))) {
    payload.floor_index = Number(floorIndex);
  }

  return payload;
}
