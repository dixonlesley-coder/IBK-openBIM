"""Views fallback: when the local text/title reader (plan_views) finds no plan view on a sheet,
send the rendered sheet PNG to Claude/Gemini multimodal vision via ``ai_features.vision_json("views", ...)``
to locate floor-plan viewports and convert normalized coordinates back into PDF points.

Falls back to local vector/title heuristics (``plan_views.local_views`` and full-page title-block check)
when ``ai_features.vision_available()`` is False or the user is signed out.
Shadow mode (OTP_VIEWS_VLM_SHADOW, default ON): every plan view found by vision is returned as a question
for review rather than set automatically until OTP_VIEWS_VLM_SHADOW=0.
"""
from __future__ import annotations

import logging
import os
import re
import time

log = logging.getLogger("otp.views_vlm")

CONFIDENCE = 0.6
MIN_BOX = 0.10
NOT_PLAN = re.compile(r"ELEVATION|SECTION|DETAIL|CEILING|RCP|REFLECTED", re.I)
LONG_SIDE = 1536
TIMEOUT = 90.0

_VIEWS_SYSTEM = (
    "You inspect architectural and engineering plan sheets. "
    "Respond with JSON only, no prose."
)
_VIEWS_PROMPT = (
    "Inspect this sheet image and detect every drawing viewport (especially floor plans). "
    "Return JSON in this exact shape:\n"
    '{"floor_plan": true|false, "title": "<main plan title or empty>", "p_true": 0.0-1.0, '
    '"bbox_norm": [x0, y0, x1, y1], '
    '"views": [{"label": "<title>", "kind": "plan"|"table"|"other", "scale": "<e.g. 1/8\"=1\'-0\" or null>", '
    '"bbox_norm": [x0, y0, x1, y1], "confidence": 0.0-1.0}]}\n'
    "All bbox_norm coordinates must be normalized fractions [0.0..1.0] of image width/height with x0 < x1 and y0 < y1."
)


def _env_enabled() -> bool:
    raw = os.getenv("OTP_VIEWS_VLM", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def settings() -> tuple[str, str, bool]:
    """(provider, model_tag, on): True when OTP_VIEWS_VLM is enabled and AI vision is ready."""
    if not _env_enabled():
        return "", "", False
    try:
        import ai_features
        ok = bool(ai_features.vision_available())
    except Exception:  # noqa: BLE001
        ok = False
    return ("ai_features", "views", ok) if ok else ("", "", False)


def shadow() -> bool:
    return os.getenv("OTP_VIEWS_VLM_SHADOW", "1").strip().lower() not in ("0", "false", "no", "off")


def _clamp_box_norm(raw) -> list[float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        vals = [float(v) for v in raw]
    except (TypeError, ValueError):
        return None
    if any(v > 1.0 for v in vals):
        vals = [v / 1000.0 for v in vals]
    x0, y0, x1, y1 = vals
    x0, x1 = max(0.0, min(1.0, min(x0, x1))), max(0.0, min(1.0, max(x0, x1)))
    y0, y1 = max(0.0, min(1.0, min(y0, y1))), max(0.0, min(1.0, max(y0, y1)))
    if x1 <= x0 or y1 <= y0:
        return None
    return [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]


def _norm_to_pt(box_norm: list[float], page_w: float, page_h: float) -> list[float]:
    return [
        round(box_norm[0] * page_w, 2),
        round(box_norm[1] * page_h, 2),
        round(box_norm[2] * page_w, 2),
        round(box_norm[3] * page_h, 2),
    ]


def _normalize_views(ans: dict, page_w: float, page_h: float) -> list[dict]:
    out = []
    for v in ans.get("views") or []:
        if not isinstance(v, dict):
            continue
        box = _clamp_box_norm(v.get("bbox_norm") or v.get("bbox_2d"))
        if not box:
            continue
        label = str(v.get("label") or v.get("title") or "").strip()
        kind = str(v.get("kind") or ("plan" if not NOT_PLAN.search(label) else "other")).strip().lower()
        if kind not in ("plan", "table", "other"):
            kind = "plan" if not NOT_PLAN.search(label) else "other"
        out.append({
            "label": label,
            "kind": kind,
            "scale": v.get("scale"),
            "bbox_norm": box,
            "bbox_pt": _norm_to_pt(box, page_w, page_h),
            "confidence": v.get("confidence", ans.get("p_true")),
        })
    return out


def _post(png: bytes, page_w: float = 1.0, page_h: float = 1.0) -> dict:
    """Send rendered sheet PNG to Claude/Gemini vision via ai_features.vision_json."""
    import ai_features
    t0 = time.monotonic()
    ans = ai_features.vision_json(
        "views",
        png,
        "image/png",
        _VIEWS_PROMPT,
        system=_VIEWS_SYSTEM,
        max_tokens=2048,
    )
    if not isinstance(ans, dict):
        raise ai_features.AiFeatureError("views vision returned a non-object JSON payload", feature="views")
    ans = dict(ans)
    ans.setdefault("secs", round(time.monotonic() - t0, 3))
    views = _normalize_views(ans, page_w, page_h)
    if views:
        ans["views"] = views
        if "bbox_norm" not in ans and "bbox_2d" not in ans:
            plan_views_list = [v for v in views if v["kind"] == "plan"]
            best = plan_views_list[0] if plan_views_list else views[0]
            ans["bbox_norm"] = best["bbox_norm"]
            ans.setdefault("title", best["label"])
            if "floor_plan" not in ans:
                ans["floor_plan"] = best["kind"] == "plan"
            if ans.get("p_true") is None and best.get("confidence") is not None:
                ans["p_true"] = best["confidence"]
    return ans


def _local_fallback_views(pdf_path, page_number: int, page_w: float, page_h: float) -> list[dict]:
    """Free local vector/text-layer heuristic when vision_available() is False or signed out."""
    import plan_views
    out = []
    try:
        local = plan_views.local_views(pdf_path, page_number)
    except Exception:  # noqa: BLE001
        local = []
    for v in local:
        lo = float(v.get("lo", 0.0))
        hi = float(v.get("hi", 1.0))
        y1 = min(1.0, max(0.05, float(v.get("y", 0.95))))
        box = _clamp_box_norm([lo, 0.0, hi, y1])
        if not box:
            continue
        out.append({
            "label": str(v.get("title") or ""),
            "kind": str(v.get("kind") or "plan"),
            "scale": v.get("scale"),
            "bbox_norm": box,
            "bbox_pt": _norm_to_pt(box, page_w, page_h),
            "confidence": 0.7 if v.get("kind") == "plan" else 0.5,
            "source": "local_heuristic",
        })
    if not out:
        try:
            names = plan_views.sheet_names(pdf_path, page_number)
        except Exception:  # noqa: BLE001
            names = []
        plan_titles = [t for t in names if not NOT_PLAN.search(t)]
        if plan_titles:
            box = [0.02, 0.02, 0.88, 0.96]
            out.append({
                "label": plan_titles[0],
                "kind": "plan",
                "scale": None,
                "bbox_norm": box,
                "bbox_pt": _norm_to_pt(box, page_w, page_h),
                "confidence": 0.6,
                "source": "local_heuristic",
            })
    return out


def judge(ans: dict, confidence: float = None, *, page_w: float | None = None, page_h: float | None = None) -> dict:
    """{'status': 'view' | 'question' | 'none', 'view'?: {kind, bbox_norm, bbox_pt?, title, confidence}, 'why'}"""
    confidence = CONFIDENCE if confidence is None else confidence
    p = ans.get("p_true")
    box = _clamp_box_norm(ans.get("bbox_norm") if ans.get("bbox_norm") is not None else ans.get("bbox_2d"))
    title = str(ans.get("title") or "")
    views = ans.get("views") or []
    if (not ans.get("floor_plan") or not box) and views:
        plans = [v for v in views if isinstance(v, dict) and v.get("kind") == "plan" and not NOT_PLAN.search(str(v.get("label") or ""))]
        if plans:
            best = max(plans, key=lambda v: float(v.get("confidence") or 0.0))
            box = box or _clamp_box_norm(best.get("bbox_norm"))
            title = title or str(best.get("label") or "")
            p = p if p is not None else best.get("confidence")
            ans = {**ans, "floor_plan": True}
    if not ans.get("floor_plan"):
        return {"status": "none", "why": "the model sees no floor plan on the sheet"}
    if not box or (box[2] - box[0]) * (box[3] - box[1]) < MIN_BOX or NOT_PLAN.search(title):
        return {"status": "none", "why": "the model's plan is too small or titled as another kind of view"}
    view = {"kind": "plan", "bbox_norm": box, "title": title, "confidence": p}
    if page_w and page_h:
        view["bbox_pt"] = _norm_to_pt(box, page_w, page_h)
    if p is None or p < confidence:
        return {"status": "question",
                "why": f"the model thinks this is a floor plan but is not sure (confidence {p if p is not None else 'unknown'})",
                "view": view}
    return {"status": "view", "why": "vision fallback", "view": {**view, "source": "views_vlm"}}


def detect_views(pdf_path, page_number: int) -> dict:
    """Detect viewports on one page (0-based), returning normalized & PDF-point bounding boxes."""
    import pdfdoc
    w, h = pdfdoc.page_size(pdf_path, page_number + 1)
    _, _, ok = settings()
    if ok:
        try:
            png = pdfdoc.render_png(pdf_path, page_number + 1, scale=LONG_SIDE / max(w, h, 1.0))
            ans = _post(png, w, h)
            views = ans.get("views") or _normalize_views(ans, w, h)
            if not views and ans.get("floor_plan"):
                box = _clamp_box_norm(ans.get("bbox_norm") or ans.get("bbox_2d"))
                if box:
                    views = [{"label": ans.get("title") or "", "kind": "plan", "scale": None,
                              "bbox_norm": box, "bbox_pt": _norm_to_pt(box, w, h), "confidence": ans.get("p_true")}]
            return {"status": "ok", "source": "vision", "page_pt": [w, h], "views": views}
        except Exception as e:  # noqa: BLE001
            log.warning("views_vlm vision detection failed for %s p%s: %s", pdf_path, page_number, e)
    views = _local_fallback_views(pdf_path, page_number, w, h)
    return {"status": "fallback", "source": "local_heuristic", "page_pt": [w, h], "views": views}


def fallback_view(pdf_path, page_number: int) -> dict:
    """The fallback for one page (0-based). {'status': 'off' | 'unavailable' | 'view' | 'question' | 'none', ..., 'latency_s'}.
    Call only when plan_views found no plan view on the page."""
    if not _env_enabled():
        return {"status": "off"}
    import pdfdoc
    _, _, ok = settings()
    if not ok:
        try:
            w, h = pdfdoc.page_size(pdf_path, page_number + 1)
            local = _local_fallback_views(pdf_path, page_number, w, h)
            plans = [v for v in local if v.get("kind") == "plan"]
            if plans:
                best = plans[0]
                return {"status": "question" if shadow() else "view",
                        "why": "local vector/title heuristic (AI vision signed out)",
                        "view": {"kind": "plan", "bbox_norm": best["bbox_norm"], "bbox_pt": best["bbox_pt"],
                                 "title": best["label"], "confidence": best["confidence"], "source": "local_heuristic"},
                        "views": local}
        except Exception:  # noqa: BLE001
            pass
        return {"status": "off"}

    t0 = time.time()
    try:
        w, h = pdfdoc.page_size(pdf_path, page_number + 1)
        png = pdfdoc.render_png(pdf_path, page_number + 1, scale=LONG_SIDE / max(w, h, 1.0))
        ans = _post(png, w, h)
    except Exception as e:  # noqa: BLE001 - a fallback: never fails the read
        log.warning("views_vlm unavailable for %s p%s: %s", pdf_path, page_number, e)
        return {"status": "unavailable", "latency_s": round(time.time() - t0, 3)}
    out = judge(ans, page_w=w, page_h=h)
    if shadow() and out["status"] == "view":
        out = {**out, "status": "question", "shadow": True,
               "why": "vision fallback in shadow mode: the model's plan view is offered for review, not set"}
    out["latency_s"] = round(time.time() - t0, 3)
    out["model_secs"] = ans.get("secs")
    if ans.get("views"):
        out["views"] = ans["views"]
    log.info("views_vlm %s p%s -> %s%s (p_true %s) in %.2f s", pdf_path, page_number, out["status"],
             " [shadow]" if out.get("shadow") else "", ans.get("p_true"), out["latency_s"])
    return out
