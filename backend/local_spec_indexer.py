"""Local on-device CSI specification book indexer.

Builds validated `specifications.contracts.Generation` evidence trees directly
from local PDF text layers (with optional on-device ONNX OCR fallback when the
pinned PP-OCRv5 models already exist on disk) and structures CSI sections,
parts, articles, clauses, cross-section references, and standard citations via
`specifications.structure.build`. No network calls are ever made.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import logging
import math
from pathlib import Path
import re
from typing import Literal

import pdfdoc
from specifications import structure
from specifications.contracts import Block, Box, Citation, Generation, Page, digest

log = logging.getLogger("spline.local_spec_indexer")

RESULT_SCHEMA = "opentakeoff.indexer.result.v1"
PARSER_MANIFEST = {"engine": "local_spec_indexer", "version": "1.0"}

_PAGE_NUM_RE = re.compile(
    r"^\s*(?:PAGE\s+\d+(?:\s+OF\s+\d+)?|-\s*\d{1,4}\s*-|\d{1,4}|"
    r"(?:SECTION\s+)?(?:\d{2}[ -]?\d{2}[ -]?\d{2}(?:\.\d{2})?|\d{5})\s*[-–—]\s*(?:PAGE\s+)?\d{1,4})\s*$",
    re.I,
)
_PRINTED_LABEL_RE = re.compile(r"\bPage\s+(\d{1,4})\b|[-–—]\s*(\d{1,4})\s*$", re.I)


def local_ocr_models() -> dict | None:
    """Return {det, rec, dict} paths if local ONNX OCR models are already on disk.

    Never downloads models from the network.
    """
    try:
        import os_ocr
        import platform_compat
        if not platform_compat.node_bin() or not os_ocr.CLI.is_file():
            return None
        if not os_ocr.DICT.is_file() or os_ocr._sha256(os_ocr.DICT) != os_ocr.DICT_SHA256:
            return None
        det = os_ocr._have("det")
        rec = os_ocr._have("rec")
        if det is None or rec is None:
            return None
        return {"det": str(det), "rec": str(rec), "dict": str(os_ocr.DICT)}
    except Exception:  # noqa: BLE001
        return None


def _snap_rotation(raw_rot: int) -> Literal[0, 90, 180, 270]:
    rot = int(raw_rot or 0) % 360
    if rot in (0, 90, 180, 270):
        return rot  # type: ignore[return-value]
    snapped = min((0, 90, 180, 270), key=lambda r: min((rot - r) % 360, (r - rot) % 360))
    return snapped  # type: ignore[return-value]


def _clamp_unit(val: float) -> float:
    if not math.isfinite(val):
        return 0.0
    if val <= 0.0:
        return 0.0
    if val >= 1.0:
        return 1.0
    return val


def clamp_box_coords(
    x0: float, y0: float, x1: float, y1: float, width: float, height: float
) -> tuple[float, float, float, float]:
    """Normalize point coordinates to page fractions strictly satisfying 0 <= a <= c <= 1 and 0 <= b <= d <= 1."""
    w = width if (math.isfinite(width) and width > 0.0) else 1.0
    h = height if (math.isfinite(height) and height > 0.0) else 1.0
    a = _clamp_unit(float(x0) / w)
    b = _clamp_unit(float(y0) / h)
    c = _clamp_unit(float(x1) / w)
    d = _clamp_unit(float(y1) / h)
    if a > c:
        a, c = c, a
    if b > d:
        b, d = d, b
    ra, rb, rc, rd = round(a, 6), round(b, 6), round(c, 6), round(d, 6)
    ra, rc = max(0.0, min(ra, rc)), min(1.0, max(ra, rc))
    rb, rd = max(0.0, min(rb, rd)), min(1.0, max(rb, rd))
    return (ra, rb, rc, rd)


def _resolve_source_pdf(project_dir: Path, file_row: dict) -> tuple[Path, str, int]:
    name = Path(str(file_row["name"])).name
    pdf_path = Path(project_dir) / "source" / name
    try:
        from collab import workspace
        pdf_path = workspace.materialize(pdf_path)
    except Exception:  # noqa: BLE001
        pass
    h = hashlib.sha256()
    size = 0
    with open(pdf_path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    actual_sha = h.hexdigest()
    expected = str(file_row.get("sha256") or "").strip().lower()
    if expected and not actual_sha.startswith(expected):
        raise ValueError(f"{name} sha256 mismatch on disk (expected {expected}, got {actual_sha})")
    if size <= 0:
        raise ValueError(f"{name} is empty")
    return pdf_path, actual_sha, size


def _is_structural_heading(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    return bool(
        structure.SECTION.match(s)
        or structure.BARE_SECTION.match(s)
        or structure.PART.match(s)
        or structure.END_MARK.match(s)
    )


def _starts_new_spec_block(line: str, prev_lines: list[str]) -> bool:
    """True when `line` inside a multi-line raw PDF block begins a distinct structural clause or heading."""
    s = line.strip()
    if not s:
        return False
    if structure.FOOTER.search(s) or structure.END_MARK.match(s) or structure.PART.match(s):
        return True
    if structure.SECTION.match(s) or structure.BARE_SECTION.match(s):
        return True
    if structure.ARTICLE.match(s) or structure.LIST.match(s):
        return True
    if prev_lines:
        first_prev = prev_lines[0].strip()
        if len(prev_lines) == 1 and (
            structure.PART.match(first_prev)
            or structure.END_MARK.match(first_prev)
            or structure.FOOTER.search(first_prev)
        ):
            return True
        if (structure.SECTION.match(first_prev) or structure.BARE_SECTION.match(first_prev)) and not s.isupper():
            return True
    return False


def _split_raw_block(
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
    raw_text: str,
    page_lines: list[tuple[tuple[float, float, float, float], str]],
) -> list[tuple[float, float, float, float, str]]:
    """Keep wrapped prose paragraphs intact, while splitting multi-line blocks that merge distinct CSI clauses."""
    lines = [ln.rstrip() for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return []
    if len(lines) == 1:
        return [(bx0, by0, bx1, by1, lines[0])]

    groups: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        if cur and _starts_new_spec_block(ln, cur):
            groups.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        groups.append(cur)

    if len(groups) == 1:
        return [(bx0, by0, bx1, by1, "\n".join(groups[0]))]

    # Match line bounding boxes inside this block when available; fall back to vertical slicing.
    candidates = [
        (lbox, ltxt.strip())
        for lbox, ltxt in page_lines
        if ltxt.strip()
        and lbox[2] >= bx0 - 2.0
        and lbox[0] <= bx1 + 2.0
        and lbox[3] >= by0 - 2.0
        and lbox[1] <= by1 + 2.0
    ]
    used_idx = 0
    total_lines = max(1, sum(len(g) for g in groups))
    line_cursor = 0
    span_h = max(0.0, by1 - by0)
    out: list[tuple[float, float, float, float, str]] = []
    for g in groups:
        matched_boxes: list[tuple[float, float, float, float]] = []
        scan = used_idx
        for gl in g:
            found = None
            for k in range(scan, len(candidates)):
                if candidates[k][1] == gl.strip():
                    found = (k, candidates[k][0])
                    break
            if found is not None:
                matched_boxes.append(found[1])
                scan = found[0] + 1
        if len(matched_boxes) == len(g):
            used_idx = scan
            gx0 = min(b[0] for b in matched_boxes)
            gy0 = min(b[1] for b in matched_boxes)
            gx1 = max(b[2] for b in matched_boxes)
            gy1 = max(b[3] for b in matched_boxes)
        else:
            gy0 = by0 + span_h * (line_cursor / total_lines)
            gy1 = by0 + span_h * ((line_cursor + len(g)) / total_lines)
            gx0, gx1 = bx0, bx1
        line_cursor += len(g)
        out.append((gx0, gy0, gx1, gy1, "\n".join(g)))
    return out


def _visual_rect(rect_like, rot_matrix) -> tuple[float, float, float, float]:
    r = pdfdoc.Rect(float(rect_like[0]), float(rect_like[1]), float(rect_like[2]), float(rect_like[3]))
    if rot_matrix is not None:
        r = (r * rot_matrix).normalize()
    else:
        r = r.normalize()
    return (float(r.x0), float(r.y0), float(r.x1), float(r.y1))


def _ocr_words_to_blocks(words: list[dict]) -> list[tuple[float, float, float, float, str]]:
    """Group OCR words [{text, bbox:[x0,y0,x1,y1]}] in points into visual lines."""
    cleaned = []
    for w in words or []:
        txt = str(w.get("text") or "").strip()
        bb = w.get("bbox")
        if not txt or not isinstance(bb, (list, tuple)) or len(bb) != 4:
            continue
        try:
            x0, y0, x1, y1 = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
        except (TypeError, ValueError):
            continue
        cleaned.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), txt))
    if not cleaned:
        return []
    cleaned.sort(key=lambda item: ((item[1] + item[3]) / 2.0, item[0]))
    lines: list[list[tuple[float, float, float, float, str]]] = []
    for item in cleaned:
        h = max(1.0, item[3] - item[1])
        cy = (item[1] + item[3]) / 2.0
        for line in reversed(lines[-8:]):
            last = line[-1]
            lh = max(1.0, last[3] - last[1])
            if abs(((last[1] + last[3]) / 2.0) - cy) <= 0.55 * max(h, lh):
                line.append(item)
                break
        else:
            lines.append([item])
    out: list[tuple[float, float, float, float, str]] = []
    for line in lines:
        line.sort(key=lambda w: w[0])
        text = " ".join(w[4] for w in line).strip()
        if not text:
            continue
        out.append((
            min(w[0] for w in line),
            min(w[1] for w in line),
            max(w[2] for w in line),
            max(w[3] for w in line),
            text,
        ))
    out.sort(key=lambda b: (b[1], b[0]))
    return out


def _margin_signature(text: str) -> str:
    folded = re.sub(r"\s+", " ", text.strip()).upper()
    folded = re.sub(r"\b\d{1,4}\b", "#", folded)
    return folded


def _classify_layer(
    text: str,
    norm_box: tuple[float, float, float, float],
    repeated_margins: set[str],
) -> Literal["body", "furniture"]:
    stripped = text.strip()
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    _, y0, _, y1 = norm_box
    in_tight_margin = y1 < 0.055 or y0 > 0.935
    in_outer_margin = y1 < 0.085 or y0 > 0.91

    if len(lines) == 1 and structure.FOOTER.search(first):
        if in_outer_margin or y0 > 0.85 or y1 < 0.12:
            return "furniture"

    # Never classify a primary CSI section/part/end heading as furniture.
    if _is_structural_heading(first) and not structure.FOOTER.search(first):
        return "body"

    if in_tight_margin:
        return "furniture"

    if in_outer_margin and len(lines) <= 2:
        if _PAGE_NUM_RE.match(stripped) or structure.FOOTER.search(stripped):
            return "furniture"
        if _margin_signature(stripped) in repeated_margins:
            return "furniture"

    return "body"


def _extract_printed_label(raw_blocks: list[tuple[tuple[float, float, float, float], str]]) -> str | None:
    for nbox, text in reversed(raw_blocks):
        _, y0, _, y1 = nbox
        if not (y1 < 0.09 or y0 > 0.90):
            continue
        s = text.strip()
        m = structure.FOOTER.search(s)
        if m:
            pm = re.search(r"Page\s+(\d{1,4})", s, re.I)
            if pm:
                return f"{structure.section_number(m.group(1))} - {pm.group(1)}"
        pm2 = _PRINTED_LABEL_RE.search(s)
        if pm2:
            return pm2.group(1) or pm2.group(2)
        if re.fullmatch(r"\d{1,4}", s):
            return s
    return None


def build_spec_generation(project_id: str, project_dir: Path, file_row: dict) -> Generation:
    """Parse a local specification PDF into a validated `specifications.contracts.Generation`."""
    _ = project_id
    pdf_path, sha, source_bytes = _resolve_source_pdf(Path(project_dir), file_row)

    page_meta: list[dict] = []
    ocr_candidates: list[int] = []

    with pdfdoc.open_pdf(pdf_path) as doc:
        page_count = int(doc.page_count)
        if page_count < 1:
            raise ValueError(f"{pdf_path.name} has no pages")
        for ordinal in range(1, page_count + 1):
            page = doc[ordinal - 1]
            rect = pdfdoc.page_rect(page)
            w = max(1.0, float(rect.width))
            h = max(1.0, float(rect.height))
            raw_rot = int(getattr(page, "rotation", 0) or 0)
            rot = _snap_rotation(raw_rot)
            rot_m = page.rotation_matrix if raw_rot % 360 else None

            try:
                p_lines = [(_visual_rect(ln["bbox"], rot_m), str(txt or "")) for ln, txt in pdfdoc.line_texts(page)]
            except Exception:  # noqa: BLE001
                p_lines = []

            extracted: list[tuple[float, float, float, float, str]] = []
            for blk in pdfdoc.blocks(page):
                if len(blk) >= 7 and int(blk[6] or 0) != 0:
                    continue
                txt = str(blk[4] or "").strip("\r\n")
                if not txt.strip():
                    continue
                vx0, vy0, vx1, vy1 = _visual_rect(blk[:4], rot_m)
                extracted.extend(_split_raw_block(vx0, vy0, vx1, vy1, txt, p_lines))

            if not extracted:
                # Fallback to word-level reading (including any SHX/stroke comments pdfdoc exposes via words).
                import free_reading
                words, vw, vh = free_reading._visual_words(page)
                if words:
                    w, h = max(1.0, float(vw)), max(1.0, float(vh))
                    for line in free_reading._lines(words):
                        ltxt = str(line.get("text") or "").strip()
                        if ltxt:
                            bb = line["bbox"]
                            extracted.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]), ltxt))

            if not extracted:
                ocr_candidates.append(ordinal)

            page_meta.append({
                "ordinal": ordinal,
                "w": w,
                "h": h,
                "rotation": rot,
                "raw_blocks": extracted,
                "origin": "native",
            })

    if ocr_candidates:
        ocr_models = local_ocr_models()
        if ocr_models is not None:
            try:
                import os_ocr
                ocr_by_page = os_ocr.read_pages(str(pdf_path), ocr_candidates, model_paths=ocr_models)
            except Exception:  # noqa: BLE001
                log.debug("local spec OCR fallback unavailable for %s", pdf_path.name, exc_info=True)
                ocr_by_page = {}
            for entry in page_meta:
                if not entry["raw_blocks"] and entry["ordinal"] in ocr_by_page:
                    ocr_blocks = _ocr_words_to_blocks(ocr_by_page.get(entry["ordinal"]) or [])
                    if ocr_blocks:
                        entry["raw_blocks"] = ocr_blocks
                        entry["origin"] = "ocr"

    # Count repeating top/bottom margin lines across >= 3 pages to flag running headers/footers as furniture.
    margin_counts: Counter[str] = Counter()
    for entry in page_meta:
        w, h = entry["w"], entry["h"]
        seen_on_page: set[str] = set()
        for bx0, by0, bx1, by1, txt in entry["raw_blocks"]:
            nbox = clamp_box_coords(bx0, by0, bx1, by1, w, h)
            if (nbox[3] < 0.085 or nbox[1] > 0.91) and len(txt.splitlines()) <= 2:
                sig = _margin_signature(txt)
                if sig:
                    seen_on_page.add(sig)
        for sig in seen_on_page:
            margin_counts[sig] += 1
    repeated_margins = {sig for sig, cnt in margin_counts.items() if cnt >= 3 and len(page_meta) >= 3}

    all_pages: list[Page] = []
    all_blocks: list[Block] = []

    for entry in page_meta:
        ordinal = entry["ordinal"]
        w, h = entry["w"], entry["h"]
        rot = entry["rotation"]
        origin: Literal["native", "ocr"] = "ocr" if entry["origin"] == "ocr" else "native"

        normalized_rows: list[tuple[tuple[float, float, float, float], tuple[float, float, float, float], str]] = []
        for bx0, by0, bx1, by1, txt in entry["raw_blocks"]:
            cleaned = txt.strip("\r\n")
            if not cleaned.strip():
                continue
            nbox = clamp_box_coords(bx0, by0, bx1, by1, w, h)
            rbox = (
                round(float(min(bx0, bx1)), 4),
                round(float(min(by0, by1)), 4),
                round(float(max(bx0, bx1)), 4),
                round(float(max(by0, by1)), 4),
            )
            normalized_rows.append((nbox, rbox, cleaned))

        if not normalized_rows:
            all_pages.append(
                Page(
                    ordinal=ordinal,
                    width_points=w,
                    height_points=h,
                    rotation=rot,
                    printed_label=None,
                    route="blank",
                    route_reasons=("no_text_observed",),
                    status="verified_blank",
                    block_ids=(),
                )
            )
            continue

        page_block_ids: list[str] = []
        for order_idx, (nbox, rbox, text_raw) in enumerate(normalized_rows):
            obs_id = f"{ordinal}-{order_idx}"
            citation = Citation(
                source_sha256=sha,
                page_ordinal=ordinal,
                bbox=Box(coordinates=nbox),
                reader="opendataloader",
                reading_origin=origin,
                observation_id=obs_id,
                reader_box=rbox,
                reader_origin="top_left",
            )
            layer = _classify_layer(text_raw, nbox, repeated_margins)
            first_line = text_raw.splitlines()[0].strip() if text_raw else ""
            lm = structure.LIST.match(first_line) if layer == "body" else None
            block_id = "block-" + digest({
                "source_sha256": sha,
                "page_ordinal": ordinal,
                "order": order_idx,
                "bbox": nbox,
                "text_raw": text_raw,
            })
            blk = Block(
                id=block_id,
                kind="paragraph",
                text_raw=text_raw,
                order=order_idx,
                citations=(citation,),
                content_layer=layer,
                list_marker=lm.group(1) if lm else None,
            )
            all_blocks.append(blk)
            page_block_ids.append(block_id)

        printed_label = _extract_printed_label([(nb, tx) for nb, _, tx in normalized_rows])
        all_pages.append(
            Page(
                ordinal=ordinal,
                width_points=w,
                height_points=h,
                rotation=rot,
                printed_label=printed_label,
                route="ocr" if origin == "ocr" else "native",
                route_reasons=("local_onnx_ocr",) if origin == "ocr" else ("native_text",),
                status="read",
                block_ids=tuple(page_block_ids),
            )
        )

    gen_id = "generation-" + digest({
        "source_sha256": sha,
        "source_bytes": source_bytes,
        "parser_manifest": PARSER_MANIFEST,
        "blocks": [b.id for b in all_blocks],
    })
    initial = Generation(
        id=gen_id,
        source_sha256=sha,
        source_bytes=source_bytes,
        page_count=len(all_pages),
        parser_manifest=dict(PARSER_MANIFEST),
        pages=tuple(all_pages),
        blocks=tuple(all_blocks),
    )
    return structure.build(initial)


def index_spec_file_locally(project_id: str, project_dir: Path, file_row: dict) -> dict:
    """Index a specification book locally and return an ``opentakeoff.indexer.result.v1`` payload."""
    gen = build_spec_generation(project_id, Path(project_dir), file_row)
    sha = gen.source_sha256
    dumped = gen.model_dump(mode="json")
    return {
        "schema": RESULT_SCHEMA,
        "specifications": {
            "active": {sha: {"generation_id": gen.id}},
            "generations": {sha: {gen.id: {"sha256": sha, "generation": dumped}}},
        },
    }
