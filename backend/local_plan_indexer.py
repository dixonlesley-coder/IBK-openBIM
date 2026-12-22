"""Local on-device Plan & Project Record Indexer.

Indexes drawing sets, schedules, rooms, scales, title blocks, legends, doors,
search units, project records, and CSI specification books 100% locally on the
user's computer without any external indexing service.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import shutil
import threading
import time
from typing import Any

import durable
import local_spec_indexer
import pdfdoc

log = logging.getLogger("spline.local_plan_indexer")

LOCAL_UID = "local-on-device"
ENV_VAR = "OTP_LOCAL_PLAN_INDEXER"
VISION_INDEX_ENV = "OTP_VISION_INDEX"
VISION_MAX_PAGES_ENV = "OTP_VISION_INDEX_MAX_PAGES"
VISION_CACHE_DIRNAME = "plan_index_vision_cache"
VISION_SCALE_CACHE_DIRNAME = "vision_scale_cache"
VISION_CACHE_VERSION = 3
VISION_CACHE_COMPAT_VERSIONS = (VISION_CACHE_VERSION, 2)
RESULT_SCHEMA = "opentakeoff.indexer.result.v1"

_DISABLED_VALUES = ("0", "false", "no", "off")
_PAGE_PLACEHOLDER_RE = re.compile(r"^(?:(?i:p\.|pg\.?|page)\s*\d+|p\d+)$")
_SHEET_NO_RE = re.compile(
    r"^(?:\d{1,4}[-. ])?[A-Z]{1,4}(?:[-. ][A-Z]{1,3})?[-. ]?\d{1,4}(?:\.\d{1,2}|-\d{1,3}){0,2}(?:[A-Z]{1,2}|[a-z])?$"
)
_LABELED_SHEET_NO_RE = re.compile(
    r"^(?:SHEET(?:\s+NO\.?|\s+NUMBER|\s*#)?|DWG\.?(?:\s+CODE|\s+NO\.?|\s*#)?|"
    r"DRAWING(?:\s+CODE|\s+NO\.?|\s*#|\s+NUMBER)?|"
    r"NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR)"
    r"(?:\s*[|/\\]\s*(?:SHEET(?:\s+NO\.?|\s+NUMBER|\s*#)?|DWG\.?(?:\s+CODE|\s+NO\.?|\s*#)?|"
    r"DRAWING(?:\s+CODE|\s+NO\.?|\s*#|\s+NUMBER)?|NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR))?\s*[:.]?\s*"
    r"((?:\d{1,4}[-. ])?[A-Z]{1,4}(?:[-. ][A-Z]{1,3})?[-. ]?\d{1,4}(?:\.\d{1,2}|-\d{1,3}){0,2}(?:[A-Z]{1,2}|[a-z])?)\s*$",
    re.I,
)
_SHEET_NO_LABEL_ONLY_RE = re.compile(
    r"^(?:SHEET(?:\s+NO\.?|\s+NUMBER|\s*#)|DWG\.?(?:\s+CODE|\s+NO\.?|\s*#)|"
    r"DRAWING(?:\s+CODE|\s+NO\.?|\s*#|\s+NUMBER)|NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR)"
    r"(?:\s*[|/\\]\s*(?:SHEET(?:\s+NO\.?|\s+NUMBER|\s*#)?|DWG\.?(?:\s+CODE|\s+NO\.?|\s*#)?|"
    r"DRAWING(?:\s+CODE|\s+NO\.?|\s*#|\s+NUMBER)?|NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR))?\s*[:.]?\s*$",
    re.I,
)
_SHEET_NO_HEADER_RE = re.compile(
    r"\b(?:NO\.?\s*GAMBAR|NOMOR\s+GAMBAR|KODE\s+GAMBAR|"
    r"DRAWING\s+(?:CODE|NO\.?|NUMBER)|DWG\.?\s*(?:CODE|NO\.?|NUMBER|#)|"
    r"SHEET\s+(?:NO\.?|NUMBER|#))",
    re.I,
)
_INDEX_TRAILING_SCALE_RE = re.compile(
    r"\s+(?:N\.?\s*T\.?\s*S\.?|TANPA\s+SKALA|AS\s+SHOWN|VARIES|"
    r"(?:SKALA\s*:?\s*)?1\s*:\s*\d+(?:\s*[,/&]\s*1\s*:\s*\d+)*|"
    r"\d+(?:\s*-\s*\d+/\d+|/\d+)?\s*\"\s*=\s*1'\s*-?\s*0?\"?)\s*$",
    re.I,
)


_ELEV_CALLOUT_RE = re.compile(
    r"^(?:ELV|EL|ELEV|FFL|SFL|SSL|TOC|TOS|PEIL)(?:[-+±]\d+\.\d{2,3}|[-+±]0\.\d+|[+±]\d+(?:\.\d+)?)$",
    re.I,
)


def _is_valid_sheet_no_token(tok: str) -> bool:
    from project_record import sheets as sheetmeta

    s = str(tok or "").strip(" :;-–—")
    if (
        not s
        or _PAGE_PLACEHOLDER_RE.match(s)
        or _ELEV_CALLOUT_RE.match(s)
        or not _SHEET_NO_RE.match(s)
        or not any(c.isdigit() for c in s)
        or not any(c.isalpha() for c in s)
        or re.fullmatch(r"[A-Z]{1,2}\d+[msx]", s)
    ):
        return False
    m_lead = re.match(r"^(?:\d{1,4}[-. ])?([A-Z]+)", s.upper())
    if m_lead and len(m_lead.group(1)) == 4 and m_lead.group(1) not in sheetmeta.FOUR_LETTER:
        return False
    return bool(sheetmeta.parse_number(s))


def _in_title_block_box(bbox: list[float] | tuple[float, ...] | None) -> bool:
    if not bbox or len(bbox) < 4:
        return False
    x0, y0 = float(bbox[0]), float(bbox[1])
    return (x0 >= 0.65 and y0 >= 0.50) or (x0 >= 0.78 and y0 >= 0.35) or (y0 >= 0.84 and x0 >= 0.50)


_TB_TITLE_LABEL_CORE = (
    r"(?:SHEET\s+TITLE|DRAWING\s+TITLE|SHEET\s+NAME|DRAWING\s+NAME|"
    r"JUDUL\s+GAMBAR|NAMA\s+GAMBAR|JUDUL|TITLE)"
)
_TB_TITLE_LABEL_RE = re.compile(
    rf"^{_TB_TITLE_LABEL_CORE}"
    rf"(?:\s*[:/|\\.\-–—]\s*{_TB_TITLE_LABEL_CORE}\b)?"
    rf"\s*[:/|\\.\-–—]?\s*(.*)$",
    re.I,
)
_TB_TITLE_ONLY_RE = re.compile(
    rf"^{_TB_TITLE_LABEL_CORE}(?:\s*[:/|\\.\-–—]\s*{_TB_TITLE_LABEL_CORE})?\s*[:/|\\.\-–—]*$",
    re.I,
)
_TB_SKIP_RE = re.compile(
    r"^(?:SCALE\b|SKALA\b|DATE\b|TANGGAL\b|TGL\b|DRAWN\b|CHECKED\b|APPROVED\b|APPROVAL\s+BY\b|"
    r"DIGAMBAR\b|DIPERIKSA\b|DISETUJUI\b|MENYETUJUI\b|"
    r"PROJECT\s*(?:NO|NUMBER|#)\b|PROJECT(?:\s*[:/|]|$)|PROYEK(?:\s*[:/|]|$)|JOB\s*(?:NO|#)\b|"
    r"ISSUE[D]?\b|REV(?:ISION|ISI)?S?\b|ARCHITECT\b|ARSITEK\b|OWNER\b|PEMILIK\b|CLIENT\b|"
    r"ENGINEER\b|CONSULTANT\b|KONSULTAN\b|PERENCANA\b|KONTRAKTOR\b|"
    r"SHEET\s+(?:TITLE|NAME|NO\.?|NUMBER)\b|DRAWING\s+(?:STATUS|BY|CHECK|CODE|NO\.?|NUMBER|TITLE|NAME)\b|"
    r"JUDUL\s+GAMBAR\b|NAMA\s+GAMBAR\b|STATUS\s+GAMBAR\b|"
    r"NO\.?\s*(?:GAMBAR|PROYEK|HAL|LEMBAR)\b|NOMOR\s+GAMBAR\b|KODE\s+GAMBAR\b|"
    r"TANPA\s+SKALA\b|N\.?T\.?S\.?\b|LIST\s+OF\s+PROPERTIES\b|"
    r"SHEET\b|DWG\b|OF\s+\d+\b|NORTH\b|KEY\s*PLAN\b|SEAL\b|COPYRIGHT\b)",
    re.I,
)
_DRAWING_TITLE_HINT_RE = re.compile(
    r"\b(?:PLAN|PLANS|RCP|SCHEDULE|SCHEDULES|ELEVATION|ELEVATIONS|SECTION|SECTIONS|"
    r"DETAIL|DETAILS|NOTES|COVER\s+SHEET|TITLE\s*SHEET|LEGEND|DIAGRAM|INDEX|RISER|"
    r"DENAH|POTONGAN|TAMPAK|RENCANA|LAYOUT|KOLOM|BALOK|PONDASI|PELAT|PLAT|TANGGA|ATAP|STRUKTUR|ARSITEKTUR|"
    r"DAFTAR\s+(?:ISI\s+)?GAMBAR|DAFTAR\s+(?:KOLOM|BALOK|PONDASI|PINTU|JENDELA|MATERIAL|TULANGAN|PLAT|PELAT)|"
    r"STANDAR[DT]?\s+DETAIL|PILE\s+CAP|TIE\s+BEAM|SLOOF|JADWAL|LEGENDA|SKEMA|PENULANGAN|CATATAN\s+UMUM|"
    r"ISOMETRI(?:K)?|PERSPEKTIF)\b",
    re.I,
)
_VISION_SHEET_NO_PLACEHOLDERS = frozenset({
    "NONE", "NULL", "N/A", "NA", "NTS", "N.T.S.", "UNKNOWN", "SHEET", "DRAWING", "TITLE", "COVER",
})
_SCOPE_KEY_RE = re.compile(
    r"\b(?:HATCH(?:ED|ING)?|SHAD(?:ED|ING)|GRAY|GREY|DASHED)\b.*\b(?:NOT\s+IN\s+(?:CONTRACT|SCOPE)|"
    r"N\.?I\.?C\.?|NOT\s+PART\s+OF\s+SCOPE|BY\s+OTHERS|EXISTING\s+TO\s+REMAIN)\b",
    re.I,
)
_NOTE_HEADING_RE = re.compile(
    r"^(?:[A-Z]+\s+){0,3}(?:GENERAL\s+NOTES?|KEY(?:ED)?\s*NOTES?|PLAN\s+NOTES?|SHEET\s+NOTES?|"
    r"CONSTRUCTION\s+NOTES?|DEMOLITION\s+NOTES?|FINISH\s+NOTES?)\s*:?\s*$",
    re.I,
)
_NUMBERED_NOTE_RE = re.compile(r"^\s*\(?(\d{1,3}|[A-Z])[.)]\s+(\S.+)$")
_ROOM_NUM_RE = re.compile(r"^[A-Z]{0,2}-?\d{2,4}[A-Z]?$")
_ROOM_WORD_RE = re.compile(
    r"\b(?:OFFICE|LOBBY|CORRIDOR|HALL|RESTROOM|TOILET|BATH|BATHROOM|BEDROOM|KITCHEN|BREAK|"
    r"CONFERENCE|STORAGE|CLOSET|W\.?I\.?C\.?|MECH(?:ANICAL)?|ELEC(?:TRICAL)?|JANITOR|"
    r"CLASSROOM|LAB(?:ORATORY)?|VESTIBULE|RECEPTION|STAIR|ELEVATOR|LAUNDRY|UTILITY|LIVING|DINING)\b",
    re.I,
)
_FLOOR_CODE_RE = re.compile(r"^[A-Z]{1,5}-?\d{1,3}[A-Z]?$")


def enabled() -> bool:
    """True unless OTP_LOCAL_PLAN_INDEXER is explicitly set to 0/false/no/off."""
    return os.environ.get(ENV_VAR, "1").strip().lower() not in _DISABLED_VALUES


def use_local_indexer() -> bool:
    """Plan & spec indexing always runs locally on-device when enabled."""
    return enabled()


def _sheet_key(name: str, page_1based: int) -> str:
    return name if page_1based <= 1 else f"{name}#{page_1based}"


def _norm_key(sheet: str) -> str:
    return str(sheet or "").strip().removesuffix("#1")


def _norm_sheet_no(val: str | None) -> str:
    return re.sub(r"[\s\-_]", "", str(val or "").upper())


def _canonical(val: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(val or "").upper())


def _clamp01(v: float) -> float:
    if not math.isfinite(v):
        return 0.0
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _norm_box(x0: float, y0: float, x1: float, y1: float, w: float, h: float) -> list[float]:
    w = w if w > 0 else 1.0
    h = h if h > 0 else 1.0
    a, c = sorted((_clamp01(x0 / w), _clamp01(x1 / w)))
    b, d = sorted((_clamp01(y0 / h), _clamp01(y1 / h)))
    return [round(a, 6), round(b, 6), round(c, 6), round(d, 6)]


def _resolve_pdf_path(project_dir: Path, name: str) -> Path:
    pdf_path = Path(project_dir) / "source" / Path(str(name)).name
    try:
        from collab import workspace
        pdf_path = workspace.materialize(pdf_path)
    except Exception:  # noqa: BLE001
        pass
    return pdf_path


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _report_progress(on_progress, done: int, total: int, step: str, **extra: Any) -> None:
    if on_progress is None:
        return
    try:
        payload = {
            "done": max(0, min(done, max(1, total))),
            "total": max(1, total),
            "step": step,
            **{k: v for k, v in extra.items() if v is not None},
        }
        on_progress(payload)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "JobStopped":
            raise


def _build_items_and_lines(
    visual_words: list[tuple],
    w: float,
    h: float,
    source_kind: str = "text",
    confidences: list[float] | None = None,
) -> tuple[list[list], list[str], list[float], list[list], list[dict]]:
    """Build `items`, `item_sources`, `item_confidences`, indexed `lines`, and dict `line_dicts`."""
    items: list[list] = []
    item_sources: list[str] = []
    item_confs: list[float] = []
    indexed_words: list[tuple[int, float, float, float, float, str]] = []

    for raw_idx, wd in enumerate(visual_words):
        txt = str(wd[4] or "").strip()
        if not txt:
            continue
        x0, y0, x1, y1 = float(wd[0]), float(wd[1]), float(wd[2]), float(wd[3])
        nb = _norm_box(x0, y0, x1, y1, w, h)
        idx = len(items)
        items.append([txt, nb[0], nb[1], nb[2], nb[3]])
        item_sources.append(source_kind)
        conf = confidences[raw_idx] if (confidences and raw_idx < len(confidences)) else 1.0
        item_confs.append(round(float(conf), 4))
        indexed_words.append((idx, min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), txt))

    # Group words into visual horizontal lines.
    indexed_words.sort(key=lambda t: ((t[2] + t[4]) / 2.0, t[1]))
    grouped: list[list[tuple[int, float, float, float, float, str]]] = []
    for iw in indexed_words:
        wh = max(1.0, iw[4] - iw[2])
        cy = (iw[2] + iw[4]) / 2.0
        for grp in reversed(grouped[-14:]):
            last = grp[-1]
            lh = max(1.0, last[4] - last[2])
            if (
                abs(((last[2] + last[4]) / 2.0) - cy) <= 0.5 * min(wh, lh)
                and -0.5 * wh <= iw[1] - last[3] <= 3.0 * max(wh, lh)
            ):
                grp.append(iw)
                break
        else:
            grouped.append([iw])

    for grp in grouped:
        grp.sort(key=lambda t: t[1])
    grouped.sort(key=lambda grp: (min(t[2] for t in grp), grp[0][1]))

    lines: list[list] = []
    line_dicts: list[dict] = []
    for line_idx, grp in enumerate(grouped):
        pos = 0
        parts: list[list[int]] = []
        toks: list[str] = []
        for item_idx, _x0, _y0, _x1, _y1, tok in grp:
            if toks:
                pos += 1
            start = pos
            end = pos + len(tok)
            parts.append([item_idx, start, end])
            toks.append(tok)
            pos = end
        line_text = " ".join(toks)
        lines.append([line_text, parts, line_idx])
        lb = _norm_box(
            min(t[1] for t in grp),
            min(t[2] for t in grp),
            max(t[3] for t in grp),
            max(t[4] for t in grp),
            w,
            h,
        )
        line_dicts.append({"text": line_text, "bbox": lb, "source": source_kind})

    return items, item_sources, item_confs, lines, line_dicts


def _find_sheet_no_bbox(
    sheet_no: str,
    items: list[list],
    line_dicts: list[dict],
) -> list[float] | None:
    """Locate the normalized bounding box for ``sheet_no`` in ``items`` or ``line_dicts``."""
    want = _norm_sheet_no(sheet_no)
    if not want:
        return None
    best_box = None
    best_score = -1.0
    for txt, x0, y0, x1, y1 in items:
        if _norm_sheet_no(txt) == want:
            score = (2.0 if (x0 >= 0.60 or y0 >= 0.70) else 0.0) + x0 + y0
            if score > best_score:
                best_score = score
                best_box = [x0, y0, x1, y1]
    if best_box is None:
        for ld in line_dicts:
            collapsed = re.sub(r"\s*([.\-])\s*", r"\1", str(ld.get("text") or ""))
            if _norm_sheet_no(collapsed) == want or any(_norm_sheet_no(tok) == want for tok in collapsed.split()):
                best_box = list(ld["bbox"])
                break
    return best_box


def _valid_vision_sheet_no(raw: Any) -> str | None:
    """Validate a sheet number returned by AI Vision."""
    from project_record import sheets as sheetmeta

    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s or len(s) > 24:
        return None
    if s.upper() in _VISION_SHEET_NO_PLACEHOLDERS or _PAGE_PLACEHOLDER_RE.match(s) or re.fullmatch(r"[A-Z]{1,2}\d+[msx]", s):
        return None
    if sheetmeta._MONTH_YEAR_RE.match(s) or re.search(r"\d\.\d{3,}", s):
        return None
    # Reject elevation callouts (e.g. ELV-0.41, ELV-2.740, ELV-4.400, EL+3.50, FFL+0.00)
    # without rejecting legitimate electrical sheet numbers like EL-101 or ELV-01.
    if re.fullmatch(r"(?:ELV|EL|ELEV|FFL|SFL|TOC|TOS)\.?\s*[-+±]?\s*\d+[.,]\d+", s, re.I):
        return None
    if re.match(r"^(?:FFL|SFL|TOC|TOS|ELEV)[-.\s+±]?\d", s, re.I):
        return None
    if _SHEET_NO_RE.match(s) and any(c.isdigit() for c in s) and any(c.isalpha() for c in s):
        return s
    if (
        len(s) <= 20
        and " " not in s
        and any(c.isdigit() for c in s)
        and any(c.isalpha() for c in s)
        and re.fullmatch(r"[A-Za-z0-9._\-/]+", s)
    ):
        return s
    return None


def _clean_sheet_title(cand: Any, sheet_no: str | None = None) -> str | None:
    """Sanitize and validate a candidate sheet title, rejecting title-block field headers."""
    from project_record import inventory

    t = re.sub(r"\s+", " ", str(cand or "")).strip(" :;-–—|/\\")
    if not t or len(t) < 3 or len(t) > 110:
        return None
    if t.lower() in ("null", "none", "n/a", "untitled") or _PAGE_PLACEHOLDER_RE.match(t):
        return None
    if sheet_no and _norm_sheet_no(t) == _norm_sheet_no(sheet_no):
        return None
    if (
        _SHEET_NO_RE.match(t)
        or _TB_TITLE_ONLY_RE.match(t)
        or _SHEET_NO_HEADER_RE.search(t)
        or inventory.is_stamp(t)
        or _TB_SKIP_RE.match(t)
    ):
        return None
    m_lbl = _TB_TITLE_LABEL_RE.match(t)
    if m_lbl and not str(m_lbl.group(1) or "").strip(" :;-–—|/\\"):
        return None
    if re.fullmatch(r"[\d\W]+", t):
        return None
    if len(re.findall(r"\b\d{2,4}\.\d{3}\b", t)) >= 2:
        return None
    return t


def _is_short_bare_sheet_no(val: str) -> bool:
    s = str(val or "").strip()
    return bool(s) and len(s) <= 3 and not any(ch in s for ch in ("-", ".", " "))


def _is_structured_sheet_no(val: str) -> bool:
    s = str(val or "").strip()
    return len(s) >= 5 and any(ch in s for ch in ("-", ".")) and any(c.isalpha() for c in s) and any(c.isdigit() for c in s)
def _detect_sheet_number(
    os_sheet_no: str | None,
    items: list[list],
    line_dicts: list[dict],
) -> tuple[str | None, list[float] | None]:
    """Resolve sheet number and its normalized title-block bounding box."""
    os_cand = str(os_sheet_no).strip() if os_sheet_no else None
    if os_cand and (_PAGE_PLACEHOLDER_RE.match(os_cand) or re.fullmatch(r"[A-Z]{1,2}\d+[msx]", os_cand)):
        os_cand = None

    # 1. Explicit labeled lines ("SHEET NO: A-101", "NO. GAMBAR | Drawing No.: STR-01-06", "NO. GAMBAR: SD-00-03b").
    for ld in sorted(line_dicts, key=lambda l: (-(l["bbox"][0] + l["bbox"][1]))):
        m = _LABELED_SHEET_NO_RE.match(ld["text"].strip())
        if m:
            raw_cand = m.group(1).strip()
            cand = raw_cand.upper()
            if (
                not _PAGE_PLACEHOLDER_RE.match(cand)
                and not re.fullmatch(r"[A-Z]{1,2}\d+[msx]", raw_cand)
            ):
                return cand, _find_sheet_no_bbox(cand, items, line_dicts) or list(ld["bbox"])

    # 2. Title-block header cells ("NO. GAMBAR", "Drawing Code", "NO. GAMBAR | Drawing No.", "KODE GAMBAR") with value below.
    tb_sorted = sorted(line_dicts, key=lambda l: (l["bbox"][1], l["bbox"][0]))
    below_cands: list[tuple[float, str, list[float]]] = []
    for idx, ld in enumerate(tb_sorted):
        bx = ld["bbox"]
        if bx[0] < 0.55 or bx[1] < 0.45:
            continue
        txt = ld["text"].strip()
        m_hdr = _SHEET_NO_HEADER_RE.search(txt) or _SHEET_NO_LABEL_ONLY_RE.match(txt)
        if not m_hdr:
            continue
        bw = max(1e-6, bx[2] - bx[0])
        tlen = max(1, len(txt))
        hcx = bx[0] + ((m_hdr.start() + m_hdr.end()) * 0.5 / tlen) * bw if m_hdr.end() > m_hdr.start() else (bx[0] + bx[2]) * 0.5
        for nxt in tb_sorted[idx + 1 :]:
            nbx = nxt["bbox"]
            dy = nbx[1] - bx[3]
            if dy > 0.085:
                break
            if dy < -0.002:
                continue
            if nbx[2] < bx[0] - 0.04 or nbx[0] > bx[2] + 0.08:
                continue
            ntxt = nxt["text"].strip()
            if not ntxt or _SHEET_NO_HEADER_RE.search(ntxt) or _SHEET_NO_LABEL_ONLY_RE.match(ntxt) or _TB_SKIP_RE.match(ntxt):
                continue
            collapsed = re.sub(r"\s*([.\-])\s*", r"\1", ntxt)
            toks = [collapsed] + ([tok for tok in collapsed.split() if tok != collapsed] if " " in collapsed else [])
            for tok in toks:
                s = tok.strip(" :;-–—")
                if _is_valid_sheet_no_token(s):
                    sno = s.upper()
                    ncx = (nbx[0] + nbx[2]) * 0.5
                    score = (nbx[3] - nbx[1]) * 5.0 - abs(ncx - hcx) * 4.0 - dy * 2.0 + nbx[0] * 0.2 + nbx[1] * 0.2
                    below_cands.append((score, sno, _find_sheet_no_bbox(sno, items, line_dicts) or list(nbx)))
                    break
    if below_cands:
        below_cands.sort(key=lambda c: -c[0])
        return below_cands[0][1], below_cands[0][2]

    # 3. Collect standalone sheet number tokens in bottom-right / right-hand title block.
    tb_cands: list[tuple[float, str, list[float]]] = []
    for txt, x0, y0, x1, y1 in items:
        s = txt.strip()
        if (x0 >= 0.68 and y0 >= 0.72) or (x0 >= 0.80 and y0 >= 0.55) or (y0 >= 0.86 and x0 >= 0.55):
            if _is_valid_sheet_no_token(s):
                sno = s.upper()
                structured_bonus = 3.0 if _is_structured_sheet_no(sno) else 0.0
                score = structured_bonus + x0 + y0 + (y1 - y0) * 10.0
                tb_cands.append((score, sno, [x0, y0, x1, y1]))
    for ld in line_dicts:
        x0, y0, x1, y1 = ld["bbox"]
        if (x0 >= 0.68 and y0 >= 0.72) or (x0 >= 0.80 and y0 >= 0.55) or (y0 >= 0.86 and x0 >= 0.55):
            collapsed = re.sub(r"\s*([.\-])\s*", r"\1", ld["text"].strip())
            toks = [collapsed] + ([tok for tok in collapsed.split() if tok != collapsed] if " " in collapsed else [])
            for tok in toks:
                s = tok.strip(" :;-–—")
                if _is_valid_sheet_no_token(s):
                    sno = s.upper()
                    structured_bonus = 3.0 if _is_structured_sheet_no(sno) else 0.0
                    score = structured_bonus + x0 + y0 + (y1 - y0) * 10.0
                    tb_cands.append((score, sno, [x0, y0, x1, y1]))
    tb_cands.sort(key=lambda c: -c[0])

    # 4. Keep os_sheet_no only when structured/verified inside the title block or when no title-block candidate exists.
    if os_cand and _is_short_bare_sheet_no(os_cand):
        structured = next((c for c in tb_cands if _is_structured_sheet_no(c[1])), None)
        if structured is not None:
            return structured[1], structured[2]

    if os_cand:
        os_box = _find_sheet_no_bbox(os_cand, items, line_dicts)
        if _in_title_block_box(os_box) or not tb_cands:
            return os_cand.upper(), os_box

    if tb_cands:
        return tb_cands[0][1], tb_cands[0][2]

    # 5. Stacked 2-line sheet-number callout (e.g. "A8" directly above "001" inside a bottom-left circle).
    stacked_top_re = re.compile(r"^([A-Z]{1,3}\d{1,2})$")
    stacked_bot_re = re.compile(r"^(\d{2,3}[A-Z]?)$")
    stacked_exclude_prefixes = ("LT", "EL", "NO", "RT", "RW", "GL", "FL", "FF", "SS", "TO", "SL", "SC", "SK")
    stacked_cands: list[tuple[float, str, list[float]]] = []
    lower_items = [it for it in items if float(it[2]) >= 0.72 and str(it[0] or "").strip()]
    for txt_t, tx0, ty0, tx1, ty1 in lower_items:
        ts = txt_t.strip().upper()
        if not stacked_top_re.match(ts):
            continue
        if any(ts.startswith(px) and ts[len(px):].isdigit() for px in stacked_exclude_prefixes):
            continue
        tcx = (tx0 + tx1) * 0.5
        th = max(ty1 - ty0, 1e-4)
        for txt_b, bx0, by0, bx1, by1 in lower_items:
            bs = txt_b.strip().upper()
            if not stacked_bot_re.match(bs):
                continue
            dy = by0 - ty0
            if dy < 0.002 or dy > 0.040 or by0 < ty1 - 0.004:
                continue
            bcx = (bx0 + bx1) * 0.5
            if abs(tcx - bcx) > 0.025:
                continue
            bh = max(by1 - by0, 1e-4)
            ratio = bh / th
            if ratio < 0.35 or ratio > 2.8:
                continue
            cand = f"{ts}-{bs}"
            if _is_valid_sheet_no_token(cand) and _valid_vision_sheet_no(cand):
                score = (ty0 * 2.0) - abs(tcx - bcx) * 20.0 + th * 10.0
                stacked_cands.append((score, cand, [min(tx0, bx0), ty0, max(tx1, bx1), by1]))
    if stacked_cands:
        stacked_cands.sort(key=lambda c: -c[0])
        return stacked_cands[0][1], stacked_cands[0][2]

    return None, None


def _detect_page_scale(
    os_scale: dict | None,
    line_dicts: list[dict],
) -> tuple[dict | None, str]:
    """Detect the sheet's primary printed drawing scale -> ({label, upp, multi} | None, why)."""
    import scale_labels

    titles = [ld for ld in line_dicts if scale_labels.is_view_title(ld["text"])]
    found: dict[str, dict] = {}
    under_title: dict[str, str] = {}
    for ld in line_dicts:
        bx = ld["bbox"]
        for label in scale_labels.scales_in(ld["text"]):
            row = found.setdefault(label, {"label": label, "count": 0, "plan_views": 0})
            row["count"] += 1
            near = None
            if scale_labels.is_view_title(ld["text"]):
                near = ld
            else:
                best = None
                for t in titles:
                    tb = t["bbox"]
                    dy = bx[1] - tb[3]
                    overlap = min(bx[2], tb[2]) - max(bx[0], tb[0])
                    if -0.005 <= dy <= 0.045 and overlap > -0.02 and (best is None or dy < best[0]):
                        best = (dy, t)
                near = best[1] if best else None
            if near is not None:
                under_title.setdefault(label, near["text"])
                if scale_labels.PLAN_TITLE.search(near["text"]) and not scale_labels.NOT_PLAN.search(near["text"]):
                    row["plan_views"] += 1

    notes = sorted(found.values(), key=lambda r: (-r["plan_views"], -r["count"]))
    os_label = (os_scale or {}).get("label") if isinstance(os_scale, dict) else None
    picked_label = None
    if notes:
        top = max((r["plan_views"], r["count"]) for r in notes)
        tied = [r for r in notes if (r["plan_views"], r["count"]) == top]
        match = next((r for r in tied if r["label"] == os_label), None)
        best_note = match or max(tied, key=lambda r: scale_labels.label_upp(r["label"]) or 0.0)
        picked_label = best_note["label"]
    elif os_label and scale_labels.label_upp(os_label):
        picked_label = os_label

    if not picked_label:
        return None, ""

    upp = scale_labels.label_upp(picked_label)
    if not upp:
        return None, ""
    multi = len(notes) > 1 or bool((os_scale or {}).get("multi"))
    near_txt = under_title.get(picked_label)
    why = (
        f"printed under {near_txt}"
        if near_txt
        else "printed scale note on sheet (local on-device reader)"
    )
    return {"label": picked_label, "upp": upp, "multi": multi}, why


def _valid_sheet_title(cand: str, sheet_no: str | None = None) -> str | None:
    return _clean_sheet_title(cand, sheet_no)


def _extract_sheet_title_with_source(
    sheet_no: str | None,
    page_dict: dict,
    line_dicts: list[dict],
    drawing_index_titles: dict[str, str],
    page_tables: list[dict],
) -> tuple[str | None, bool]:
    """Return ``(title, strong_title_block_or_index)`` so loose body callouts never overwrite explicit CAD titles."""
    from project_record import inventory, sheets as sheetmeta

    # 1. Explicit SHEET TITLE / DRAWING TITLE / JUDUL GAMBAR label in title block.
    tb_lines = [ld for ld in line_dicts if ld["bbox"][0] >= 0.58 and ld["bbox"][1] >= 0.45]
    tb_lines.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))
    for i, ld in enumerate(tb_lines):
        m = _TB_TITLE_LABEL_RE.match(ld["text"].strip())
        if m:
            inline = _valid_sheet_title(m.group(1), sheet_no)
            if inline:
                return inline, True
            max_x = max(ld["bbox"][2] + 0.08, ld["bbox"][0] + 0.16)
            for j in range(i + 1, min(len(tb_lines), i + 6)):
                nxt = tb_lines[j]
                dy = nxt["bbox"][1] - ld["bbox"][3]
                if dy > 0.085:
                    break
                if dy < 0:
                    continue
                if not (ld["bbox"][0] - 0.06 <= nxt["bbox"][0] <= max_x):
                    continue
                ntxt = nxt["text"].strip()
                if _TB_TITLE_ONLY_RE.match(ntxt):
                    continue
                if _TB_SKIP_RE.match(ntxt) and nxt["bbox"][0] <= ld["bbox"][0] + 0.04:
                    break
                below = _valid_sheet_title(ntxt, sheet_no)
                if below:
                    if j + 1 < len(tb_lines):
                        nxt2 = tb_lines[j + 1]
                        if (
                            0 <= nxt2["bbox"][1] - nxt["bbox"][3] <= 0.018
                            and ld["bbox"][0] - 0.06 <= nxt2["bbox"][0] <= max_x
                            and not _TB_TITLE_ONLY_RE.match(nxt2["text"].strip())
                        ):
                            extra = _valid_sheet_title(nxt2["text"], sheet_no)
                            if extra and not inventory.is_generic_title(extra) and len(below) + 1 + len(extra) <= 110:
                                below = f"{below} {extra}"
                    return below, True

    # 2. Drawing index table lookup by normalized sheet number (beats loose title-block/view heuristics).
    if sheet_no:
        idx_title = _valid_sheet_title(drawing_index_titles.get(_norm_sheet_no(sheet_no)) or "", sheet_no)
        if idx_title:
            return idx_title, True

    # 3. Title-block lines carrying drawing-title keywords (preferring bottom-right title block).
    tb_candidates: list[tuple[float, str]] = []
    for ld in tb_lines:
        if ld["bbox"][0] < 0.65 and ld["bbox"][1] < 0.75:
            continue
        t = _valid_sheet_title(ld["text"], sheet_no)
        if not t or inventory.is_generic_title(t):
            continue
        if _DRAWING_TITLE_HINT_RE.search(t):
            height_bonus = (ld["bbox"][3] - ld["bbox"][1]) * 20.0
            pos_bonus = (1.0 if ld["bbox"][0] >= 0.70 and ld["bbox"][1] >= 0.65 else 0.0)
            tb_candidates.append((pos_bonus + height_bonus + ld["bbox"][1], t))
    if tb_candidates:
        tb_candidates.sort(key=lambda item: -item[0])
        return tb_candidates[0][1], True

    # 4. View titles printed on the sheet.
    v_titles = sheetmeta.view_titles(page_dict) + sheetmeta.elevation_titles(page_dict)
    for vt in v_titles:
        cleaned_vt = re.sub(r"^\s*[A-Z]?\d{1,2}\s+", "", str(vt or "")).strip()
        vt_ok = _valid_sheet_title(cleaned_vt, sheet_no) or _valid_sheet_title(vt, sheet_no)
        if vt_ok and not inventory.is_generic_title(vt_ok):
            return vt_ok, False
    view_cands: list[tuple[int, float, float, str]] = []
    for ld in line_dicts:
        bx = ld["bbox"]
        if bx[0] >= 0.78:
            continue
        txt = re.sub(r"\s+", " ", str(ld.get("text") or "")).strip()
        if not txt or txt.endswith(".") or len(txt.split()) > 9:
            continue
        if re.match(r"^\s*[A-Z]{1,3}-?\d+[.\-]\d", txt):
            continue
        if re.search(r"\b(?:DENAH|POTONGAN|TAMPAK|RENCANA|DETAIL)\b", txt, re.I) and not re.search(
            r"\b(?:NOTES?|CATATAN|LEGEND|LEGENDA|SCHEDULE|DAFTAR|SEE|REFER|FOR|TO|OF|WITH)\b", txt, re.I
        ):
            cleaned_vt = re.sub(r"^\s*[A-Z]?\d{1,2}\s+", "", txt).strip()
            vt_ok = _valid_sheet_title(cleaned_vt, sheet_no) or _valid_sheet_title(txt, sheet_no)
            if vt_ok and not inventory.is_generic_title(vt_ok):
                prio = 0 if re.search(r"\b(?:DENAH|POTONGAN|TAMPAK|RENCANA)\b", vt_ok, re.I) else 1
                view_cands.append((prio, -(bx[3] - bx[1]), -bx[1], vt_ok))
    if view_cands:
        view_cands.sort()
        return view_cands[0][3], False

    # 5. Single or primary schedule title on a schedule sheet.
    for tbl in page_tables:
        reg = tbl.get("region")
        if isinstance(reg, list) and len(reg) == 4 and reg[0] >= 0.78 and reg[3] <= 0.30:
            continue
        tt = (tbl.get("title") or {}).get("text") if isinstance(tbl.get("title"), dict) else tbl.get("title")
        tt_ok = _valid_sheet_title(str(tt or ""), sheet_no)
        if tt_ok and not inventory.is_generic_title(tt_ok):
            return tt_ok, False

    return None, False


def _extract_sheet_title(
    sheet_no: str | None,
    page_dict: dict,
    line_dicts: list[dict],
    drawing_index_titles: dict[str, str],
    page_tables: list[dict],
) -> str | None:
    """Extract clean sheet title from title block, drawing index table, or view titles."""
    title, _strong = _extract_sheet_title_with_source(
        sheet_no, page_dict, line_dicts, drawing_index_titles, page_tables
    )
    return title


def _drawing_index_tables_on_page(words: list, w: float, h: float, sheet: str) -> list[dict]:
    """Extract SHEET INDEX / DRAWING INDEX / DRAWING LIST / DAFTAR GAMBAR tables."""
    from reading import sheet_set
    from reading.text_tables import _collapse_spaced_letters, _lines as tt_lines, _segments

    lines = tt_lines(words, w, h)
    if not lines:
        return []
    med_h = sorted(l["y1"] - l["y0"] for l in lines)[len(lines) // 2] or 6.0
    _hdr_kw_re = re.compile(
        r"\b(?:SHEET|NUMBER|NO\.?|GAMBAR|KODE|LEMBAR|TITLE|JUDUL|NAMA|DESCRIPTION|SKALA|SCALE|KETERANGAN|REMARKS?)\b",
        re.I,
    )
    _ord_hdr_re = re.compile(r"^(?:NOMOR|NO\.?|#|URUT)$", re.I)
    _sheet_hdr_re = re.compile(r"^(?:KODE|NO\.?|NOMOR|SHEET|DWG\.?|DRAWING)$", re.I)
    _scale_hdr_re = re.compile(r"^(?:SKALA|SCALE)$", re.I)

    out: list[dict] = []
    for i, line in enumerate(lines):
        line_segs = _segments(line, med_h * 6)
        for si, seg in enumerate(line_segs):
            txt = _collapse_spaced_letters(seg["text"]).strip()
            if not sheet_set.is_drawing_index_title(txt):
                continue
            if seg["x0"] >= 0.78 * w:
                continue
            prev_right = line_segs[si - 1]["x1"] + med_h * 2 if si > 0 else 0.0
            has_right_hdr = si + 1 < len(line_segs)
            right_cap = line_segs[si + 1]["x0"] - med_h * 2 if has_right_hdr else min(w, 0.765 * w)
            x_lo = max(prev_right, seg["x0"] - med_h * 4)
            x_hi = min(right_cap, max(seg["x1"], seg["x0"]) + w * 0.65)
            for j in range(i + 1, min(len(lines), i + 5)):
                if lines[j]["y0"] - seg["y1"] > med_h * 7.5:
                    break
                hdr_words = [wd for wd in lines[j]["words"] if prev_right <= wd[0] <= right_cap]
                if len(hdr_words) >= 2:
                    hx0, hx1 = min(wd[0] for wd in hdr_words), max(wd[2] for wd in hdr_words)
                    if hx0 < seg["x1"] + med_h * 4 and hx1 > seg["x0"] - med_h * 4:
                        x_lo = max(prev_right, min(x_lo, hx0 - med_h * 4))
                        x_hi = min(right_cap, max(x_hi, hx1 + med_h * 6))
                    break

            body = []
            last_y = seg["y1"]
            for nxt in lines[i + 1 :]:
                gap_limit = med_h * (7.5 if not body else 4.5)
                if nxt["y0"] - last_y > gap_limit:
                    break
                parts = [s for s in _segments(nxt, med_h * 6) if s["x1"] > x_lo and s["x0"] < x_hi]
                words_in = [wd for s in parts for wd in s["words"] if x_lo <= wd[0] <= x_hi]
                if not words_in:
                    continue
                body.append(words_in)
                last_y = max(wd[3] for wd in words_in)
                if len(body) > 300:
                    break
            if not body:
                continue

            start_idx = 0
            while start_idx < min(2, len(body)):
                row_words = body[start_idx]
                row_txt = _collapse_spaced_letters(" ".join(wd[4] for wd in row_words)).upper()
                has_sheet_tok = any(
                    _is_valid_sheet_no_token(_collapse_spaced_letters(wd[4]).strip(" :;-–—"))
                    for wd in row_words
                )
                if _hdr_kw_re.search(row_txt) and not has_sheet_tok:
                    start_idx += 1
                else:
                    break
            if start_idx >= len(body):
                continue

            hdr_words_all = [wd for r in body[:start_idx] for wd in r]
            sheet_xs: list[float] = []
            ord_pairs: list[tuple[float, float]] = []
            for rwords in body[start_idx:]:
                for wi, wd in enumerate(rwords):
                    tok = _collapse_spaced_letters(wd[4]).strip(" :;-–—")
                    if _is_valid_sheet_no_token(tok):
                        sheet_xs.append(wd[0])
                        if wi > 0:
                            pw = rwords[wi - 1]
                            ptok = _collapse_spaced_letters(pw[4]).strip()
                            if re.fullmatch(r"\d{1,4}\.?", ptok):
                                ord_pairs.append((wd[0], pw[0]))

            panel_clusters: list[float] = []
            for sx in sorted(sheet_xs):
                if not panel_clusters or sx - panel_clusters[-1] > max(w * 0.12, med_h * 12):
                    panel_clusters.append(sx)

            panel_ranges: list[tuple[float, float]] = []
            if len(panel_clusters) >= 2:
                splits: list[float] = [x_lo]
                for ci in range(1, len(panel_clusters)):
                    prev_cx = panel_clusters[ci - 1]
                    cur_cx = panel_clusters[ci]
                    bound_x: float | None = None
                    if hdr_words_all:
                        mid_hdrs = [
                            hw for hw in sorted(hdr_words_all, key=lambda it: it[0])
                            if prev_cx + med_h * 4 < hw[0] < cur_cx - med_h * 0.5
                        ]
                        for hw in mid_hdrs:
                            ht = _collapse_spaced_letters(hw[4]).strip()
                            if _ord_hdr_re.match(ht):
                                bound_x = hw[0] - med_h * 1.5
                                break
                        if bound_x is None:
                            for hw in mid_hdrs:
                                ht = _collapse_spaced_letters(hw[4]).strip()
                                if _sheet_hdr_re.match(ht):
                                    bound_x = hw[0] - med_h * 1.5
                                    break
                    if bound_x is None:
                        near_ords = [
                            ox for sx, ox in ord_pairs
                            if abs(sx - cur_cx) <= med_h * 8 and prev_cx + med_h * 4 < ox < cur_cx
                        ]
                        if near_ords:
                            bound_x = min(near_ords) - med_h * 1.5
                    if bound_x is None:
                        bound_x = cur_cx - med_h * 1.5
                    splits.append(max(splits[-1] + med_h * 4, bound_x))
                splits.append(x_hi + 1.0)
                for pi in range(len(splits) - 1):
                    panel_ranges.append((splits[pi], splits[pi + 1]))
            else:
                panel_ranges.append((x_lo, x_hi + 1.0))

            rows = []
            has_scale_col = False
            for p_lo, p_hi in panel_ranges:
                panel_sheet_xs = [sx for sx in sheet_xs if p_lo <= sx < p_hi]
                panel_sx = min(panel_sheet_xs) if panel_sheet_xs else p_lo
                scale_col_x0: float | None = None
                for hw in hdr_words_all:
                    if p_lo <= hw[0] < p_hi and _scale_hdr_re.match(_collapse_spaced_letters(hw[4]).strip()):
                        if hw[0] > panel_sx + med_h * 3:
                            scale_col_x0 = hw[0] - med_h * 2.5
                            break

                for rwords_all in body[start_idx:]:
                    rwords = [wd for wd in rwords_all if p_lo <= (wd[0] + wd[2]) * 0.5 < p_hi]
                    if not rwords:
                        continue
                    first_w = rwords[0]
                    cand_no = _collapse_spaced_letters(first_w[4]).strip(" :;-–—")
                    rest = rwords[1:]
                    if re.fullmatch(r"\d{1,4}\.?", cand_no) and len(rwords) >= 2:
                        second_w = rwords[1]
                        second_no = _collapse_spaced_letters(second_w[4]).strip(" :;-–—")
                        if _is_valid_sheet_no_token(second_no):
                            first_w = second_w
                            cand_no = second_no
                            rest = rwords[2:]
                    if not _is_valid_sheet_no_token(cand_no):
                        continue
                    if scale_col_x0 is not None:
                        title_words = [wd for wd in rest if wd[0] < scale_col_x0]
                        scale_words = [wd for wd in rest if wd[0] >= scale_col_x0]
                    else:
                        title_words = rest
                        scale_words = []
                    title_txt = _collapse_spaced_letters(" ".join(wd[4] for wd in title_words)).strip(" -–—:")
                    scale_txt = _collapse_spaced_letters(" ".join(wd[4] for wd in scale_words)).strip()
                    if title_txt:
                        m_sc = _INDEX_TRAILING_SCALE_RE.search(title_txt)
                        if m_sc:
                            stripped = title_txt[: m_sc.start()].strip(" -–—:")
                            if stripped:
                                if not scale_txt:
                                    scale_txt = m_sc.group(0).strip()
                                title_txt = stripped
                    no_box = _norm_box(first_w[0], first_w[1], first_w[2], first_w[3], w, h)
                    cells = {"SHEET": {"text": cand_no, "bbox": no_box}}
                    if title_words and title_txt:
                        t_box = _norm_box(
                            min(wd[0] for wd in title_words),
                            min(wd[1] for wd in title_words),
                            max(wd[2] for wd in title_words),
                            max(wd[3] for wd in title_words),
                            w,
                            h,
                        )
                        cells["TITLE"] = {"text": title_txt, "bbox": t_box}
                    if scale_txt:
                        has_scale_col = True
                        if scale_words:
                            s_box = _norm_box(
                                min(wd[0] for wd in scale_words),
                                min(wd[1] for wd in scale_words),
                                max(wd[2] for wd in scale_words),
                                max(wd[3] for wd in scale_words),
                                w,
                                h,
                            )
                        else:
                            s_box = cells.get("TITLE", cells["SHEET"])["bbox"]
                        cells["SCALE"] = {"text": scale_txt, "bbox": s_box}
                    rows.append({"key": cand_no, "sheet": sheet, "cells": cells})
            if rows:
                tbox = _norm_box(seg["x0"], seg["y0"], seg["x1"], seg["y1"], w, h)
                xs = [c["bbox"][0] for r in rows for c in r["cells"].values()] + [
                    c["bbox"][2] for r in rows for c in r["cells"].values()
                ]
                ys = [c["bbox"][3] for r in rows for c in r["cells"].values()]
                hdrs = ["SHEET", "TITLE", "SCALE"] if has_scale_col else ["SHEET", "TITLE"]
                out.append({
                    "sheet": sheet,
                    "title": {"sheet": sheet, "text": txt, "bbox": tbox},
                    "kind": "reference",
                    "schedule_type": "drawing-index",
                    "headers": hdrs,
                    "columns": hdrs,
                    "region": [min(xs + [tbox[0]]), tbox[1], max(xs + [tbox[2]]), max(ys + [tbox[3]])],
                    "rows": rows,
                    "source": "local_indexer",
                })
    return out


def _boxes_overlap(a: list | None, b: list | None, ratio: float = 0.35) -> bool:
    if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == 4 and len(b) == 4):
        return False
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return False
    inter = ix * iy
    small = min(max(1e-9, (a[2] - a[0]) * (a[3] - a[1])), max(1e-9, (b[2] - b[0]) * (b[3] - b[1])))
    return (inter / small) >= ratio


def _table_title_str(t: dict) -> str:
    tt = t.get("title")
    return str((tt.get("text") if isinstance(tt, dict) else tt) or "").strip()


def _normalize_table(t: dict, sheet_no_by_key: dict[str, str | None]) -> dict:
    sheet = _norm_key(t.get("sheet") or "")
    title_raw = t.get("title")
    if isinstance(title_raw, dict):
        title_obj = {
            "sheet": _norm_key(title_raw.get("sheet") or sheet),
            "text": str(title_raw.get("text") or ""),
            "bbox": title_raw.get("bbox"),
        }
    elif title_raw:
        title_obj = {"sheet": sheet, "text": str(title_raw), "bbox": None}
    else:
        title_obj = None
    headers = [str(h) for h in (t.get("headers") or t.get("columns") or [])]
    kind = str(t.get("kind") or "schedule")
    if kind == "room_finish":
        kind = "room-finish"
    rows = []
    for r in t.get("rows") or []:
        rsheet = _norm_key(r.get("sheet") or sheet)
        cells = {}
        for col, cell in (r.get("cells") or {}).items():
            if isinstance(cell, dict):
                cells[str(col)] = {
                    "text": str(cell.get("text") or ""),
                    "bbox": cell.get("bbox"),
                    **({"sheet": _norm_key(cell["sheet"])} if cell.get("sheet") else {}),
                }
            elif cell is not None:
                cells[str(col)] = {"text": str(cell), "bbox": None}
        rows.append({
            **r,
            "key": str(r.get("key") or ""),
            "sheet": rsheet,
            "cells": cells,
        })
    return {
        **t,
        "sheet": sheet,
        "sheet_no": t.get("sheet_no") or sheet_no_by_key.get(sheet),
        "kind": kind,
        "title": title_obj,
        "headers": headers,
        "columns": headers,
        "rows": rows,
    }


def _unrot_to_vis(pt: tuple[float, float] | list[float], w0: float, h0: float, rot: int) -> tuple[float, float]:
    x, y = float(pt[0]), float(pt[1])
    r = rot % 360
    if r == 90:
        return (h0 - y, x)
    if r == 180:
        return (w0 - x, h0 - y)
    if r == 270:
        return (y, w0 - x)
    return (x, y)


def _read_placed_doors_for_page(
    pdf_path: Path,
    page_1based: int,
    w_vis: float,
    h_vis: float,
    ft_per_pt: float | None,
    items: list[list],
    scheduled_door_marks: set[str],
) -> dict | None:
    """Run the open-source WASM door-swing reader on one page and format in visual page fractions."""
    if Path(pdf_path).suffix.lower() == ".cad":
        return None
    import door_swings
    import os_reading

    try:
        job: dict[str, Any] = {"path": str(pdf_path), "page": int(page_1based)}
        if ft_per_pt and ft_per_pt > 0:
            job["fpp"] = float(ft_per_pt)
        got = os_reading.run("doors", job)
    except Exception:  # noqa: BLE001
        return None

    w0, h0 = (got.get("page_pt") or [w_vis, h_vis])[:2]
    w0, h0 = max(1.0, float(w0)), max(1.0, float(h0))
    rot = int(got.get("rotate") or 0) % 360
    fpp_used = float(got.get("fpp") or ft_per_pt or (1.0 / 18.0))
    raw_doors = [d for d in (got.get("doors") or []) if not d.get("stall")]

    # Candidate door tag items on this sheet for matching nearby marks.
    tag_items: list[tuple[str, float, float]] = []
    for txt, x0, y0, x1, y1 in items:
        s = str(txt or "").strip("()[] ")
        if not s:
            continue
        if _canonical(s) in scheduled_door_marks or door_swings.DOOR_TAG.match(s):
            tag_items.append((s.upper(), (x0 + x1) / 2.0, (y0 + y1) / 2.0))

    doors_out: list[dict] = []
    for d in raw_doors:
        raw_leaves = d.get("leaves") or []
        jl = d.get("jambLine") or [[0.0, 0.0], [0.0, 0.0]]
        b = d.get("box") or [0.0, 0.0, 0.0, 0.0]
        c0 = _unrot_to_vis((b[0], b[1]), w0, h0, rot)
        c1 = _unrot_to_vis((b[2], b[3]), w0, h0, rot)
        box_norm = _norm_box(c0[0], c0[1], c1[0], c1[1], w_vis, h_vis)

        leaves_out: list[dict] = []
        if raw_leaves:
            for lf_idx, lf in enumerate(raw_leaves[:2]):
                hx, hy = float(lf["hinge"][0]), float(lf["hinge"][1])
                tx, ty = float(lf["tip"][0]), float(lf["tip"][1])
                rad_pt = float(lf.get("radiusPt") or math.hypot(tx - hx, ty - hy) or 36.0)
                if len(raw_leaves) >= 2:
                    other = raw_leaves[1 - lf_idx]["hinge"]
                    ox, oy = float(other[0]), float(other[1])
                    dist = math.hypot(ox - hx, oy - hy) or 1.0
                    cx_pt = hx + (ox - hx) * min(0.5, rad_pt / dist)
                    cy_pt = hy + (oy - hy) * min(0.5, rad_pt / dist)
                else:
                    j0, j1 = jl[0], jl[1]
                    d0 = math.hypot(float(j0[0]) - hx, float(j0[1]) - hy)
                    d1 = math.hypot(float(j1[0]) - hx, float(j1[1]) - hy)
                    strike = j1 if d1 >= d0 else j0
                    cx_pt, cy_pt = float(strike[0]), float(strike[1])
                    if math.hypot(cx_pt - hx, cy_pt - hy) < 1e-3:
                        cx_pt, cy_pt = hx + rad_pt, hy

                h_vis_pt = _unrot_to_vis((hx, hy), w0, h0, rot)
                t_vis_pt = _unrot_to_vis((tx, ty), w0, h0, rot)
                c_vis_pt = _unrot_to_vis((cx_pt, cy_pt), w0, h0, rot)

                hinge_norm = [round(_clamp01(h_vis_pt[0] / w_vis), 6), round(_clamp01(h_vis_pt[1] / h_vis), 6)]
                tip_norm = [round(_clamp01(t_vis_pt[0] / w_vis), 6), round(_clamp01(t_vis_pt[1] / h_vis), 6)]
                closed_norm = [round(_clamp01(c_vis_pt[0] / w_vis), 6), round(_clamp01(c_vis_pt[1] / h_vis), 6)]
                rad_ft = max(0.5, rad_pt * fpp_used)
                width_in = max(12, int(round((rad_ft * 12.0) / 2.0) * 2))
                try:
                    leaf_hand = door_swings.hand(h_vis_pt, t_vis_pt, c_vis_pt)
                except Exception:  # noqa: BLE001
                    leaf_hand = "RH"
                leaves_out.append({
                    "hinge_norm": hinge_norm,
                    "closed_norm": closed_norm,
                    "open_norm": tip_norm,
                    "tip_norm": tip_norm,
                    "ends_norm": [closed_norm, tip_norm],
                    "radius_ft": round(rad_ft, 3),
                    "width_in": width_in,
                    "hand": leaf_hand,
                })
        else:
            # Fallback if a door entry had jambLine without leaf detail.
            j0_v = _unrot_to_vis(jl[0], w0, h0, rot)
            j1_v = _unrot_to_vis(jl[1], w0, h0, rot)
            rad_pt = math.hypot(j1_v[0] - j0_v[0], j1_v[1] - j0_v[1]) or 36.0
            rad_ft = max(0.5, rad_pt * fpp_used)
            width_in = max(12, int(round((rad_ft * 12.0) / 2.0) * 2))
            hinge_norm = [round(_clamp01(j0_v[0] / w_vis), 6), round(_clamp01(j0_v[1] / h_vis), 6)]
            closed_norm = [round(_clamp01(j1_v[0] / w_vis), 6), round(_clamp01(j1_v[1] / h_vis), 6)]
            leaves_out.append({
                "hinge_norm": hinge_norm,
                "closed_norm": closed_norm,
                "open_norm": closed_norm,
                "tip_norm": closed_norm,
                "ends_norm": [closed_norm, closed_norm],
                "radius_ft": round(rad_ft, 3),
                "width_in": width_in,
                "hand": "RH",
            })

        # Match nearest door tag within ~2 door widths of the door box center.
        dcx = (box_norm[0] + box_norm[2]) / 2.0
        dcy = (box_norm[1] + box_norm[3]) / 2.0
        span = max(0.025, max(box_norm[2] - box_norm[0], box_norm[3] - box_norm[1]) * 1.8)
        near_tags = sorted(
            (
                (math.hypot(tx - dcx, ty - dcy), (0 if _canonical(t) in scheduled_door_marks else 1), t)
                for t, tx, ty in tag_items
                if math.hypot(tx - dcx, ty - dcy) <= span
            ),
            key=lambda x: (x[1], x[0]),
        )
        matched_tag = near_tags[0][2] if near_tags else None

        door_entry: dict[str, Any] = {
            "box_norm": box_norm,
            "kind": "pair" if (d.get("pair") or len(leaves_out) == 2) else "single",
            "leaves": leaves_out,
        }
        if matched_tag:
            door_entry["tag"] = matched_tag
        doors_out.append(door_entry)

    return {
        "doors": doors_out,
        "fpp": round(fpp_used, 6),
        "page_pt": [w_vis, h_vis],
        "scale_source": str(got.get("scaleSource") or ("given" if ft_per_pt else "arcs")),
        "sliders": [],
    }


def _extract_legends_for_sheet(
    sheet_id: str,
    line_dicts: list[dict],
    page_tables: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Extract legend entries and legend headings on a sheet."""
    from reading.legend_entries import CODE as LEGEND_CODE_RE, legend_entries

    entries: list[dict] = []
    legends_meta: list[dict] = []
    seen_codes: set[str] = set()

    # 1. Bounded spatial product legends (e.g. CPT-1 with MANUFACTURER:/STYLE:/COLOR: lines).
    source_view = {"sheet": sheet_id, "lines": line_dicts, "truncated": False, "coverage": {"complete": True}}
    candidate_codes = sorted({
        re.sub(r"\s+", "", m.group()).upper()
        for ld in line_dicts
        if (m := LEGEND_CODE_RE.match(ld["text"].strip()))
    })
    for code in candidate_codes:
        got = legend_entries(source_view, code)
        for ent in got.get("entries") or []:
            desc = " ".join(
                ln["text"].strip() for ln in (ent.get("lines") or []) if ln.get("text")
            ).strip()
            entries.append({
                "sheet_id": sheet_id,
                "legend_title": "FINISH LEGEND",
                "kind": "material",
                "code": code,
                "description": desc[:400],
                "swatch_bbox_norm": ent.get("bbox"),
                "signature": {"type": "text"},
                "text_bbox_norm": ent.get("bbox"),
            })
            seen_codes.add(_canonical(code))

    # 2. Tables titled "... LEGEND".
    for tbl in page_tables:
        tt = _table_title_str(tbl)
        if not re.search(r"\bLEGEND\b", tt, re.I) or re.search(r"\bKEY\s*NOTES?\b", tt, re.I):
            continue
        legends_meta.append({"sheet_id": sheet_id, "title": tt, "bbox_norm": (tbl.get("title") or {}).get("bbox")})
        for row in tbl.get("rows") or []:
            rkey = str(row.get("key") or "").strip()
            if not rkey or _canonical(rkey) in seen_codes:
                continue
            cells = row.get("cells") or {}
            other_texts = [
                str(c.get("text") or "").strip()
                for c in cells.values()
                if isinstance(c, dict) and _canonical(c.get("text")) != _canonical(rkey)
            ]
            desc = " — ".join(t for t in other_texts if t)
            bboxes = [c["bbox"] for c in cells.values() if isinstance(c, dict) and isinstance(c.get("bbox"), list)]
            rbox = (
                [
                    min(b[0] for b in bboxes),
                    min(b[1] for b in bboxes),
                    max(b[2] for b in bboxes),
                    max(b[3] for b in bboxes),
                ]
                if bboxes
                else tbl.get("region")
            )
            entries.append({
                "sheet_id": sheet_id,
                "legend_title": tt,
                "kind": "symbol",
                "code": rkey,
                "description": desc[:400] or rkey,
                "swatch_bbox_norm": rbox,
                "signature": {"type": "text"},
                "text_bbox_norm": rbox,
            })
            seen_codes.add(_canonical(rkey))

    # 3. Scope keys ("CROSS HATCH INDICATES AREAS NOT IN CONTRACT").
    for ld in line_dicts:
        if _SCOPE_KEY_RE.search(ld["text"]):
            entries.append({
                "sheet_id": sheet_id,
                "legend_title": "SCOPE KEY",
                "kind": "scope",
                "code": None,
                "effect": "exclude",
                "description": ld["text"][:300],
                "swatch_bbox_norm": ld["bbox"],
                "signature": {"type": "scope_note"},
                "text_bbox_norm": ld["bbox"],
            })

    return entries, legends_meta


def _extract_plans_info_from_lines(sheet_order: list[str], lines_by_sheet: dict[str, list[dict]]) -> dict:
    """Thread-safe title-block project metadata extraction matching `title_block.from_plans` schema."""
    import title_block as tb

    target_sheets = sheet_order[: tb.MAX_FILES * tb.PAGES_PER_FILE]
    found: dict[str, dict] = {}
    for sheet in target_sheets:
        lines = [
            l for l in (lines_by_sheet.get(sheet) or [])
            if isinstance(l.get("bbox"), list) and len(l["bbox"]) == 4 and str(l.get("text") or "").strip()
        ]
        for field, (pat, strong) in tb._LABELS.items():
            if field in found and found[field]["strong"]:
                continue
            for label in lines:
                m = pat.match(str(label["text"]))
                if not m or tb._SENTENCE.search(label["text"]):
                    continue
                rest = tb._clean(m.groupdict().get("rest") or m.groupdict().get("rest2") or "")
                after = [l["text"] for l in tb._below(label, lines)] + [l["text"] for l in tb._beside(label, lines)]
                value = tb._value(field, rest, after)
                if not value and field in ("architect", "building_owner"):
                    value = tb._value(
                        field,
                        "",
                        [l["text"] for l in tb._below(label, lines, 2, tb.NAME_GAP)]
                        + [l["text"] for l in tb._above(label, lines)],
                    )
                is_strong = bool(m.groupdict().get("own")) if strong is None else strong
                if value and (field not in found or is_strong):
                    found[field] = {
                        "value": value,
                        "sheet": sheet,
                        "line": tb._clean(label["text"])[:80],
                        "strong": is_strong,
                    }
                    if is_strong:
                        break
        if target_sheets and sheet == target_sheets[0] and not (found.get("address") or {}).get("strong"):
            sites = tb._site_addresses(lines)
            if len(sites) == 1:
                found["address"] = {
                    "value": sites[0],
                    "sheet": sheet,
                    "line": "cover sheet project block",
                    "strong": True,
                }
            elif "address" not in found:
                texts = [l["text"] for l in sorted(lines, key=lambda l: (round(l["bbox"][0], 2), l["bbox"][1]))]
                value = sites[0] if sites else tb._address(texts)
                if value and tb._CITY.search(value):
                    found["address"] = {"value": value, "sheet": sheet, "line": "cover sheet", "strong": False}
        if not (found.get("plan_date") or {}).get("strong"):
            dated = tb._set_date(lines)
            if dated:
                found["plan_date"] = {"value": dated[0], "sheet": sheet, "line": dated[1], "strong": True}
        if all(f in found and found[f]["strong"] for f in tb.FIELDS):
            break

    roles: list[dict] = []
    project_data: list[dict] = []
    for sheet in target_sheets:
        lines = [
            l for l in (lines_by_sheet.get(sheet) or [])
            if isinstance(l.get("bbox"), list) and len(l["bbox"]) == 4 and str(l.get("text") or "").strip()
        ]
        if not roles:
            for l in lines:
                m = tb._ROLE_HEAD.match(str(l["text"]))
                if m:
                    block = tb._block_under(l, lines)
                    role = tb._clean(re.sub(r"_+", " ", m.group("role"))).upper()
                    if (
                        block
                        and sum(bool(tb._SHEET_NO.match(t)) for t in block) * 2 < len(block)
                        and role not in {r["role"] for r in roles}
                    ):
                        roles.append({"role": role, "lines": block, "sheet": sheet})
        if not project_data:
            for l in lines:
                m = tb._DATA_LINE.match(tb._clean(l["text"]))
                if (
                    m
                    and not tb._SENTENCE.search(l["text"])
                    and (tb._clean(m.group("label")), tb._clean(m.group("value")))
                    not in {(d["label"], d["value"]) for d in project_data}
                ):
                    project_data.append({
                        "label": tb._clean(m.group("label")),
                        "value": tb._clean(m.group("value")),
                        "sheet": sheet,
                    })
            project_data = project_data[:40]
        if roles and project_data:
            break

    dir_info = {"directory": roles[:30], "project_data": project_data}
    tb._from_directory(found, dir_info)
    return {"found": found, **dir_info}


def _find_rooms_on_plan_page(sheet_id: str, line_dicts: list[dict], table_regions: list[list[float]]) -> list[dict]:
    """Supplement graph rooms with adjacent ROOM NAME + ROOM NUMBER pairs on plan sheets."""
    def _in_tbl(bb):
        cx, cy = (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0
        return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in table_regions)

    plan_lines = [
        ld for ld in line_dicts
        if ld["bbox"][0] < 0.85 and not _in_tbl(ld["bbox"])
    ]
    rooms: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for i, ld in enumerate(plan_lines):
        txt = ld["text"].strip()
        if _ROOM_NUM_RE.match(txt) and any(c.isdigit() for c in txt):
            bx = ld["bbox"]
            cx, cy = (bx[0] + bx[2]) / 2.0, (bx[1] + bx[3]) / 2.0
            # Look just above or below for a short room-name label.
            best_name = None
            best_dist = 1.0
            for j, other in enumerate(plan_lines):
                if i == j:
                    continue
                ot = other["text"].strip()
                if len(ot) > 36 or _ROOM_NUM_RE.match(ot) or not _ROOM_WORD_RE.search(ot):
                    continue
                ob = other["bbox"]
                ocx, ocy = (ob[0] + ob[2]) / 2.0, (ob[1] + ob[3]) / 2.0
                if abs(ocx - cx) <= 0.06 and abs(ocy - cy) <= 0.04:
                    d = math.hypot(ocx - cx, ocy - cy)
                    if d < best_dist:
                        best_dist = d
                        best_name = (ot, ob)
            if best_name is not None:
                sig = (txt.upper(), round(cy * 100))
                if sig not in seen:
                    seen.add(sig)
                    rooms.append({
                        "sheet": sheet_id,
                        "tag": txt.upper(),
                        "name": best_name[0].upper(),
                        "bbox": bx,
                        "name_bbox": best_name[1],
                    })
    return rooms


def _spec_book_summary_from_generation(gen, file_row: dict) -> dict:
    """Format an in-memory `Generation` into the `inputs.spec_books` book summary dict."""
    dumped = gen.model_dump(mode="json") if hasattr(gen, "model_dump") else dict(gen)
    pages_of_block = {
        b["id"]: (b.get("citations") or [{}])[0].get("page_ordinal") for b in dumped.get("blocks") or []
    }
    boxes_of_block = {
        b["id"]: ((b.get("citations") or [{}])[0].get("bbox") or {}).get("coordinates")
        for b in dumped.get("blocks") or []
    }
    sections = []
    for s in dumped.get("sections") or []:
        ordinals = [pages_of_block[b] for b in s.get("block_ids") or [] if pages_of_block.get(b)]
        sections.append({
            "section_id": s["id"],
            "number": s.get("number"),
            "title": str(s.get("title") or "")[:160],
            "boundary_status": s.get("boundary_status"),
            "blocks": len(s.get("block_ids") or []),
            "first_page": min(ordinals) if ordinals else None,
            "last_page": max(ordinals) if ordinals else None,
        })
    clauses = [
        {
            "id": c["id"],
            "section_id": c.get("section_id"),
            "text": str(c.get("text_raw") or "")[:1200],
            "path": list(c.get("path") or []),
            "page": pages_of_block.get((c.get("block_ids") or [None])[0]),
            "parent": c.get("parent_id"),
            "bbox": boxes_of_block.get((c.get("block_ids") or [None])[0]),
            "references": [
                {
                    "kind": r.get("kind"),
                    "identifier": r.get("identifier"),
                    "targets": list(r.get("target_section_ids") or []),
                }
                for r in c.get("references") or []
            ],
        }
        for c in dumped.get("clauses") or []
    ]
    cov = gen.coverage_summary() if hasattr(gen, "coverage_summary") else {"source_read_complete": True}
    return {
        "source_sha256": dumped["source_sha256"],
        "name": file_row.get("name"),
        "revision": file_row.get("rev", 1),
        "generation_id": dumped["id"],
        "sections": sections,
        "clauses": clauses,
        "source_read_complete": bool(cov.get("source_read_complete", True)),
    }


def _build_project_record(
    project_dir: Path,
    *,
    graph: dict,
    pages_by_sheet: dict[str, dict],
    sheet_index_by_sheet: dict[str, dict],
    scale_reads_map: dict[str, dict],
    sha_by_sheet: dict[str, str],
    legend_entries_list: list[dict],
    doors_by_sheet: dict[str, dict],
    plans_info_data: dict,
    text_cov_by_sheet: dict[str, dict],
    extra_spec_books: list[dict] | None = None,
    payload: dict | None = None,
    trigger: str = "read:plans",
    drawing_index_entries: list[dict] | None = None,
) -> dict:
    """Compose a full `opentakeoff.project_record.v1` record across plans, specs, and canvas."""
    from project_record import (
        abbreviations,
        classify,
        details,
        inputs as rec_inputs,
        inventory,
        plans,
        schema,
        sheets as sheetmeta,
        specs as rec_specs,
        storage as rec_storage,
        wall_types,
    )
    from reading import source_links

    project_dir = Path(project_dir)
    project_meta = rec_inputs.project(project_dir)
    payload = dict(payload or {})

    canvas_doc = (
        payload["canvas"]
        if isinstance(payload.get("canvas"), dict)
        else rec_inputs.canvas(project_dir)[0]
    )
    sched_review = (
        payload["schedule_review"]
        if isinstance(payload.get("schedule_review"), dict)
        else rec_inputs.schedule_review(project_dir)
    )
    if isinstance(payload.get("corrections"), dict):
        corrections_rows = [
            r for r in (payload["corrections"].get("corrections") or []) if isinstance(r, dict)
        ]
    elif isinstance(payload.get("corrections"), list):
        corrections_rows = [r for r in payload["corrections"] if isinstance(r, dict)]
    else:
        corrections_rows = rec_storage.corrections(project_dir)

    part = plans.Part()
    unresolved: list[dict] = []
    conflicts: list[dict] = []
    resolved_items: list[dict] = []

    canvas_scales = canvas_doc.get("scales") if isinstance(canvas_doc.get("scales"), dict) else {}
    superseded_files = {
        str(r.get("name")): str(r.get("superseded_by"))
        for r in (project_meta.get("source_files") or [])
        if isinstance(r, dict) and r.get("name") and r.get("superseded_by")
    }

    # ── 1. Sheets ──
    discipline_by_sheet: dict[str, str] = {}
    by_number: dict[str, list[str]] = defaultdict(list)

    for skey, page_dict in pages_by_sheet.items():
        sidx = sheet_index_by_sheet.get(skey) or {}
        p_1based = int(page_dict.get("page") or 1)
        sha = sha_by_sheet.get(skey) or ""
        fname = skey.split("#", 1)[0]
        sheet_no = str(sidx.get("sheet_no") or page_dict.get("sheet_no") or "").strip()
        title = str(sidx.get("title") or "").strip()
        parsed = sheetmeta.parse_number(sheet_no) if sheet_no else {}
        v_titles = sheetmeta.view_titles(page_dict)
        s_type = sheetmeta.sheet_type(parsed.get("sheet_type") or "", title, *v_titles)
        lvls = sheetmeta.levels(title, *v_titles)
        scale_read = (scale_reads_map.get(f"{sha}:{p_1based - 1}") or scale_reads_map.get(f"{sha}:{p_1based}")) if sha else None
        if not scale_read and isinstance(page_dict.get("scale"), dict) and page_dict["scale"].get("label"):
            import scale_labels
            lbl = page_dict["scale"]["label"]
            scale_read = {
                "label": lbl,
                "source": "plan",
                "ft_per_pt": scale_labels.NOTE_SCALES.get(lbl),
                "upp": scale_labels.label_upp(lbl),
                "printed": True,
                "verified": False,
            }
        c_scale = canvas_scales.get(skey) or canvas_scales.get(f"{fname}#{p_1based}")
        disc = parsed.get("discipline") or inventory.discipline_of_words(title) or ""
        discipline_by_sheet[skey] = disc
        if sheet_no:
            by_number[_canonical(sheet_no)].append(skey)

        facts: dict[str, Any] = {
            "number": sheet_no,
            "title": title,
            "view_titles": v_titles,
            "designator": parsed.get("designator") or "",
            "discipline": disc,
            "disciplines": [disc] if disc else [],
            "sheet_type_digit": parsed.get("sheet_type_digit") or "",
            "sheet_type": s_type,
            "levels": lvls,
            "level": lvls[0] if len(lvls) == 1 else "",
            "building": "",
            "page_pt": [float(page_dict.get("w") or 612.0), float(page_dict.get("h") or 792.0)],
            "px_per_pt": 2.0,
            "has_text": bool(page_dict.get("has_text")),
            "scale": scale_read,
            "canvas_scale": c_scale if isinstance(c_scale, dict) else None,
            "aliases": [sheet_no] if sheet_no else [],
            "plan_types": [],
        }
        if fname in superseded_files:
            facts["superseded_by"] = superseded_files[fname]

        srcs = []
        if page_dict.get("sheet_no_bbox") and sheet_no:
            srcs.append(schema.source(skey, page_dict["sheet_no_bbox"], sheet_no, "title_block_number"))
        label_str = " — ".join(x for x in (sheet_no, title) if x) or skey
        part.entity("sheet", skey, label_str, sheet_ids=(skey,), facts=facts, sources=srcs)

    info = {
        "discipline": discipline_by_sheet,
        "pages": pages_by_sheet,
        "by_number": by_number,
        "drawing_index_entries": drawing_index_entries or [],
        "rotated_tags": {},
    }
    try:
        inv_block = inventory.build(part, pages_by_sheet, info)
    except Exception:  # noqa: BLE001
        inv_block = {"disciplines": {}, "plan_types": {}, "unnumbered": [], "index": {}, "sheets_total": len(pages_by_sheet)}

    for skey in pages_by_sheet:
        se = part.entities.get(f"sheet:{skey}")
        if not se:
            continue
        sf = se["facts"]
        if sf.get("discipline"):
            discipline_by_sheet[skey] = sf["discipline"]
        elif (sf.get("resolved") or {}).get("discipline"):
            discipline_by_sheet[skey] = sf["resolved"]["discipline"]
        res_no = (sf.get("resolved") or {}).get("number")
        if res_no and skey not in by_number[_canonical(res_no)]:
            by_number[_canonical(res_no)].append(skey)
        if sf.get("sheet_type") == "plans" and not sf.get("scale") and not sf.get("canvas_scale") and not sf.get("superseded_by"):
            unresolved.append(
                schema.new_unresolved(
                    "sheet_without_scale",
                    se["id"],
                    "Plan sheet has no printed or confirmed scale.",
                    suggested_action="Confirm the sheet scale on the canvas.",
                )
            )

    # ── 2. Schedules & Rows ──
    review_edits = sched_review.get("edits") if isinstance(sched_review.get("edits"), dict) else {}
    tables_meta = {"by_src": {}, "row_by_src": {}, "row_owner": {}}
    defined_code_keys: set[str] = set()
    known_prefixes: set[str] = set()
    pending_spec_citations: list[tuple[str, str, str, list | None]] = []

    for tbl in graph.get("tables") or []:
        t_sheet = _norm_key(tbl.get("sheet") or "")
        t_title = _table_title_str(tbl)
        headers = [str(h) for h in (tbl.get("headers") or tbl.get("columns") or [])]
        rows_in = tbl.get("rows") or []
        row_keys = [str(r.get("key") or "") for r in rows_in]
        rec_kind = classify.classify_schedule(
            t_title,
            headers,
            row_keys,
            graph_kind=str(tbl.get("kind") or ""),
            schedule_type=str(tbl.get("schedule_type") or ""),
        )
        if rec_kind in ("title_block", "non_schedule"):
            continue
        tid = "t" + schema.digest([t_sheet, t_title, tbl.get("region"), headers], 12)
        sheet_ent = part.entities.get(f"sheet:{t_sheet}") or {}
        sheet_no_lbl = ((sheet_ent.get("facts") or {}).get("resolved") or {}).get("number") or (
            (sheet_ent.get("facts") or {}).get("number") or t_sheet
        )
        sched_label = f"{t_title} ({sheet_no_lbl})" if t_title else f"Schedule ({sheet_no_lbl})"
        t_bbox = (tbl.get("title") or {}).get("bbox") if isinstance(tbl.get("title"), dict) else tbl.get("region")
        row_ids: list[str] = []
        sched_ent = part.entity(
            "schedule",
            tid,
            sched_label,
            sheet_ids=(t_sheet,),
            facts={
                "title": t_title,
                "kind": rec_kind,
                "graph_kind": str(tbl.get("kind") or ""),
                "schedule_type": str(tbl.get("schedule_type") or rec_kind),
                "family": classify.KIND_FAMILY.get(rec_kind, ""),
                "other_family": "",
                "sheet": t_sheet,
                "sheet_number": sheet_no_lbl,
                "headers": headers,
                "rows": 0,
                "row_ids": row_ids,
                "low_confidence": False,
            },
            sources=[schema.source(t_sheet, tbl.get("region") or t_bbox, t_title or sched_label, "schedule")],
        )
        if f"sheet:{t_sheet}" in part.entities:
            part.link(
                sched_ent["id"],
                f"sheet:{t_sheet}",
                "shown_on",
                "same_sheet_position",
                1.0,
                schema.link_source(t_sheet, tbl.get("region") or t_bbox, t_title),
            )

        defines_what = classify.DEFINES.get(rec_kind)
        for idx_r, row in enumerate(rows_in):
            rkey = str(row.get("key") or "").strip()
            r_sheet = _norm_key(row.get("sheet") or t_sheet)
            cells_raw = row.get("cells") or {}
            cells_str: dict[str, str] = {}
            cell_bbox: dict[str, list] = {}
            for col, cell in cells_raw.items():
                if isinstance(cell, dict):
                    cells_str[str(col)] = str(cell.get("text") or "").strip()
                    if isinstance(cell.get("bbox"), list) and len(cell["bbox"]) == 4:
                        cell_bbox[str(col)] = cell["bbox"]
                elif cell is not None:
                    cells_str[str(col)] = str(cell).strip()

            if plans.label_row(rkey, cells_str):
                continue

            rkey_canon = _canonical(rkey) or schema.digest([rkey, idx_r], 8)
            row_key_id = f"{tid}:{rkey_canon}"
            if f"row:{row_key_id}" in part.entities:
                row_key_id = f"{tid}:{rkey_canon}_{idx_r}"

            # Apply any schedule_review cell overrides if keyed by row id or (sheet, title, key).
            rev_hit = review_edits.get(f"row:{row_key_id}") or review_edits.get(f"{t_sheet}::{t_title}::{rkey}")
            cells_printed: dict[str, str] = {}
            if isinstance(rev_hit, dict) and isinstance(rev_hit.get("cells"), dict):
                for ck, cv in rev_hit["cells"].items():
                    if ck in cells_str and cells_str[ck] != str(cv):
                        cells_printed[ck] = cells_str[ck]
                    cells_str[ck] = str(cv)

            r_union = plans._union(list(cell_bbox.values()))
            row_facts: dict[str, Any] = {
                "key": rkey,
                "schedule": sched_ent["id"],
                "table_title": t_title,
                "sheet": r_sheet,
                "cells": cells_str,
                "cell_bbox": cell_bbox,
            }
            if cells_printed:
                row_facts["cells_printed"] = cells_printed
            if isinstance(rev_hit, dict) and rev_hit.get("excluded"):
                row_facts["excluded"] = rev_hit["excluded"]

            row_ent = part.entity(
                "row",
                row_key_id,
                f"{rkey} — {t_title}" if t_title else rkey,
                sheet_ids=(r_sheet,),
                facts=row_facts,
                sources=[schema.source(r_sheet, r_union, rkey, "schedule_row")],
            )
            row_ids.append(row_ent["id"])

            # Collect any printed spec section citations inside cells.
            for col_name, ctext in cells_str.items():
                for sc in source_links.spec_citations(ctext, column=col_name):
                    pending_spec_citations.append((row_ent["id"], sc["number"], r_sheet, cell_bbox.get(col_name) or r_union))

            if not rkey or not _canonical(rkey) or rec_kind in classify.NON_DEFINING:
                continue

            ckey = _canonical(rkey)
            if defines_what == "room":
                rm_name = ""
                for col_name, ctext in cells_str.items():
                    if re.search(r"\b(?:NAME|ROOM\s+NAME|SPACE|DESCRIPTION)\b", col_name, re.I) and _canonical(ctext) != ckey:
                        rm_name = ctext.strip()
                        break
                rm_label = f"{rkey} {rm_name}".strip() if rm_name else rkey
                rm_ent = part.entity(
                    "room",
                    ckey,
                    rm_label,
                    sheet_ids=(r_sheet,),
                    facts={
                        "number": rkey,
                        "name": rm_name,
                        "names": {rm_name.upper(): 1} if rm_name else {},
                        "aliases": [],
                        "corroboration": ["schedule"],
                        "occurrences_total": 1,
                    },
                    sources=[schema.source(r_sheet, r_union, rm_label, "schedule_row")],
                )
                if rm_name and not rm_ent["facts"].get("name"):
                    rm_ent["facts"]["name"] = rm_name
                    rm_ent["label"] = rm_label
                part.link(rm_ent["id"], row_ent["id"], "defined_by", "exact_key", 1.0, schema.link_source(r_sheet, r_union, rkey))
                tables_meta["row_owner"][row_ent["id"]] = rm_ent["id"]

                # Link room finish codes from FLOOR / BASE / WALL / CEILING / PAINT columns.
                for col_name, ctext in cells_str.items():
                    if not re.search(r"\b(?:FLOOR|BASE|WALL|NORTH|SOUTH|EAST|WEST|CEILING|CLG|PAINT|FINISH)\b", col_name, re.I):
                        continue
                    for tok in re.split(r"[,;/\s]+", ctext.strip()):
                        tok_clean = tok.strip("()[] ")
                        tcanon = _canonical(tok_clean)
                        if not tok_clean or len(tcanon) < 2 or tok_clean.upper() in ("NONE", "EXIST", "EXISTING", "NIC", "N/A", "TBD", "OPEN", "EXP"):
                            continue
                        if not any(ch.isalpha() for ch in tcanon):
                            continue
                        fam = classify.family(tok_clean, "room_finish", col_name)
                        code_ent = part.entity(
                            "code",
                            tcanon,
                            tok_clean.upper(),
                            sheet_ids=(r_sheet,),
                            facts={"family": fam, "aliases": [], "plan_sheets": [], "room_finish_use": 0},
                            sources=[schema.source(r_sheet, cell_bbox.get(col_name) or r_union, tok_clean, "schedule_cell")],
                        )
                        code_ent["facts"]["room_finish_use"] = int(code_ent["facts"].get("room_finish_use") or 0) + 1
                        known_prefixes.add(classify.prefix(tcanon))
                        part.link(
                            code_ent["id"],
                            rm_ent["id"],
                            "located_in",
                            "printed_reference",
                            0.95,
                            schema.link_source(r_sheet, cell_bbox.get(col_name) or r_union, tok_clean),
                        )

            elif defines_what == "opening":
                op_ent = part.entity(
                    "opening",
                    ckey,
                    rkey,
                    sheet_ids=(r_sheet,),
                    facts={
                        "mark": rkey,
                        "type": rec_kind,
                        "aliases": [],
                        "plan_sheets": [],
                        "occurrences_total": 1,
                    },
                    sources=[schema.source(r_sheet, r_union, rkey, "schedule_row")],
                )
                part.link(op_ent["id"], row_ent["id"], "defined_by", "exact_key", 1.0, schema.link_source(r_sheet, r_union, rkey))
                tables_meta["row_owner"][row_ent["id"]] = op_ent["id"]
                hw_val = ""
                for col_name, ctext in cells_str.items():
                    if re.search(r"\b(?:HARDWARE|HDWR?|HW\s*SET|HW)\b", col_name, re.I) and ctext.strip():
                        hw_val = ctext.strip()
                        break
                if hw_val and _canonical(hw_val) not in ("", "NA", "NONE", "TBD", "EXIST", "EXISTING"):
                    hk = plans.hw_key(hw_val)
                    if hk:
                        hw_ent = part.entity(
                            "hardware_set",
                            hk,
                            f"Hardware Set {hk}",
                            sheet_ids=(r_sheet,),
                            facts={"set": hk, "printed": hw_val},
                            sources=[schema.source(r_sheet, r_union, hw_val, "door_schedule")],
                        )
                        part.link(op_ent["id"], hw_ent["id"], "hardware", "printed_reference", 0.95, schema.link_source(r_sheet, r_union, hw_val))
                elif rec_kind == "door":
                    unresolved.append(
                        schema.new_unresolved(
                            "opening_without_hardware_set",
                            op_ent["id"],
                            f"Door {rkey} has no hardware set in {t_title or 'the door schedule'}.",
                        )
                    )

            elif defines_what == "hardware_set":
                hk = plans.hw_key(rkey)
                if hk:
                    hw_ent = part.entity(
                        "hardware_set",
                        hk,
                        f"Hardware Set {hk}",
                        sheet_ids=(r_sheet,),
                        facts={"set": hk, "printed": rkey},
                        sources=[schema.source(r_sheet, r_union, rkey, "schedule_row")],
                    )
                    part.link(hw_ent["id"], row_ent["id"], "defined_by", "exact_key", 1.0, schema.link_source(r_sheet, r_union, rkey))
                    tables_meta["row_owner"][row_ent["id"]] = hw_ent["id"]

            elif defines_what == "note":
                n_ent = part.entity(
                    "note",
                    f"{r_sheet}:{ckey}",
                    f"Note {rkey} ({sheet_no_lbl})",
                    sheet_ids=(r_sheet,),
                    facts={"number": rkey, "key": rkey, "heading": t_title, "text": " ".join(cells_str.values()).strip()},
                    sources=[schema.source(r_sheet, r_union, rkey, "schedule_row")],
                )
                if f"sheet:{r_sheet}" in part.entities:
                    part.link(n_ent["id"], f"sheet:{r_sheet}", "shown_on", "same_sheet_position", 1.0, schema.link_source(r_sheet, r_union, rkey))
                tables_meta["row_owner"][row_ent["id"]] = n_ent["id"]

            elif defines_what == "code" and classify.row_key_is_code(rkey, rec_kind):
                fam = classify.family(rkey, rec_kind, t_title)
                code_ent = part.entity(
                    "code",
                    ckey,
                    rkey,
                    sheet_ids=(r_sheet,),
                    facts={"family": fam, "aliases": [], "plan_sheets": []},
                    sources=[schema.source(r_sheet, r_union, rkey, "schedule_row")],
                )
                defined_code_keys.add(ckey)
                known_prefixes.add(classify.prefix(ckey))
                part.link(code_ent["id"], row_ent["id"], "defined_by", "exact_key", 1.0, schema.link_source(r_sheet, r_union, rkey))
                tables_meta["row_owner"][row_ent["id"]] = code_ent["id"]

        sched_ent["facts"]["rows"] = len(row_ids)

    # ── 3. Rooms on Plan Sheets ──
    for rm in graph.get("rooms") or []:
        rm_sheet = _norm_key(rm.get("sheet") or "")
        rm_tag = str(rm.get("tag") or rm.get("number") or "").strip()
        rm_key = _canonical(rm_tag)
        if not rm_key or not rm_sheet:
            continue
        rm_name = str(rm.get("name") or "").strip()
        sheet_ent = part.entities.get(f"sheet:{rm_sheet}") or {}
        s_lvls = ((sheet_ent.get("facts") or {}).get("resolved") or {}).get("levels") or (
            (sheet_ent.get("facts") or {}).get("levels") or []
        )
        rm_label = f"{rm_tag} {rm_name}".strip() if rm_name else rm_tag
        rm_ent = part.entity(
            "room",
            rm_key,
            rm_label,
            sheet_ids=(rm_sheet,),
            facts={
                "number": rm_tag,
                "name": rm_name,
                "names": {rm_name.upper(): 1} if rm_name else {},
                "aliases": [],
                "corroboration": ["name"] if rm_name else ["tag"],
                "levels": list(s_lvls),
                "level": s_lvls[0] if len(s_lvls) == 1 else "",
            },
        )
        if rm_name and not rm_ent["facts"].get("name"):
            rm_ent["facts"]["name"] = rm_name
            rm_ent["label"] = rm_label
        if s_lvls and not rm_ent["facts"].get("levels"):
            rm_ent["facts"]["levels"] = list(s_lvls)
            rm_ent["facts"]["level"] = s_lvls[0] if len(s_lvls) == 1 else ""
        if "schedule" in (rm_ent["facts"].get("corroboration") or []) and rm_name:
            rm_ent["facts"]["corroboration"] = ["name+schedule"]
        schema.add_source(rm_ent, schema.source(rm_sheet, rm.get("bbox"), rm_label, "drawn_tag"))
        if f"sheet:{rm_sheet}" in part.entities:
            part.link(rm_ent["id"], f"sheet:{rm_sheet}", "shown_on", "exact_key", 1.0, schema.link_source(rm_sheet, rm.get("bbox"), rm_tag))

    # ── 4. Drawn Tags on Plan Sheets ──
    all_tags = list(graph.get("tags") or []) + list(graph.get("unmatched_tags") or [])
    room_keys = {e["key"] for e in part.entities.values() if e["kind"] == "room"}
    sheet_no_keys = set(by_number.keys())
    seen_tag_occ: set[tuple[str, str, tuple]] = set()

    for tg in all_tags:
        if tg.get("in_table") or tg.get("sheet_callout"):
            continue
        t_sheet = _norm_key(tg.get("sheet") or "")
        t_text = str(tg.get("text") or tg.get("tag") or "").strip()
        t_key = _canonical(t_text)
        bbox = tg.get("bbox")
        if not t_sheet or not t_key or not isinstance(bbox, list) or len(bbox) != 4:
            continue
        if bbox[0] > plans.TITLE_BLOCK_X or t_key in sheet_no_keys:
            continue
        b_sig = (t_sheet, t_key, tuple(round(float(x), 3) for x in bbox))
        if b_sig in seen_tag_occ:
            continue
        seen_tag_occ.add(b_sig)

        target_ent = part.entities.get(f"code:{t_key}") or part.entities.get(f"opening:{t_key}")
        if target_ent is not None:
            schema.add_source(target_ent, schema.source(t_sheet, bbox, t_text, "drawn_tag"))
            ps = target_ent["facts"].setdefault("plan_sheets", [])
            if t_sheet not in ps:
                ps.append(t_sheet)
            if f"sheet:{t_sheet}" in part.entities:
                part.link(target_ent["id"], f"sheet:{t_sheet}", "shown_on", "exact_key", 0.95, schema.link_source(t_sheet, bbox, t_text))
        elif t_key not in room_keys and classify.code_like(t_text, known_prefixes):
            code_ent = part.entity(
                "code",
                t_key,
                schema.printed(t_text),
                sheet_ids=(t_sheet,),
                facts={"family": classify.family(t_key), "aliases": [], "plan_sheets": [t_sheet]},
            )
            schema.add_source(code_ent, schema.source(t_sheet, bbox, t_text, "drawn_tag"))
            if f"sheet:{t_sheet}" in part.entities:
                part.link(code_ent["id"], f"sheet:{t_sheet}", "shown_on", "exact_key", 0.9, schema.link_source(t_sheet, bbox, t_text))

    # ── 5. Legends ──
    for idx_l, lg in enumerate(legend_entries_list):
        l_sheet = _norm_key(lg.get("sheet_id") or lg.get("sheet") or "")
        l_code = lg.get("code")
        l_desc = str(lg.get("description") or "").strip()
        l_title = str(lg.get("legend_title") or lg.get("legend") or "LEGEND")
        l_kind = str(lg.get("kind") or "symbol")
        l_key = f"{l_sheet}:{_canonical(l_code) if l_code else '~' + schema.digest([l_desc, idx_l], 8)}"
        sheet_ent = part.entities.get(f"sheet:{l_sheet}") or {}
        sno = ((sheet_ent.get("facts") or {}).get("resolved") or {}).get("number") or l_sheet
        lg_ent = part.entity(
            "legend",
            l_key,
            f"{l_code or l_desc[:32]} ({l_kind} legend, {sno})",
            sheet_ids=(l_sheet,),
            facts={
                "kind": l_kind,
                "code": l_code,
                "description": l_desc,
                "family": classify.legend_family(l_title, l_kind),
                "legend_title": l_title,
                "swatch": {"bbox_norm": lg.get("swatch_bbox_norm"), "signature": lg.get("signature")},
            },
            sources=[schema.source(l_sheet, lg.get("text_bbox_norm") or lg.get("swatch_bbox_norm"), l_code or l_desc, "legend")],
        )
        if f"sheet:{l_sheet}" in part.entities:
            part.link(lg_ent["id"], f"sheet:{l_sheet}", "shown_on", "same_sheet_position", 1.0, schema.link_source(l_sheet, lg.get("swatch_bbox_norm"), l_title))
        if l_code and _canonical(l_code):
            ckey = _canonical(l_code)
            code_ent = part.entities.get(f"code:{ckey}")
            if code_ent is None and not plans.legend_code_issue(l_code, l_desc):
                code_ent = part.entity(
                    "code",
                    ckey,
                    l_code,
                    sheet_ids=(l_sheet,),
                    facts={"family": classify.legend_family(l_title, l_kind) or classify.family(ckey), "aliases": [], "plan_sheets": []},
                )
                defined_code_keys.add(ckey)
            if code_ent is not None:
                part.link(code_ent["id"], lg_ent["id"], "defined_by", "exact_key", 0.9, schema.link_source(l_sheet, lg.get("text_bbox_norm"), l_code))

    # ── 6. Placed Doors ──
    total_placed_doors = 0
    for d_sheet, dread in doors_by_sheet.items():
        s_norm = _norm_key(d_sheet)
        for d_idx, door in enumerate(dread.get("doors") or []):
            total_placed_doors += 1
            leaves = door.get("leaves") or [{}]
            tag = door.get("tag")
            width_in = sum(int(lf.get("width_in") or 36) for lf in leaves)
            dp_ent = part.entity(
                "door_placed",
                f"{s_norm}:{d_idx}",
                f"Door {tag or d_idx + 1} on {s_norm}",
                sheet_ids=(s_norm,),
                facts={
                    "sheet": s_norm,
                    "kind": door.get("kind") or "single",
                    "tag": tag,
                    "width_in": width_in,
                    "leaves": len(leaves),
                    "hand": "pair" if len(leaves) == 2 else leaves[0].get("hand"),
                    "box_norm": door.get("box_norm"),
                    "counted": True,
                },
                sources=[schema.source(s_norm, door.get("box_norm"), tag or "door", "door_reader")],
            )
            if f"sheet:{s_norm}" in part.entities:
                part.link(dp_ent["id"], f"sheet:{s_norm}", "shown_on", "same_sheet_position", 1.0, schema.link_source(s_norm, door.get("box_norm"), tag or "door"))
            if tag and f"opening:{_canonical(tag)}" in part.entities:
                op_ent = part.entities[f"opening:{_canonical(tag)}"]
                part.link(dp_ent["id"], op_ent["id"], "defined_by", "exact_key", 0.9, schema.link_source(s_norm, door.get("box_norm"), tag))
                if f"sheet:{s_norm}" in part.entities:
                    part.link(op_ent["id"], f"sheet:{s_norm}", "shown_on", "exact_key", 0.9, schema.link_source(s_norm, door.get("box_norm"), tag))

    # ── 7. Sheet Callouts & Numbered Notes & Optional Helpers ──
    try:
        plans._callouts(part, graph, info)
    except Exception:  # noqa: BLE001
        pass

    for slot in part.pending.get("callouts_missing") or []:
        if slot.get("host") in part.entities:
            unresolved.append(
                schema.new_unresolved(
                    "callout_target_missing",
                    slot["host"],
                    f"Callout references sheet {slot.get('target')}, which is not in the loaded set.",
                    candidates=slot.get("candidates") or (),
                    discriminator=str(slot.get("target") or ""),
                )
            )

    # General / keyed notes printed as numbered lists on sheets.
    for skey, page_dict in pages_by_sheet.items():
        sheet_ent = part.entities.get(f"sheet:{skey}") or {}
        sno = ((sheet_ent.get("facts") or {}).get("resolved") or {}).get("number") or skey
        cur_heading = ""
        items_p = page_dict.get("items") or []
        for ln in page_dict.get("lines") or []:
            ltxt = str(ln[0] if isinstance(ln, (list, tuple)) and ln else "").strip()
            if not ltxt:
                continue
            boxes = [items_p[p[0]][1:5] for p in (ln[1] if len(ln) > 1 else []) if 0 <= p[0] < len(items_p)]
            lbox = plans._union(boxes)
            if _NOTE_HEADING_RE.match(ltxt):
                cur_heading = ltxt
                continue
            nm = _NUMBERED_NOTE_RE.match(ltxt)
            if nm and cur_heading:
                nkey = nm.group(1).upper()
                note_eid = f"{skey}:{nkey}"
                if f"note:{note_eid}" not in part.entities:
                    nent = part.entity(
                        "note",
                        note_eid,
                        f"Note {nkey} ({sno})",
                        sheet_ids=(skey,),
                        facts={"number": nkey, "key": nkey, "heading": cur_heading, "text": ltxt},
                        sources=[schema.source(skey, lbox, ltxt, "sheet_note")],
                    )
                    if f"sheet:{skey}" in part.entities:
                        part.link(nent["id"], f"sheet:{skey}", "shown_on", "same_sheet_position", 1.0, schema.link_source(skey, lbox, ltxt[:120]))
            for sc in source_links.spec_citations(ltxt):
                if f"sheet:{skey}" in part.entities:
                    pending_spec_citations.append((f"sheet:{skey}", sc["number"], skey, lbox))

    # Optional enrichment from existing public project_record helpers.
    try:
        wall_types.build(part, pages_by_sheet, info)
    except Exception:  # noqa: BLE001
        pass
    try:
        details.build_part(part, info, graph, tables_meta)
    except Exception:  # noqa: BLE001
        pass
    for skey, page_dict in pages_by_sheet.items():
        try:
            for ab in abbreviations.read_page(page_dict) or []:
                akey = _canonical(ab.get("abbr"))
                if akey:
                    aent = part.entity(
                        "abbreviation",
                        akey,
                        f"{ab['abbr']} = {ab['expansion']}",
                        sheet_ids=(skey,),
                        facts={
                            "abbr": ab["abbr"],
                            "expansion": ab["expansion"],
                            "definitions": [{"expansion": ab["expansion"], "sheet": skey, "form": ab.get("form", "list")}],
                            "printed": True,
                        },
                    )
                    if f"sheet:{skey}" in part.entities:
                        part.link(aent["id"], f"sheet:{skey}", "shown_on", "same_sheet_position", 1.0)
        except Exception:  # noqa: BLE001
            pass

    # Check undefined codes for near_key vs code_without_row.
    for eid, ent in list(part.entities.items()):
        if ent["kind"] != "code":
            continue
        has_def = any(
            lk["from"] == eid and lk["rel"] == "defined_by"
            for lk in part.links.values()
        )
        if not has_def and ent["facts"].get("drawn_tags_total"):
            near = schema.near_keys(ent["key"], defined_code_keys)
            if near:
                unresolved.append(
                    schema.new_unresolved(
                        "near_key",
                        eid,
                        f"Drawn mark {ent['label']} is one letter away from {', '.join(near)}.",
                        candidates=[f"code:{k}" for k in near],
                    )
                )
            else:
                unresolved.append(
                    schema.new_unresolved(
                        "code_without_row",
                        eid,
                        f"Drawn mark {ent['label']} has no schedule row or legend definition.",
                    )
                )

    plans_entities = dict(part.entities)
    plans_links = dict(part.links)

    # ── 8. Specifications Part ──
    specs_part = plans.Part()
    disk_books, spec_pending, spec_status = rec_inputs.spec_books(project_dir, project_meta)
    books_by_sha = {b["source_sha256"]: b for b in disk_books}
    for eb in extra_spec_books or []:
        books_by_sha[eb["source_sha256"]] = eb
    books = list(books_by_sha.values())
    if books:
        spec_status = "read"

    clause_codes_found: list[dict] = []
    hw_sets_found: dict[str, list[str]] = {}
    for book in books:
        clauses_by_sec: dict[str, list[dict]] = defaultdict(list)
        for cl in book.get("clauses") or []:
            if cl.get("section_id"):
                clauses_by_sec[cl["section_id"]].append(cl)
        for sec in book.get("sections") or []:
            sec_num = str(sec.get("number") or sec.get("title") or sec["section_id"]).strip()
            sec_title = str(sec.get("title") or "").strip()
            sec_clauses = clauses_by_sec.get(sec["section_id"], [])

            outline_map: dict[str, list[str]] = {}
            products: list[dict] = []
            codes_in_sec: set[str] = set()
            for cl in sec_clauses:
                path = cl.get("path") or []
                if path and str(path[0]).startswith("PART "):
                    part_name = str(path[0])
                    arts = outline_map.setdefault(part_name, [])
                    if len(path) >= 2 and re.match(r"^\d+\.\d+$", str(path[1])):
                        first_ln = cl["text"].splitlines()[0].strip()
                        if first_ln.startswith(str(path[1])) and first_ln not in arts:
                            arts.append(first_ln[:120])
                for c_tok in rec_specs.codes_in(cl.get("text") or ""):
                    codes_in_sec.add(c_tok)
                pm = rec_specs._PRODUCT.search(cl.get("text") or "")
                if pm and len(products) < rec_specs.MAX_PRODUCTS:
                    prod_txt = pm.group(1).strip()
                    is_bod = "BASIS" in pm.group(0).upper()
                    cl_page = int(cl.get("page") or sec.get("first_page") or 1)
                    cl_sheet = _sheet_key(str(book.get("name") or "Specifications.pdf"), cl_page)
                    cl_codes = rec_specs.codes_in(cl.get("text") or "")
                    products.append({
                        "text": prod_txt[:200],
                        "name": prod_txt[:160],
                        "product": prod_txt[:160],
                        "role": "basis_of_design" if is_bod else "named",
                        "basis_of_design": is_bod,
                        "codes": cl_codes,
                        "code": cl_codes[0] if len(cl_codes) == 1 else None,
                        "clause_id": cl.get("id") or "",
                        "path": list(cl.get("path") or []),
                        "page": cl.get("page"),
                        "source": schema.source(cl_sheet, cl.get("bbox"), str(cl.get("text") or "")[:160], "spec_book"),
                    })
                if sec_num.startswith("08 71"):
                    for hm in rec_specs._HW_SET.finditer(cl.get("text") or ""):
                        hk = plans.hw_key(hm.group(1))
                        if hk:
                            hw_sets_found.setdefault(hk, []).append(sec_num)

            outline = [{"part": k, "title": "", "articles": v} for k, v in outline_map.items()]
            label_sec = (
                f"{sec_num} {sec_title}".strip()
                if sec_title and sec_title != sec_num
                else sec_num
            )
            first_pg = sec.get("first_page") or 1
            book_name = str(book.get("name") or "Specifications.pdf")
            spec_sheet_ref = _sheet_key(book_name, int(first_pg))
            first_bbox = sec_clauses[0].get("bbox") if sec_clauses else None
            sp_ent = specs_part.entity(
                "spec",
                sec_num,
                label_sec,
                facts={
                    "number": sec_num,
                    "title": sec_title,
                    "source": rec_specs.SOURCE_BOOK,
                    "books": [book_name],
                    "section_ids": [sec["section_id"]],
                    "clause_count": len(sec_clauses),
                    "outline": outline,
                    "products": products,
                    "codes_printed": sorted(codes_in_sec),
                    "closed": True,
                },
                sources=[schema.source(spec_sheet_ref, first_bbox, label_sec, "spec_book")],
            )
            for c_tok in sorted(codes_in_sec):
                clause_codes_found.append({"code": c_tok, "section": sec_num})
                c_ent = plans_entities.get(f"code:{c_tok}")
                if c_ent is not None and classify.spec_fits((c_ent.get("facts") or {}).get("family", ""), sec_num):
                    specs_part.link(
                        c_ent["id"],
                        sp_ent["id"],
                        "specified_in",
                        "printed_reference",
                        0.9,
                        schema.link_source(spec_sheet_ref, first_bbox, f"{c_tok} in {sec_num}"),
                    )

    for hk, sec_nums in hw_sets_found.items():
        if f"hardware_set:{hk}" in plans_entities:
            for snum in set(sec_nums):
                if f"spec:{snum}" in specs_part.entities:
                    specs_part.link(f"hardware_set:{hk}", f"spec:{snum}", "specified_in", "printed_reference", 0.95)

    for src_eid, cited_num, c_sheet, c_bbox in pending_spec_citations:
        if f"spec:{cited_num}" in specs_part.entities:
            owner_eid = tables_meta["row_owner"].get(src_eid) or src_eid
            specs_part.link(
                owner_eid,
                f"spec:{cited_num}",
                "specified_in",
                "printed_reference",
                0.95,
                schema.link_source(c_sheet, c_bbox, cited_num),
            )

    # ── 9. Canvas Part ──
    canvas_part = plans.Part()
    conditions_in = [c for c in (canvas_doc.get("conditions") or []) if isinstance(c, dict) and c.get("id")]
    shapes_in = [s for s in (canvas_doc.get("shapes") or []) if isinstance(s, dict) and s.get("condition_id")]

    for cond in conditions_in:
        cid = str(cond["id"])
        tag = str(cond.get("finish_tag") or cond.get("name") or cond.get("code") or cid).strip()
        cond_ent = canvas_part.entity(
            "condition",
            cid,
            tag,
            facts={
                "code": tag,
                "finish_source": cond.get("finish_source"),
                "flooring_type": str(cond.get("flooring_type") or ""),
                "trade": str(cond.get("trade") or ""),
                "unit": str(cond.get("unit") or ""),
                "work_package": str(cond.get("work_package") or ""),
            },
        )
        tcanon = _canonical(tag)
        if tcanon:
            target_code = plans_entities.get(f"code:{tcanon}") or plans_entities.get(f"opening:{tcanon}")
            if target_code is not None:
                canvas_part.link(cond_ent["id"], target_code["id"], "for_code", "exact_key", 1.0)

    by_cond_sheet: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for shp in shapes_in:
        cid = str(shp["condition_id"])
        sid = _norm_key(shp.get("sheet_id") or "")
        if cid and sid:
            by_cond_sheet[(cid, sid)].append(shp)

    for (cid, sid), grp in by_cond_sheet.items():
        if f"condition:{cid}" not in canvas_part.entities:
            canvas_part.entity("condition", cid, cid, facts={"code": cid, "trade": "", "unit": ""})
        comp0 = grp[0].get("computed") if isinstance(grp[0].get("computed"), dict) else {}
        if "area_sf" in comp0:
            unit = "sf"
            val = sum(float((g.get("computed") or {}).get("area_sf") or 0.0) for g in grp)
        elif "length_lf" in comp0 or "perimeter_lf" in comp0:
            unit = "lf"
            val = sum(
                float((g.get("computed") or {}).get("length_lf") or (g.get("computed") or {}).get("perimeter_lf") or 0.0)
                for g in grp
            )
        else:
            unit = "ea"
            val = float(len(grp))
        status_q = "accepted" if all(g.get("status") != "pencil" and not g.get("proposed") for g in grp) else "pencil"
        q_key = f"{cid}:{sid}"
        q_ent = canvas_part.entity(
            "quantity",
            q_key,
            f"{cid} on {sid}",
            sheet_ids=(sid,),
            facts={
                "condition": f"condition:{cid}",
                "shape_ids": [str(g.get("id") or "") for g in grp if g.get("id")],
                "shapes": len(grp),
                "status": status_q,
                "unit": unit,
                "value": round(val, 2),
            },
            sources=[schema.source(sid, None, f"{round(val, 2)} {unit}", "takeoff")],
        )
        canvas_part.link(
            f"condition:{cid}",
            q_ent["id"],
            "measured_as",
            "takeoff",
            1.0,
            schema.link_source(sid, None, f"{round(val, 2)} {unit}"),
        )
        if f"sheet:{sid}" in plans_entities:
            canvas_part.link(q_ent["id"], f"sheet:{sid}", "shown_on", "takeoff", 1.0, schema.link_source(sid, None, f"{round(val, 2)} {unit}"))

    # ── 10. Merge All Entities & Links, Replay User Corrections, Wire Entity Link Lists ──
    all_entities: dict[str, dict] = {
        **plans_entities,
        **specs_part.entities,
        **canvas_part.entities,
    }
    all_links: dict[str, dict] = {
        **plans_links,
        **specs_part.links,
        **canvas_part.links,
    }

    _FIELD_REL = {
        "defined_by": "defined_by",
        "hardware": "hardware",
        "specified_in": "specified_in",
        "references": "references",
        "code": "for_code",
        "for_code": "for_code",
        "finish": "located_in",
        "located_in": "located_in",
        "shown_on": "shown_on",
        "condition": "measured_as",
    }
    applied_corrections = 0
    for cor in corrections_rows:
        raw_eid = str(cor.get("entity_id") or "")
        ent = all_entities.get(raw_eid) or all_entities.get(schema.norm_entity_id(raw_eid))
        if ent is None:
            continue
        field = str(cor.get("field") or "").strip()
        val = cor.get("value")
        if not field:
            continue
        applied_corrections += 1
        if isinstance(val, str) and (val in all_entities or schema.norm_entity_id(val) in all_entities):
            target_id = val if val in all_entities else schema.norm_entity_id(val)
            rel = _FIELD_REL.get(field, "references")
            lk = schema.new_link(ent["id"], target_id, rel, "person", 1.0, schema.link_source("", None, f"person:{field}"))
            all_links[lk["id"]] = lk
        ent["facts"][field] = val

        res_meta = {"value": val, "by": cor.get("user") or "user", "at": cor.get("at") or time.time()}
        want_res = str(cor.get("resolves") or "")
        still_open: list[dict] = []
        for u in unresolved:
            if (want_res and u["id"] == want_res) or (not want_res and u["entity_id"] == ent["id"]):
                resolved_items.append({**u, "resolution": res_meta})
            else:
                still_open.append(u)
        unresolved = still_open
        for c in conflicts:
            if (want_res and c["id"] == want_res) or (c["about"] == ent["id"] and c["field"] == field):
                c["status"] = "resolved"
                c["resolution"] = res_meta

    for ent in all_entities.values():
        ent["links"] = []
    for lid, lk in list(all_links.items()):
        frm, to = lk["from"], lk["to"]
        if frm not in all_entities or to not in all_entities:
            all_links.pop(lid, None)
            continue
        if lid not in all_entities[frm]["links"]:
            all_entities[frm]["links"].append(lid)
        if lid not in all_entities[to]["links"]:
            all_entities[to]["links"].append(lid)

    scanned_sheets = sorted(k for k, v in text_cov_by_sheet.items() if v.get("scanned"))
    ent_counts = dict(Counter(e["kind"] for e in all_entities.values()))
    rel_counts = dict(Counter(l["rel"] for l in all_links.values()))
    method_counts = dict(Counter(l["method"] for l in all_links.values()))

    plans_part_doc = {
        "entities": {k: all_entities[k] for k in plans_entities if k in all_entities},
        "links": {k: all_links[k] for k in plans_links if k in all_links},
        "pending": {"spec_refs": [], "occurrences": [], "callouts_missing": [], "room_positions": []},
        "status": {
            "graph": "read",
            "source_links": "read" if graph.get("source_links") else "none",
            "pages": f"read ({len(pages_by_sheet)} pages)",
            "scale_reads": "read",
            "text_coverage": f"read ({len(text_cov_by_sheet)} sheets measured, {len(scanned_sheets)} scanned)",
            "legends": "read",
            "inventory": f"read ({len(pages_by_sheet)} sheets)",
            "doors_placed": f"read ({total_placed_doors} doors drawn)",
            "title_block": "read",
        },
        "project": plans_info_data,
        "sheet_issues": [],
        "facts": {"facts": [], "conflicts": [], "coverage": {}, "printed_marks": [], "sheets_with_issue": []},
        "inventory": inv_block,
        "text_coverage": {
            "scanned": scanned_sheets,
            "measured": len(text_cov_by_sheet),
            "unmeasured": max(0, len(pages_by_sheet) - len(text_cov_by_sheet)),
            "status": {},
            "ms": 0,
        },
        "door_elevations": {},
        "sheet_specs": {"sections": [], "clauses": [], "sheets": [], "spec_note_sheets": [], "drawing_products": [], "drawing_codes": [], "sha_by_name": {}},
        "report": {"dropped_edges_by_rule": {}, "dropped_targets_by_rule": {}, "skipped": {}, "kept_edges": {}},
        "timings": {"total_ms": 0},
        "doors": {"reading": False, "waiting": False, "doors": total_placed_doors, "counted": total_placed_doors, "sheets_read": len(doors_by_sheet), "unread": 0, "status": "read", "ms": 0},
        "windows": {"reading": False, "waiting": False, "windows": 0, "counted": 0, "committed": 0, "unread": 0, "ms": 0},
    }
    specs_part_doc = {
        "entities": {k: all_entities[k] for k in specs_part.entities if k in all_entities},
        "links": {k: all_links[k] for k in specs_part.links if k in all_links},
        "status": {"specifications": spec_status},
        "index": {"books": books, "pending": spec_pending},
        "clause_codes": clause_codes_found,
        "hardware_sets": hw_sets_found,
        "timings": {"total_ms": 0},
        "generations": {b["source_sha256"]: b["generation_id"] for b in books if b.get("source_sha256")},
    }
    canvas_part_doc = {
        "entities": {k: all_entities[k] for k in canvas_part.entities if k in all_entities},
        "links": {k: all_links[k] for k in canvas_part.links if k in all_links},
        "status": {"canvas": "read" if (conditions_in or shapes_in) else "none"},
        "areas": [],
        "scales": canvas_scales,
        "rev": int(canvas_doc.get("rev") or 0),
        "timings": {"total_ms": 0},
    }

    return {
        "schema": rec_storage.SCHEMA,
        "key": {
            "sources": {
                "plan_sha256s": sorted(set(sha_by_sheet.values())),
                "spec_generation": specs_part_doc["generations"],
                "canvas_rev": canvas_part_doc["rev"],
            }
        },
        "state": "ready",
        "built_at": time.time(),
        "trigger": trigger,
        "rebuilt_parts": ["plans", "specs", "canvas"],
        "parts": {
            "plans": plans_part_doc,
            "specs": specs_part_doc,
            "canvas": canvas_part_doc,
        },
        "project": plans_info_data,
        "entities": all_entities,
        "links": all_links,
        "conflicts": conflicts,
        "unresolved": unresolved,
        "resolved": resolved_items,
        "failures": {},
        "report": {
            "entities_by_kind": ent_counts,
            "links_by_rel": rel_counts,
            "links_by_method": method_counts,
            "corrections_applied": applied_corrections,
            "scanned_sheets": scanned_sheets,
        },
    }
_VISION_ORDINAL_HEADER_RE = re.compile(
    r"^\s*(?:NO\.?|#|ITEM|SR\.?\s*NO\.?|SL\.?\s*NO\.?|URUT|NOMOR\s*LEMBAR|NO\.?\s*LEMBAR|HAL(?:AMAN)?)\s*$",
    re.I,
)
_VISION_ORDINAL_VALUE_RE = re.compile(r"^\s*\d{1,4}\.?\s*$")
_VISION_SCHEDULE_HINT_RE = re.compile(
    r"\b(?:SCHEDULE|LEGEND|LEGENDA|DAFTAR|JADWAL|TABEL|REKAPITULASI|"
    r"DRAWING\s+(?:LIST|INDEX)|SHEET\s+(?:LIST|INDEX)|KOLOM|BALOK|PONDASI|PINTU|JENDELA|PANEL)\b",
    re.I,
)
_VISION_SECTION_ELEV_HINT_RE = re.compile(
    r"\b(?:SECTION|SECTIONS|POTONGAN|ELEVATION|ELEVATIONS|TAMPAK|BUILDING\s+SECTION)\b",
    re.I,
)
_VISION_SHEET_KIND_ALIASES: dict[str, str] = {
    "plan": "plan",
    "floor_plan": "plan",
    "floor-plan": "plan",
    "floor plan": "plan",
    "denah": "plan",
    "layout": "plan",
    "rcp": "plan",
    "roof_plan": "plan",
    "section": "section",
    "sections": "section",
    "cross_section": "section",
    "cross-section": "section",
    "potongan": "section",
    "elevation": "elevation",
    "elevations": "elevation",
    "tampak": "elevation",
    "facade": "elevation",
    "detail": "detail",
    "details": "detail",
    "enlarged": "detail",
    "schedule": "schedule",
    "schedules": "schedule",
    "table": "schedule",
    "legend": "schedule",
    "notes": "schedule",
    "cover": "cover",
    "title": "cover",
    "index": "cover",
    "drawing_list": "cover",
    "sheet_index": "cover",
}
_VISION_FT_IN_RE = re.compile(
    r"^\s*([+\-±]?)\s*(\d{1,3})\s*['’′]\s*-?\s*(\d{1,2}(?:\.\d+)?)?\s*(?:[\"”″])?\s*$"
)
_VISION_ELEV_NUM_RE = re.compile(
    r"([+\-±]|(?:\+/-)|(?:\+-))?\s*(\d+(?:[.,]\d+)?)\s*(mm|cm|m|ft|')?",
    re.I,
)
_VISION_INDEX_PROMPT = """Analyze this construction / architectural / structural / MEP drawing sheet image.
Read EVERY schedule, table, drawing index / sheet list, legend table, specification/rebar/equipment table, floor/level elevations & height markers, structural grid bubbles, AND the drawing's printed scale(s) in ANY language
(including English SCALE, SECTION, ELEVATION, FLOOR PLAN, LEVEL, FFL, SFL, TOC, and Indonesian SKALA / TANPA SKALA, DENAH, POTONGAN, TAMPAK, LANTAI, ATAP, DAFTAR GAMBAR, DAFTAR KOLOM, DAFTAR BALOK, DAFTAR PONDASI, DAFTAR PINTU, DAFTAR JENDELA, TABEL, JADWAL, LEGENDA, etc.),
including AutoCAD single-stroke SHX fonts, rotated text, and scanned drawings.

Return ONLY a valid JSON object with this exact shape:
{
  "sheet_no": "Sheet number from title block (e.g. S-00, A-101, M-101) or null",
  "sheet_title": "Sheet title from title block or main heading (e.g. DAFTAR GAMBAR STRUKTUR, FIRST FLOOR PLAN, DENAH PONDASI, POTONGAN A-A) or null",
  "sheet_kind": "plan | section | elevation | detail | schedule | cover",
  "floor_name": "Primary floor/level name for this sheet (e.g. 'Basement 1', 'Ground Floor', 'Level 2', 'Roof') or null",
  "elevation_m": 0.0,
  "ceiling_height_m": null,
  "level_markers": [
    {"label": "LANTAI 2", "elevation_m": 4.0, "ceiling_height_m": null}
  ],
  "grid_bubbles": [
    {"label": "A", "axis": "v", "pos_norm": 0.25}
  ],
  "scale": "Primary plan drawing scale (e.g. 1:100, 1:50, 1/4\\" = 1'-0\\", 1\\" = 20', NTS) or null",
  "scale_where": "Where the primary scale was read (e.g. 'title block (SKALA 1:100)' or 'view title (DENAH PONDASI 1:100)') or null",
  "is_not_to_scale": false,
  "scale_views": [
    {"title": "View title (e.g. DENAH PONDASI, DETAIL A)", "scale": "1:100", "is_plan": true, "bbox": [x0, y0, x1, y1]}
  ],
  "tables": [
    {
      "title": "Exact printed heading/title of the schedule or table",
      "kind": "drawing-index | door | window | room-finish | structural | mechanical-equipment | electrical-equipment | plumbing-fixture | lighting-fixture | panel | wall-type | material | legend | schedule",
      "bbox": [x0, y0, x1, y1],
      "headers": ["COL1", "COL2", "..."],
      "rows": [
        ["cell1", "cell2", "..."]
      ]
    }
  ],
  "rooms": [
    {"tag": "101", "name": "OFFICE", "bbox": [x0, y0, x1, y1]}
  ],
  "legends": [
    {"code": "CPT-1", "description": "Modular carpet tile"}
  ]
}

Rules:
- Read BOTH the title block (SCALE / SKALA) AND view titles under plans, elevations, sections, or details. Read single-stroke SHX / outlined-vector text carefully and verify Indonesian/English schedule headers verbatim.
- For "sheet_kind": classify as one of "plan", "section", "elevation", "detail", "schedule", or "cover" (use "section" for POTONGAN / SECTION, "elevation" for TAMPAK / ELEVATION, "plan" for DENAH / FLOOR PLAN / FRAMING / ROOF / MEP plans).
- For "floor_name", "elevation_m", and "ceiling_height_m": extract the sheet's floor name, primary floor elevation in METERS (e.g. 0.0, 3.8, -3.2; convert millimeter elevations like EL. +3500 to 3.5 and feet/inches to meters), and clear/ceiling height in meters if printed; use null if not stated.
- For "level_markers": extract ONLY primary building storey levels (Basement, LG, UG, Ground/Lantai Dasar, L1/L2/..., Mezzanine, MEP/Technical, Roof/Atap) with their elevations in meters (float), converting EL. +3500 to 3.5 and ft-in to meters.
  * DO NOT extract stair landings (`bordes`), toilet/wet-area drop slabs, beam soffits, pile cutoffs, parapet copings, or duplicate SFL/TOC when FFL is already printed for that storey.
  * DO NOT emit main-building storeys from auxiliary/outbuilding sections (`Ruang Utilitas`, `Pos Satpam`, `Pagar`, guardhouse, fence, pump house).
- For "grid_bubbles": on plan sheets, extract ONLY circled structural column grid axis bubbles along the plan perimeter with "axis": "v" for vertical grid lines (constant X, e.g. A, B, C) or "h" for horizontal grid lines (constant Y, e.g. 1, 2, 3), and "pos_norm" in [0.0, 1.0] (X fraction for "v", Y fraction for "h"). Ignore room tags, door/window marks, section pointers, and detail callouts.
- For "scale": return the primary plan scale cleanly (e.g. "1:50", "1:100", "1:150", "1:200", '1/4" = 1\\'-0"', '1/8" = 1\\'-0"', '1" = 20\\''). Distinguish metric drawing scales (`1:50`, `1:100`, `1:200`) from pipe/roof slope ratios (`1:100` drainage fall, `1:12` ramp/roof slope) and detail mini-scales. If the title block says AS NOTED / SESUAI GAMBAR and there is one main plan view scale, return that main plan scale. If multiple views on the sheet have DIFFERENT scales, list EVERY scaled view in "scale_views" with its normalized [x0, y0, x1, y1] bounding box and set "scale" to null (unless one clear main plan scale applies).
- Set "is_not_to_scale": true and "scale": "NTS" when the sheet says NTS / NOT TO SCALE / TANPA SKALA or is a cover/schedule/notes-only sheet with no scaled drawing view.
- bbox coordinates MUST be normalized page fractions in [0.0, 1.0] with top-left origin [x0, y0, x1, y1].
- Extract EVERY row of every schedule/table completely; never omit or abbreviate rows with "...".
- Preserve exact printed column headers, codes, sheet numbers, and metric dimensions.
- Use kind "drawing-index" for drawing lists / sheet indexes (e.g. DAFTAR GAMBAR STRUKTUR, SHEET INDEX, DRAWING LIST).
- Do NOT include the sheet border title block as a schedule table (unless there is a standalone revision table).
- If a field has no entries on this sheet, return an empty list [] (or null for scalar fields).
"""


def _vision_index_prompt_for_sheet(sheet_hint: str = "") -> str:
    """Return ``_VISION_INDEX_PROMPT`` with a concise sheet-kind focus block when ``sheet_hint`` matches."""
    raw = str(sheet_hint or "").strip().lower()
    if not raw:
        return _VISION_INDEX_PROMPT
    hint = re.sub(r"[_\-./#]+", " ", raw)

    focus = ""
    if re.search(
        r"\b(?:site\s*plan|block\s*plan|blok\s*plan|situasi|tapak|cut\s*(?:&|and)\s*fill|"
        r"entrance|portal|pagar|u[\s-]*ditch|kanstin|road|jalan|parkir|parking|landscape|lansekap)\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (SITE PLAN / CIVIL INFRASTRUCTURE):\n"
            "- Site plans (`A1-*`, `SITE PLAN`, `CUT & FILL`, `DETAIL AREA ENTRANCE`) are frequently drawn rotated relative to building floor plans (e.g. north-up at `-15°`) and at smaller scales (`1:150`–`1:500`). Capture the main building's rotated structural `grid_bubbles` so 3D BIM can fit a rotated 2D similarity transform instead of axis-aligned alignment.\n"
            "- Extract spot elevations (`ELV`, road/entrance/parking vs lower yard/court), access roads (`JALAN`), sloped entrance/exit ramps, `PARKIR` zones, `KANSTIN` curbs, open vs grated `U-DITCH` (`TERBUKA` vs `+ GRILL BESI`), retaining walls (`PAS. BATA` / `ROLLAG BATA`), stepped amphitheater terraces, perimeter `PAGAR` / `PORTAL`, and auxiliary buildings (`KANTIN`, `POS SATPAM`, `RUANG UTILITAS`).\n"
        )
    elif re.search(
        r"\b(?:finish\w*|material|interior|detail|details|dado|wainscot|keramik|waterproof\w*|skirting|plint|toilet|kamar\s*mandi)\b",
        hint,
    ) and not re.search(
        r"\b(?:rebar|reinforc\w*|tulangan|pembesian|penulangan|bar\s*bending|bbs|"
        r"column|beam|slab|footing|pile\s*cap|kolom|balok|pelat|plat|pondasi|sloof)\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (FINISH / ELEVATION / DETAIL):\n"
            "- Capture wet-room floor and wall tags (including anti-slip `30x30` / `K-30`), tile height bands (`z_from..z_to`), and waterproofing upturn heights (`0.30 m` wet rooms, `0.20 m` roof/balcony).\n"
            "- Note exact accent/feature wall face scope (single feature face vs all walls) and preserve printed metric units.\n"
            "- Read SHX/outlined-vector callouts carefully and verify bilingual Indonesian/English schedule headers.\n"
        )
    elif re.search(
        r"\b(?:roof|atap|steel|baja|truss|kuda\s*kuda|purlin|gording|rafter|dak\s*beton)\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (ROOF / STEEL FRAMING):\n"
            "- Capture exact steel member profiles verbatim (`WF`, `H-Beam`, `CNP`, `Hollow`, `Trekstang`, plate thicknesses).\n"
            "- Read pitch/slope ratios separately from the plan drawing scale (`1:100`, `1:50`), and capture roof slab/waterproofing/upturn notes.\n"
            "- Distinguish pitched metal roofing (`Spandek`/`Zyncalume`), flat concrete roof decks (`DAK BETON` waterproofing), `Gravel / Drainage Cell` (`Batu Split + Drainage Cell`), and `Floor Hardener` (`F.11`) so their boundaries and finish codes are never merged.\n"
            "- Extract any roof framing schedule/material legend without confusing section tags with room tags.\n"
        )
    elif re.search(
        r"\b(?:mep|hvac|mechanical|mekanikal|electrical|elektrikal|plumbing|sanitasi|sanitary|"
        r"fire|sprinkler|hydrant|riser|duct\w*|panel|lighting|single\s*line|piping|isometr\w*)\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (MEP PLAN / RISER):\n"
            "- Capture system codes (`PW/DCW/DHW/SP/FP/HVAC`), pipe diameters (`mm`), duct `WxH` sizes, panel names, and circuit tags.\n"
            "- Warn/double-check SHX or outlined-vector text carefully so missing OCR glyphs do not drop sizes, tags, or circuit labels.\n"
            "- Separate drawing scale (`1:50`, `1:100`) from pipe slope ratios (`1:100` drainage fall, `2%`).\n"
        )
    elif re.search(r"\b(?:section|sections|potongan|elevation|elevations|tampak|facade|fasad)\b", hint):
        focus = (
            "\nSheet-kind focus (SECTION / ELEVATION):\n"
            "- Prioritize primary building storey datum lines and elevations in `level_markers` (convert mm/ft-in to meters).\n"
            "- Prefer FFL over duplicate SFL/TOC on the same storey, and skip stair landings (bordes), beam soffits, pile cutoffs, and parapet copings.\n"
            "- Ignore auxiliary/outbuilding sections (Ruang Utilitas, Pos Satpam, Pagar) when listing main building storeys.\n"
        )
    elif re.search(
        r"\b(?:rebar|reinforc\w*|tulangan|pembesian|penulangan|bar\s*bending|bbs|"
        r"(?:column|beam|slab|footing|pile\s*cap|kolom|balok|pelat|plat|pondasi|sloof)\s*(?:schedule|detail|details|table|daftar|tabel)|"
        r"(?:schedule|detail|details|table|daftar|tabel)\s*(?:of\s+)?(?:column|beam|slab|footing|pile\s*cap|kolom|balok|pelat|plat|pondasi|sloof))\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (REBAR / STRUCTURAL SCHEDULE):\n"
            "- Prioritize extracting EVERY schedule/table row verbatim without abbreviating or merging distinct member types.\n"
            "- Preserve exact Indonesian/English column headers, bar notations (Ø/P/D/M), spacing, and floor-scoped member codes.\n"
            "- Leave `rooms` and `level_markers` empty unless a true storey schedule/datum is explicitly printed.\n"
        )
    elif re.search(
        r"\b(?:framing|struktur|structural|denah\s*(?:kolom|balok|sloof|pondasi|plat|pelat|atap|struktur)|"
        r"column\s*plan|beam\s*plan|foundation\s*plan|slab\s*plan|footing\s*plan|pile\s*cap\s*plan|tie\s*beam)\b",
        hint,
    ):
        focus = (
            "\nSheet-kind focus (STRUCTURAL FRAMING PLAN):\n"
            "- Prioritize circled perimeter structural column `grid_bubbles` (axis 'v' / 'h' and accurate `pos_norm`).\n"
            "- Read the primary plan `scale` (and `scale_views` if multiple scaled views exist) plus the sheet's `floor_name` and `elevation_m`.\n"
            "- Extract any accompanying member legend/schedule tables without confusing member tags (K1, B1, S1) with room tags.\n"
        )
    elif re.search(r"\b(?:denah|floor\s*plan|arch\w*|arsitektur|layout\s*plan|rcp|reflected\s*ceiling|plafon)\b", hint):
        focus = (
            "\nSheet-kind focus (ARCHITECTURAL PLAN):\n"
            "- Prioritize `rooms` (tag/name/bbox), `grid_bubbles` along the plan perimeter, primary plan `scale`, and `floor_name`/`elevation_m`.\n"
            "- Tag split-level lobbies (e.g. `LOBBY ±0.00`), amphitheater/entry stairs (`TANGGA / AMPHI`), and sunken sub-level rooms/stairs (`RUANG PANEL`, `TANGGA`) with their exact printed room names and elevations so 3D BIM scopes partial slabs, notches upper slabs over split-level lobbies, caps retaining walls below at the lobby slab soffit, omits solid upper-level exterior walls across the open-porch entry, and generates single-flight stairs.\n"
            "- Distinguish open-air emergency staircases (`TANGGA DARURAT`) enclosed by vertical architectural louver screens (`SF.01`) and cantilevered corridor planter balconies (low parapet walls outside interior door walls) from solid full-height exterior masonry walls.\n"
            "- Distinguish cantilevered exterior planter/sun-hood ledges (~0.6-1.2 m outside the structural grid) from the full-height glazed facade walls behind them, and apply rooftop penthouses only to enclosed staircases reaching the roof level.\n"
            "- Extract door/window/finish schedules and material `legends` completely with exact printed codes.\n"
            "- Ignore detail callout bubbles, section pointers, and door/window marks when extracting `grid_bubbles`.\n"
        )

    return _VISION_INDEX_PROMPT + focus


def _vision_indexing_enabled() -> bool:
    """Default to AI Vision plan indexing whenever a Claude/Gemini vision model is signed in and available."""
    raw = os.environ.get(VISION_INDEX_ENV, "").strip().lower()
    if raw in _DISABLED_VALUES:
        return False
    try:
        import ai_features
        return bool(ai_features.vision_available())
    except Exception:  # noqa: BLE001
        return False


def _vision_cache_dir(project_dir: Path) -> Path:
    return Path(project_dir) / "index" / VISION_CACHE_DIRNAME


def clear_vision_cache(project_dir: Path) -> None:
    """Remove cached AI Vision per-sheet indexing & scale JSON so a forced re-index reads every page fresh."""
    for dirname in (VISION_CACHE_DIRNAME, VISION_SCALE_CACHE_DIRNAME):
        cdir = Path(project_dir) / "index" / dirname
        if cdir.is_dir():
            shutil.rmtree(cdir, ignore_errors=True)


def _clamp_bbox_norm(box: Any, fallback: list[float] | None = None) -> list[float] | None:
    if isinstance(box, (list, tuple)) and len(box) == 4:
        try:
            vals = [float(v) for v in box]
        except (TypeError, ValueError):
            return fallback
        if all(math.isfinite(v) for v in vals):
            # Tolerate 0..100 or 0..1000 normalized boxes if a model returns them.
            mx = max(abs(v) for v in vals)
            if 1.0 < mx <= 100.0:
                vals = [v / 100.0 for v in vals]
            elif 100.0 < mx <= 1000.0:
                vals = [v / 1000.0 for v in vals]
            x0, y0, x1, y1 = (
                _clamp01(min(vals[0], vals[2])),
                _clamp01(min(vals[1], vals[3])),
                _clamp01(max(vals[0], vals[2])),
                _clamp01(max(vals[1], vals[3])),
            )
            if x1 - x0 >= 0.002 and y1 - y0 >= 0.002:
                return [round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)]
    return fallback


def _normalize_sheet_kind(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    key = re.sub(r"\s+", " ", raw.strip().lower())
    if not key:
        return None
    return _VISION_SHEET_KIND_ALIASES.get(key) or _VISION_SHEET_KIND_ALIASES.get(key.replace(" ", "_"))


def _parse_vision_meters(raw: Any, *, allow_negative: bool = True, max_abs_m: float = 500.0) -> float | None:
    """Parse an elevation or height into meters, converting mm (e.g. +3500 -> 3.5) and ft-in safely."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            return None
        if abs(val) >= 300.0:
            val = val / 1000.0
        if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
            return None
        return round(val, 4)
    text = str(raw).strip()
    if not text or text.lower() in ("null", "none", "n/a", "-", "—"):
        return None
    m_ft = _VISION_FT_IN_RE.match(text)
    if m_ft:
        sign = -1.0 if m_ft.group(1) == "-" else 1.0
        ft = float(m_ft.group(2))
        inch = float(m_ft.group(3) or 0.0)
        val = sign * (ft + inch / 12.0) * 0.3048
        if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
            return None
        return round(val, 4)
    m = _VISION_ELEV_NUM_RE.search(text)
    if not m:
        return None
    sign_tok = (m.group(1) or "").strip()
    num_tok = m.group(2)
    unit_tok = (m.group(3) or "").strip().lower()
    if "," in num_tok and "." not in num_tok:
        parts = num_tok.split(",")
        num_tok = "".join(parts) if len(parts[-1]) == 3 else num_tok.replace(",", ".")
    elif "," in num_tok and "." in num_tok:
        num_tok = num_tok.replace(",", "")
    try:
        val = float(num_tok)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    if sign_tok == "-":
        val = -val
    if unit_tok == "mm":
        val /= 1000.0
    elif unit_tok == "cm":
        val /= 100.0
    elif unit_tok in ("ft", "'"):
        val *= 0.3048
    elif unit_tok != "m":
        has_short_dec = "." in m.group(2) and len(m.group(2).split(".")[-1]) <= 2
        if not has_short_dec and abs(val) >= 300.0:
            val /= 1000.0
    if (not allow_negative and val <= 0.0) or abs(val) > max_abs_m:
        return None
    return round(val, 4)


def _normalize_level_markers(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        label = re.sub(r"\s+", " ", str(item.get("label") or item.get("name") or "").strip())
        elev = _parse_vision_meters(item.get("elevation_m"), allow_negative=True)
        if elev is None and item.get("elevation") is not None:
            elev = _parse_vision_meters(item.get("elevation"), allow_negative=True)
        ceil = _parse_vision_meters(item.get("ceiling_height_m"), allow_negative=False, max_abs_m=40.0)
        if not label and elev is None:
            continue
        out.append({
            "label": label,
            "elevation_m": elev,
            "ceiling_height_m": ceil,
        })
    return out


def _normalize_grid_bubbles(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or item.get("name") or "").strip().upper()
        if not label or len(label) > 8:
            continue
        ax_raw = str(item.get("axis") or "").strip().lower()
        if ax_raw in ("v", "vert", "vertical", "col", "column", "x"):
            axis = "v"
        elif ax_raw in ("h", "horiz", "horizontal", "row", "y"):
            axis = "h"
        else:
            continue
        raw_pos = item.get("pos_norm")
        if raw_pos is None:
            raw_pos = item.get("pos")
        try:
            pos = float(raw_pos)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(pos):
            continue
        if 1.0 < pos <= 100.0:
            pos /= 100.0
        elif 100.0 < pos <= 1000.0:
            pos /= 1000.0
        if not (0.0 <= pos <= 1.0):
            continue
        pos_r = round(pos, 5)
        sig = (axis, label, int(round(pos_r * 100)))
        if sig in seen:
            continue
        seen.add(sig)
        out.append({"label": label, "axis": axis, "pos_norm": pos_r})
    return out


def _normalize_vision_cache_entry(raw: dict[str, Any], skey: str = "") -> dict[str, Any]:
    """Normalize both v3 and legacy v2 Vision cache entries into a consistent dict."""
    ver = int(raw.get("version") or VISION_CACHE_VERSION)
    sheet_val = str(raw.get("sheet") or skey or "").strip()
    return {
        "version": ver,
        "sheet": sheet_val,
        "sheet_no": str(raw.get("sheet_no") or "").strip() or None,
        "sheet_title": str(raw.get("sheet_title") or "").strip() or None,
        "sheet_kind": _normalize_sheet_kind(raw.get("sheet_kind")),
        "floor_name": str(raw.get("floor_name") or "").strip() or None,
        "elevation_m": _parse_vision_meters(raw.get("elevation_m"), allow_negative=True),
        "ceiling_height_m": _parse_vision_meters(raw.get("ceiling_height_m"), allow_negative=False, max_abs_m=40.0),
        "level_markers": _normalize_level_markers(raw.get("level_markers")),
        "grid_bubbles": _normalize_grid_bubbles(raw.get("grid_bubbles")),
        "scale": str(raw.get("scale") or "").strip() or None,
        "scale_where": str(raw.get("scale_where") or "").strip() or None,
        "is_not_to_scale": bool(raw.get("is_not_to_scale")),
        "scale_views": raw.get("scale_views") if isinstance(raw.get("scale_views"), list) else [],
        "tables": raw.get("tables") if isinstance(raw.get("tables"), list) else [],
        "rooms": raw.get("rooms") if isinstance(raw.get("rooms"), list) else [],
        "legends": raw.get("legends") if isinstance(raw.get("legends"), list) else [],
    }


def _read_vision_cache_from_dir(cache_dir: Path, sha: str, page_1based: int, skey: str = "") -> dict[str, Any] | None:
    """Read v3 or backward-compatible v2 Vision cache file for (sha, page_1based)."""
    for ver in VISION_CACHE_COMPAT_VERSIONS:
        cache_file = cache_dir / f"{sha}_p{page_1based}.v{ver}.json"
        if not cache_file.is_file():
            continue
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("version") in VISION_CACHE_COMPAT_VERSIONS:
                return _normalize_vision_cache_entry(cached, skey=skey)
        except (OSError, ValueError):
            pass
    return None


def read_vision_cache(project_dir: Path, sha: str, page_1based: int, skey: str = "") -> dict[str, Any] | None:
    """Public reader for per-sheet Vision index cache (reads v3 first, falls back to v2)."""
    return _read_vision_cache_from_dir(_vision_cache_dir(project_dir), sha, page_1based, skey=skey)


def _load_cad_meta_sheets(pdf_path: Path) -> list[dict[str, Any]]:
    """Return the per-sheet metadata list from sibling <stem>.cad_meta.json (with _unreferenced fallback)."""
    try:
        meta_path = pdf_path.with_name(f"{pdf_path.stem}.cad_meta.json")
        if not meta_path.is_file():
            alt = pdf_path.parent / "_unreferenced" / f"{pdf_path.stem}.cad_meta.json"
            if alt.is_file():
                meta_path = alt
            else:
                return []
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        sheets = payload.get("sheets") or []
        return sheets if isinstance(sheets, list) else []
    except Exception:  # noqa: BLE001
        return []


def _load_cad_grounding_hints(pdf_path: Path, page_1based: int) -> str:
    """Return compact lossless CAD metadata hints from sibling <stem>.cad_meta.json or native .cad scene."""
    try:
        sh: dict[str, Any] = {}
        sheets = _load_cad_meta_sheets(pdf_path)
        idx = int(page_1based) - 1
        if 0 <= idx < len(sheets) and isinstance(sheets[idx], dict):
            sh = dict(sheets[idx])
        if pdf_path.suffix.lower() == ".cad":
            try:
                import cad_scene
                skey = _sheet_key(pdf_path.name, int(page_1based))
                scene = cad_scene.load_cad_scene(pdf_path.parent, skey)
                sh.setdefault("layout", scene.get("layout") or "")
                sh.setdefault("insunits", (scene.get("units") or {}).get("code") or "")
                sh.setdefault("cad_scale_label", (scene.get("units") or {}).get("scale_hint") or "")
                if not sh.get("layers"):
                    sh["layers"] = [str(l.get("name") or "") for l in (scene.get("layers") or []) if l.get("on", True) and not l.get("frozen", False)]
                if not sh.get("blocks"):
                    sh["blocks"] = list((scene.get("blocks") or {}).keys())
                if not sh.get("dimensions"):
                    dims = []
                    for ent in scene.get("entities") or []:
                        if ent.get("type") == "DIMENSION":
                            dims.append(str(ent.get("textOverride") or round(float(ent.get("measured") or 0.0), 3)))
                    sh["dimensions"] = dims
                if not sh.get("key_texts"):
                    kts = []
                    for ent in scene.get("entities") or []:
                        if ent.get("type") in ("TEXT", "MTEXT") and str(ent.get("text") or "").strip():
                            kts.append(str(ent["text"]).strip()[:120])
                    sh["key_texts"] = kts
            except Exception:  # noqa: BLE001
                pass
        if not sh:
            return ""
        compact = {
            "cad_layout": sh.get("layout") or "",
            "insunits": sh.get("insunits") or "",
            "cad_scale_label": sh.get("cad_scale_label") or "",
            "title_block_attribs": sh.get("title_block_attribs") or {},
            "layers": (sh.get("layers") or [])[:35],
            "blocks": (sh.get("blocks") or [])[:25],
            "dimensions": (sh.get("dimensions") or [])[:30],
            "key_texts": (sh.get("key_texts") or [])[:120],
        }
        serialized = json.dumps(compact, ensure_ascii=False)
        if len(serialized) > 4000:
            compact["key_texts"] = (sh.get("key_texts") or [])[:60]
            compact["dimensions"] = (sh.get("dimensions") or [])[:15]
            serialized = json.dumps(compact, ensure_ascii=False)[:4000]
        return (
            "\n\nLOSSLESS CAD GROUNDING HINTS (extracted directly from the source DWG/DXF entities — "
            "use these to verify exact bar marks, table numbers, dimensions, and sheet numbers):\n"
            + serialized
        )
    except Exception:  # noqa: BLE001
        return ""


def _vision_index_sheet(
    pdf_path: Path,
    page_1based: int,
    w: float,
    h: float,
    skey: str,
    sha: str,
    cache_dir: Path,
) -> dict[str, Any] | None:
    """Read a single drawing sheet via the signed-in Claude/Gemini AI Vision model, with disk caching."""
    cached = _read_vision_cache_from_dir(cache_dir, sha, page_1based, skey=skey)
    if cached is not None:
        return cached

    import ai_features

    long_edge = max(1.0, float(w), float(h))
    # Target ~1800px on the long edge so dense 30+ row CAD tables (including SHX fonts) remain crisp.
    render_scale = min(2.0, max(0.75, 1800.0 / long_edge))
    if pdf_path.suffix.lower() == ".cad":
        import cad_scene
        scene = cad_scene.load_cad_scene(pdf_path.parent, _sheet_key(pdf_path.name, int(page_1based)))
        png = cad_scene.render_cad_scene_image(scene, width=min(1800, max(1200, int(round(long_edge * render_scale)))), dark=False, fmt="PNG")
    else:
        png = pdfdoc.render_png(pdf_path, page=page_1based, scale=render_scale)
    cad_hints = _load_cad_grounding_hints(pdf_path, page_1based)
    prompt = _vision_index_prompt_for_sheet(skey) + cad_hints
    raw = None
    for attempt in range(2):
        try:
            raw = ai_features.vision_json(
                "plan_indexer",
                png,
                "image/png",
                prompt,
                max_tokens=4096,
            )
            break
        except ai_features.AiSignInRequired:
            raise
        except Exception as exc:  # noqa: BLE001
            status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
            low = str(exc).lower()
            is_transient = (
                status in (429, 503, 529)
                or any(k in low for k in ("429", "rate limit", "rate_limit", "resource_exhausted", "overloaded", "quota"))
            )
            if attempt == 0 and is_transient and not (isinstance(status, int) and 400 <= status < 500 and status != 429):
                delay = 1.5 + random.uniform(0.0, 1.5)
                log.info("AI vision plan indexing transient limit on %s; retrying once in %.2fs", skey, delay)
                time.sleep(delay)
                continue
            raise
    if not isinstance(raw, dict):
        return None

    cleaned = _normalize_vision_cache_entry({**raw, "version": VISION_CACHE_VERSION}, skey=skey)
    cache_file = cache_dir / f"{sha}_p{page_1based}.v{VISION_CACHE_VERSION}.json"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_name(f".{cache_file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
        durable.replace_with_retry(tmp, cache_file)
    except OSError:
        log.debug("vision index cache write skipped for %s", skey, exc_info=True)
    return cleaned


def _match_word_box_in_band(
    text: str,
    v_words: list,
    w: float,
    h: float,
    region: list[float],
    y_lo: float,
    y_hi: float,
) -> list[float] | None:
    """Snap a vision-extracted cell to its exact PDF word bbox when underlying text exists in that band."""
    if not v_words or not text:
        return None
    want = _canonical(text)
    if len(want) < 2:
        return None
    rx0, _, rx1, _ = region
    pad_y = max(0.015, (y_hi - y_lo) * 0.75)
    hits = []
    for wd in v_words:
        wx0, wy0, wx1, wy1 = float(wd[0]) / w, float(wd[1]) / h, float(wd[2]) / w, float(wd[3]) / h
        if wx1 < rx0 - 0.02 or wx0 > rx1 + 0.02:
            continue
        cy = (wy0 + wy1) * 0.5
        if cy < y_lo - pad_y or cy > y_hi + pad_y:
            continue
        cw = _canonical(wd[4])
        if cw and (cw == want or (len(cw) >= 3 and cw in want)):
            hits.append((wx0, wy0, wx1, wy1))
    if not hits:
        return None
    return [
        round(_clamp01(min(b[0] for b in hits)), 5),
        round(_clamp01(min(b[1] for b in hits)), 5),
        round(_clamp01(max(b[2] for b in hits)), 5),
        round(_clamp01(max(b[3] for b in hits)), 5),
    ]


def _vision_table_to_graph_table(
    vt: dict[str, Any],
    skey: str,
    v_words: list,
    w: float,
    h: float,
    sheet_no_by_key: dict[str, str | None],
) -> dict[str, Any] | None:
    """Convert one AI Vision table object into the canonical sheet-graph table schema."""
    from reading import sheet_set
    from reading.text_tables import _kind as tt_kind

    if not isinstance(vt, dict):
        return None
    raw_headers = vt.get("headers") or vt.get("columns") or []
    raw_rows = vt.get("rows") or []
    if not isinstance(raw_rows, list) or not raw_rows:
        return None

    headers: list[str] = []
    if isinstance(raw_headers, list) and raw_headers:
        seen_h: Counter[str] = Counter()
        for idx, col in enumerate(raw_headers):
            cname = str(col or "").strip() or f"COL {idx + 1}"
            seen_h[cname] += 1
            if seen_h[cname] > 1:
                cname = f"{cname} ({seen_h[cname]})"
            headers.append(cname)
    elif isinstance(raw_rows[0], dict):
        headers = [str(k).strip() for k in raw_rows[0].keys() if str(k).strip()]
    elif isinstance(raw_rows[0], (list, tuple)):
        headers = [f"COL {i + 1}" for i in range(len(raw_rows[0]))]
    if not headers:
        return None

    # Convert rows (accept both list-of-lists and list-of-dicts).
    matrix_rows: list[list[str]] = []
    for r in raw_rows:
        if isinstance(r, dict):
            vals = [str(r.get(col) if col in r else "").strip() for col in headers]
            if not any(vals):
                # Case-insensitive key lookup fallback
                lower_map = {str(k).strip().lower(): str(v or "").strip() for k, v in r.items()}
                vals = [lower_map.get(col.lower(), "") for col in headers]
        elif isinstance(r, (list, tuple)):
            vals = [str(r[i] if i < len(r) and r[i] is not None else "").strip() for i in range(len(headers))]
        else:
            continue
        if any(vals):
            matrix_rows.append(vals)
    if not matrix_rows:
        return None

    title_text = str(vt.get("title") or "").strip()
    region = _clamp_bbox_norm(vt.get("bbox") or vt.get("region"), fallback=[0.05, 0.05, 0.95, 0.95])
    rx0, ry0, rx1, ry1 = region
    reg_w = max(0.01, rx1 - rx0)
    reg_h = max(0.01, ry1 - ry0)

    # Estimate horizontal column spans proportional to average character lengths.
    col_weights = []
    for ci, col in enumerate(headers):
        sample_lens = [len(col)] + [len(row[ci]) for row in matrix_rows[:30]]
        col_weights.append(max(4.0, min(42.0, sum(sample_lens) / max(1, len(sample_lens)))))
    total_w = sum(col_weights) or float(len(headers))
    col_spans: list[tuple[float, float]] = []
    cx = rx0
    for cw in col_weights:
        nx = min(rx1, cx + reg_w * (cw / total_w))
        col_spans.append((round(cx, 5), round(nx, 5)))
        cx = nx
    if col_spans:
        col_spans[-1] = (col_spans[-1][0], round(rx1, 5))

    # Reserve top slice for title + header row, then distribute data rows evenly inside region.
    total_bands = len(matrix_rows) + (2 if title_text else 1)
    band_h = reg_h / max(1, total_bands)
    title_box = [round(rx0, 5), round(ry0, 5), round(rx1, 5), round(min(ry1, ry0 + band_h), 5)]
    data_y0 = ry0 + band_h * (2 if title_text else 1)
    row_h = max(0.002, (ry1 - data_y0) / max(1, len(matrix_rows)))

    raw_kind = str(vt.get("kind") or "").strip().lower().replace("_", "-")
    is_drawing_idx = raw_kind in ("drawing-index", "sheet-index", "drawing-list") or sheet_set.is_drawing_index_title(title_text)
    sheet_key_hdr_re = re.compile(
        r"KODE\s*GAMBAR|NO\.?\s*GAMBAR|NOMOR\s*GAMBAR|SHEET(?:\s*NO\.?|\s*NUMBER)?|"
        r"DWG(?:\s*NO\.?|\s*CODE)?|DRAWING(?:\s*CODE|\s*NO\.?|\s*NUMBER)?",
        re.I,
    )

    # Split repeated column groups (e.g. "KODE GAMBAR", ..., "KODE GAMBAR (2)", ...) on multi-panel drawing indexes.
    panel_groups: list[list[tuple[int, str]]] = []
    if is_drawing_idx:
        grouped_cols: dict[int, list[tuple[int, str]]] = {}
        for ci, col in enumerate(headers):
            m_rep = re.match(r"^(.*?)\s+\((\d+)\)$", col)
            if m_rep:
                gnum = int(m_rep.group(2))
                base_col = m_rep.group(1).strip() or f"COL {ci + 1}"
            else:
                gnum = 1
                base_col = col
            grouped_cols.setdefault(gnum, []).append((ci, base_col))
        if len(grouped_cols) > 1 and all(
            any(sheet_key_hdr_re.search(bh) for _ci, bh in cols) or len(cols) >= 2
            for cols in grouped_cols.values()
        ):
            panel_groups = [grouped_cols[k] for k in sorted(grouped_cols)]

    out_rows: list[dict[str, Any]] = []
    if panel_groups:
        canon_headers = [bh for _ci, bh in panel_groups[0]]
        for cols in panel_groups:
            g_headers = [bh for _ci, bh in cols]
            key_ci_pos = next((gi for gi, bh in enumerate(g_headers) if sheet_key_hdr_re.search(bh)), None)
            if key_ci_pos is None:
                ord_first = len(g_headers) >= 2 and bool(_VISION_ORDINAL_HEADER_RE.match(g_headers[0]))
                key_ci_pos = 1 if ord_first else 0
            for ri, vals in enumerate(matrix_rows):
                y0 = round(_clamp01(data_y0 + ri * row_h), 5)
                y1 = round(_clamp01(data_y0 + (ri + 1) * row_h), 5)
                cells: dict[str, dict[str, Any]] = {}
                for ci, bh in cols:
                    txt = vals[ci]
                    x0, x1 = col_spans[ci]
                    snapped = _match_word_box_in_band(txt, v_words, w, h, region, y0, y1) if txt else None
                    cells[bh] = {"text": txt, "bbox": snapped or [x0, y0, x1, y1]}
                key_val = vals[cols[key_ci_pos][0]].strip() if key_ci_pos < len(cols) else ""
                if not key_val or _VISION_ORDINAL_VALUE_RE.match(key_val):
                    key_val = next(
                        (vals[ci].strip() for ci, _bh in cols if vals[ci].strip() and not _VISION_ORDINAL_VALUE_RE.match(vals[ci].strip())),
                        "",
                    )
                if key_val:
                    if _is_valid_sheet_no_token(key_val):
                        key_val = key_val.upper()
                    out_rows.append({"key": key_val, "sheet": skey, "cells": cells})
        headers = canon_headers
    else:
        # Choose smart row key column: prefer sheet-code header on drawing indexes or skip ordinal ("NO.", "NOMOR LEMBAR").
        key_col_idx: int | None = None
        if is_drawing_idx:
            key_col_idx = next((ci for ci, hname in enumerate(headers) if sheet_key_hdr_re.search(hname)), None)
        if key_col_idx is None:
            ordinal_first = len(headers) >= 2 and bool(_VISION_ORDINAL_HEADER_RE.match(headers[0]))
            if not ordinal_first and len(headers) >= 2:
                ord_hits = sum(1 for row in matrix_rows if _VISION_ORDINAL_VALUE_RE.match(row[0]))
                if ord_hits >= max(2, int(len(matrix_rows) * 0.7)):
                    ordinal_first = True
            if ordinal_first:
                key_col_idx = 1

        for ri, vals in enumerate(matrix_rows):
            y0 = round(_clamp01(data_y0 + ri * row_h), 5)
            y1 = round(_clamp01(data_y0 + (ri + 1) * row_h), 5)
            cells: dict[str, dict[str, Any]] = {}
            for ci, col in enumerate(headers):
                txt = vals[ci]
                x0, x1 = col_spans[ci]
                snapped = _match_word_box_in_band(txt, v_words, w, h, region, y0, y1) if txt else None
                cells[col] = {
                    "text": txt,
                    "bbox": snapped or [x0, y0, x1, y1],
                }
            key = ""
            if key_col_idx is not None and key_col_idx < len(vals) and vals[key_col_idx]:
                key = vals[key_col_idx]
            else:
                key = next((v for v in vals if v), "")
            if key:
                if is_drawing_idx and _is_valid_sheet_no_token(key):
                    key = key.upper()
                out_rows.append({"key": key, "sheet": skey, "cells": cells})

    if not out_rows:
        return None

    if is_drawing_idx:
        kind = "reference"
        schedule_type = "drawing-index"
    else:
        inferred = tt_kind(title_text) if title_text else "schedule"
        kind = raw_kind if raw_kind and raw_kind not in ("table", "other", "unknown") else inferred
        schedule_type = kind if kind not in ("schedule", "reference") else ""

    raw_tbl: dict[str, Any] = {
        "sheet": skey,
        "title": {"sheet": skey, "text": title_text or "Schedule", "bbox": title_box},
        "kind": kind,
        **({"schedule_type": schedule_type} if schedule_type else {}),
        "headers": headers,
        "columns": headers,
        "region": region,
        "rows": out_rows,
        "source": "ai_vision",
    }
    return _normalize_table(raw_tbl, sheet_no_by_key)


def _select_vision_pages(
    resolved_files: list[dict],
    pages_out: dict[str, dict],
    lines_by_sheet: dict[str, list[dict]],
    img_frac_by_sheet: dict[str, float],
) -> list[dict[str, Any]]:
    """Order drawing sheets for AI Vision indexing (cover/index & SHX/scanned/schedule pages first)."""
    try:
        max_pages = max(1, int(os.environ.get(VISION_MAX_PAGES_ENV, "40")))
    except ValueError:
        max_pages = 40

    candidates: list[tuple[int, int, dict[str, Any]]] = []
    seq = 0
    for rf in resolved_files:
        fname, sha, pdf_path = rf["name"], rf["sha256"], rf["path"]
        p_rows = (pages_out.get(sha) or {}).get("pages") or []
        for pr in p_rows:
            p_1based = int(pr["page"])
            skey = _sheet_key(fname, p_1based)
            items = pr.get("items") or []
            img_frac = img_frac_by_sheet.get(skey, 0.0)
            joined_txt = " ".join(str(ld.get("text") or "") for ld in (lines_by_sheet.get(skey) or []))
            if p_1based <= 3:
                prio = 0  # Cover / drawing index / general notes & legends
            elif len(items) < 25 or img_frac >= 0.35 or not pr.get("sheet_no"):
                prio = 1  # Vector AutoCAD SHX, scanned image, or unnumbered sheets
            elif _VISION_SCHEDULE_HINT_RE.search(joined_txt) or _VISION_SECTION_ELEV_HINT_RE.search(joined_txt):
                prio = 2  # Schedule / section / elevation / legend sheets
            else:
                prio = 3  # Plan / detail / remaining sheets
            candidates.append((
                prio,
                seq,
                {
                    "pdf_path": pdf_path,
                    "page": p_1based,
                    "w": float(pr["w"]),
                    "h": float(pr["h"]),
                    "skey": skey,
                    "sha": sha,
                    "page_row": pr,
                },
            ))
            seq += 1

    candidates.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in candidates[:max_pages]]


def index_drawings_locally(
    project_id: str,
    project_dir: Path,
    files: list[dict],
    *,
    on_progress=None,
) -> dict:
    """Index a plan set (and any unsplit specification PDFs) into ``opentakeoff.indexer.result.v1`` (AI Vision by default when signed in, with local fallback)."""
    import free_reading
    import legend_index
    import os_reading
    from project_record import doors_placed, inventory, sheets as sheetmeta, text_coverage
    from reading import sheet_set, source_links
    from reading.text_tables import tables_on_page
    import scale_labels
    from specifications import roles as spec_roles, sniff as spec_sniff

    project_dir = Path(project_dir)
    live_files = [f for f in (files or []) if isinstance(f, dict) and f.get("name") and not f.get("superseded_by")]

    resolved_files: list[dict] = []
    total_pages = 0
    for f in live_files:
        fname = str(f["name"])
        pdf_path = _resolve_pdf_path(project_dir, fname)
        if not pdf_path.is_file():
            continue
        sha = str(f.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            sha = _file_sha256(pdf_path)
        pc = 0
        if pdf_path.suffix.lower() == ".cad":
            try:
                import cad_scene
                manifest = cad_scene.read_cad_manifest(pdf_path.parent, pdf_path.name)
                pc = int(manifest.get("pages") or len(manifest.get("sheets") or []))
            except Exception:  # noqa: BLE001
                pc = 0
        else:
            try:
                with pdfdoc.open_pdf(pdf_path) as _d:
                    pc = int(_d.page_count)
            except Exception:  # noqa: BLE001
                pc = 0
        total_pages += pc
        resolved_files.append({**f, "name": fname, "path": pdf_path, "sha256": sha, "_page_count": pc})

    pages_done = 0
    _report_progress(
        on_progress,
        0,
        max(1, total_pages),
        "reading_pages",
        pages_read=0,
        pages_total=total_pages,
    )

    # 1. Run open-source pdf.js reader + sheet graph when Node is available; gracefully fall back to pure Python.
    os_pages_by_key: dict[str, dict] = {}
    graph: dict[str, Any] = {
        "available": True,
        "sheets": [],
        "tables": [],
        "rooms": [],
        "unmatched_tags": [],
        "callouts": [],
        "revisions": [],
        "buildings": [],
        "notes": [],
        "tags": [],
    }
    pdf_only_files = [rf for rf in resolved_files if not str(rf["name"]).lower().endswith(".cad")]
    if pdf_only_files:
        try:
            os_out = os_reading.run(
                "read",
                {"files": [{"path": str(rf["path"]), "name": rf["name"]} for rf in pdf_only_files]},
            )
            os_pages = os_out.get("pages") or []
            dims: dict[str, tuple[float, float]] = {}
            for op in os_pages:
                k = _norm_key(op.get("key") or _sheet_key(op["file"], int(op.get("page") or 1)))
                os_pages_by_key[k] = op
                if op.get("width_px") and op.get("height_px"):
                    dims[k] = (float(op["width_px"]), float(op["height_px"]))
            raw_graph = os_out.get("graph")
            if isinstance(raw_graph, dict):
                converted = os_reading.to_fractions(raw_graph, dims)
                if isinstance(converted, dict):
                    graph.update(converted)
        except Exception:  # noqa: BLE001
            log.info("os_reading CLI unavailable or failed; using pure-Python local fallback", exc_info=True)

    # 2. Per-file / per-page reading via pdfdoc + free_reading + optional local ONNX OCR (or native cad_scene).
    pages_out: dict[str, dict] = {}
    sheet_index_out: dict[str, list[dict]] = {}
    scale_reads_map: dict[str, dict] = {}
    legends_files_out: dict[str, dict] = {}
    doors_out: dict[str, dict] = {}
    page_text_out: dict[str, list[str]] = {}
    page_blocks_out: dict[str, list[list]] = {}
    text_coverage_out: dict[str, dict] = {}
    ocr_docs: dict[str, dict] = {}

    pages_by_sheet: dict[str, dict] = {}
    lines_by_sheet: dict[str, list[dict]] = {}
    sha_by_sheet: dict[str, str] = {}
    sheet_no_by_key: dict[str, str | None] = {}
    cad_title_by_sheet: dict[str, str] = {}
    cad_scene_by_sheet: dict[str, dict] = {}
    visual_words_by_sheet: dict[str, tuple[list, float, float]] = {}
    used_ocr_by_sheet: dict[str, bool] = {}
    img_frac_by_sheet: dict[str, float] = {}
    all_sheet_ids: list[str] = []
    not_searched_sheets: list[str] = []

    ocr_models = local_spec_indexer.local_ocr_models()
    spec_active: dict[str, dict] = {}
    spec_generations: dict[str, dict] = {}
    extra_spec_books: list[dict] = []

    for f_idx, rf in enumerate(resolved_files):
        fname = rf["name"]
        sha = rf["sha256"]
        pdf_path: Path = rf["path"]
        is_cad_bundle = pdf_path.suffix.lower() == ".cad"
        cad_sheets_meta = _load_cad_meta_sheets(pdf_path)

        file_blocks_all: list[list] = []
        raw_page_info: list[dict] = []
        ocr_needed_pages: list[int] = []

        if is_cad_bundle:
            import cad_scene
            import sheet_image

            manifest = cad_scene.read_cad_manifest(pdf_path.parent, pdf_path.name)
            pcount = int(manifest.get("pages") or len(manifest.get("sheets") or []))
            for p_1based in range(1, pcount + 1):
                skey = _sheet_key(fname, p_1based)
                scene = cad_scene.load_cad_scene(pdf_path.parent, skey)
                cad_scene_by_sheet[skey] = scene
                v_words, _cad_lines, raw_blks_tuples, w, h = sheet_image.cad_scene_words_and_lines(scene)
                raw_blks = [list(b) for b in raw_blks_tuples]
                file_blocks_all.append(raw_blks)
                raw_page_info.append({
                    "page": p_1based,
                    "skey": skey,
                    "w": w,
                    "h": h,
                    "rot": 0,
                    "words": v_words,
                    "img_frac": 0.0,
                    "origin": "text",
                    "confs": None,
                })
                pages_done += 1
                _report_progress(
                    on_progress,
                    pages_done,
                    max(1, total_pages),
                    "reading_pages",
                    pages_read=pages_done,
                    pages_total=total_pages,
                    file_sha=sha,
                    file_pages_read=p_1based,
                )
        else:
            with pdfdoc.open_pdf(pdf_path) as doc:
                pcount = int(doc.page_count)
                for p_1based in range(1, pcount + 1):
                    page = doc[p_1based - 1]
                    rect = pdfdoc.page_rect(page)
                    w, h = max(1.0, float(rect.width)), max(1.0, float(rect.height))
                    rot = local_spec_indexer._snap_rotation(int(getattr(page, "rotation", 0) or 0))
                    v_words, vw, vh = free_reading._visual_words(page)
                    if vw > 0 and vh > 0:
                        w, h = float(vw), float(vh)
                    raw_blks = [list(b) for b in pdfdoc.blocks(page)]
                    # Estimate image coverage fraction from image blocks or pdf.js picture regions.
                    skey = _sheet_key(fname, p_1based)
                    img_area = 0.0
                    for b in raw_blks:
                        if len(b) >= 7 and int(b[6] or 0) != 0:
                            img_area += max(0.0, float(b[2]) - float(b[0])) * max(0.0, float(b[3]) - float(b[1]))
                    os_pg = os_pages_by_key.get(skey) or {}
                    pics = (os_pg.get("index") or {}).get("pictures")
                    if img_area <= 0.0 and isinstance(pics, list):
                        for pr in pics:
                            if isinstance(pr, (list, tuple)) and len(pr) == 4:
                                img_area += max(0.0, float(pr[2]) - float(pr[0])) * max(0.0, float(pr[3]) - float(pr[1]))
                    img_frac = min(1.0, img_area / max(1.0, w * h))
                    if not v_words and not os_pg.get("spans") and img_frac == 0.0:
                        img_frac = 0.0

                    # Fallback to pdf.js spans if pdfdoc returned no words on a text page.
                    if not v_words and os_pg.get("spans"):
                        wpx = max(1.0, float(os_pg.get("width_px") or (w * 2.0)))
                        hpx = max(1.0, float(os_pg.get("height_px") or (h * 2.0)))
                        for sp_i, sp in enumerate(os_pg["spans"]):
                            stxt = str(sp.get("str") or "").strip()
                            if stxt:
                                v_words.append((
                                    float(sp["x0"]) / wpx * w,
                                    float(sp["y0"]) / hpx * h,
                                    float(sp["x1"]) / wpx * w,
                                    float(sp["y1"]) / hpx * h,
                                    stxt,
                                    sp_i,
                                    0,
                                ))

                    if not v_words:
                        ocr_needed_pages.append(p_1based)

                    file_blocks_all.append(raw_blks)
                    raw_page_info.append({
                        "page": p_1based,
                        "skey": skey,
                        "w": w,
                        "h": h,
                        "rot": rot,
                        "words": v_words,
                        "img_frac": img_frac,
                        "origin": "text",
                        "confs": None,
                    })
                    pages_done += 1
                    _report_progress(
                        on_progress,
                        pages_done,
                        max(1, total_pages),
                        "reading_pages",
                        pages_read=pages_done,
                        pages_total=total_pages,
                        file_sha=sha,
                        file_pages_read=p_1based,
                    )

        # Optional local ONNX OCR when a page has zero native/SHX words and local models exist on disk.
        if ocr_needed_pages and ocr_models is not None:
            try:
                import os_ocr
                ocr_res = os_ocr.read_pages(str(pdf_path), ocr_needed_pages, model_paths=ocr_models)
            except Exception:  # noqa: BLE001
                ocr_res = {}
            for pinfo in raw_page_info:
                pno_1 = pinfo["page"]
                if not pinfo["words"] and pno_1 in ocr_res:
                    owords = ocr_res.get(pno_1) or []
                    converted_w = []
                    confs = []
                    clean_ocr_words = []
                    for wi, ow in enumerate(owords):
                        otxt = str(ow.get("text") or "").strip()
                        obb = ow.get("bbox")
                        if not otxt or not isinstance(obb, (list, tuple)) or len(obb) != 4:
                            continue
                        x0, y0, x1, y1 = float(obb[0]), float(obb[1]), float(obb[2]), float(obb[3])
                        conf = float(ow.get("conf") if ow.get("conf") is not None else 0.9)
                        converted_w.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), otxt, wi, 0))
                        confs.append(conf)
                        clean_ocr_words.append({"text": otxt, "bbox": [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], "conf": conf})
                    if converted_w:
                        pinfo["words"] = converted_w
                        pinfo["origin"] = "ocr"
                        pinfo["confs"] = confs
                        skey = pinfo["skey"]
                        safe_ocr_name = re.sub(r"[^A-Za-z0-9._-]", "_", skey) + ".json"
                        ocr_docs[safe_ocr_name] = {
                            "sheet_id": skey,
                            "w": pinfo["w"],
                            "h": pinfo["h"],
                            "words": clean_ocr_words,
                        }
                        # Synthesize page_blocks for OCR-read scanned page so served_reading.blocks/plain_text see it.
                        synth_blks = []
                        for bi, (bx0, by0, bx1, by1, btxt) in enumerate(local_spec_indexer._ocr_words_to_blocks(clean_ocr_words)):
                            synth_blks.append([bx0, by0, bx1, by1, btxt + "\n", bi, 0])
                        file_blocks_all[pno_1 - 1] = synth_blks

        file_pages_rows: list[dict] = []
        file_texts: list[str] = []
        file_cov_pages: dict[str, dict] = {}
        spec_mark_pages = 0
        non_empty_pages = 0

        for pinfo in raw_page_info:
            p_1based = pinfo["page"]
            skey = pinfo["skey"]
            w, h, rot = pinfo["w"], pinfo["h"], pinfo["rot"]
            v_words = pinfo["words"]
            used_ocr = pinfo["origin"] == "ocr"
            os_pg = os_pages_by_key.get(skey) or {}

            items, item_sources, item_confs, lines, line_dicts = _build_items_and_lines(
                v_words, w, h, source_kind="ocr" if used_ocr else "text", confidences=pinfo["confs"]
            )
            sheet_no, sheet_no_bbox = _detect_sheet_number(os_pg.get("sheet_number"), items, line_dicts)
            cad_sh = (
                cad_sheets_meta[p_1based - 1]
                if 0 <= p_1based - 1 < len(cad_sheets_meta) and isinstance(cad_sheets_meta[p_1based - 1], dict)
                else {}
            )
            cad_sc = cad_scene_by_sheet.get(skey) or {}
            cad_sno = str(cad_sc.get("sheet_no") or cad_sh.get("sheet_no") or "").strip()
            if cad_sno and _is_valid_sheet_no_token(cad_sno):
                if (
                    not sheet_no
                    or not _in_title_block_box(sheet_no_bbox)
                    or (_is_structured_sheet_no(cad_sno) and not _is_structured_sheet_no(sheet_no))
                    or _is_short_bare_sheet_no(sheet_no)
                ):
                    sheet_no = cad_sno.upper()
                    sheet_no_bbox = _find_sheet_no_bbox(sheet_no, items, line_dicts) or sheet_no_bbox
            cad_t = str(cad_sc.get("sheet_title") or cad_sh.get("sheet_title") or "").strip()
            if cad_t:
                cad_title_by_sheet[skey] = cad_t
            scale_obj, scale_why = _detect_page_scale(os_pg.get("detected_scale"), line_dicts)
            if scale_obj is None and cad_sc:
                cad_u = cad_sc.get("units") or {}
                cad_vp = cad_sc.get("viewport") or {}
                cad_upp = float(cad_vp.get("units_per_px") or 0.0)
                if cad_upp > 0 and (cad_u.get("verified") or cad_u.get("scale_hint")):
                    cad_lbl = str(cad_u.get("scale_hint") or f"CAD ({cad_u.get('code') or 'mm'})").strip()
                    scale_obj = {"label": cad_lbl, "upp": cad_upp, "source": "cad", "verified": bool(cad_u.get("verified"))}
                    scale_why = "CAD $INSUNITS & geometry"

            if scale_obj and scale_obj.get("label"):
                lbl = scale_obj["label"]
                upp_val = scale_obj.get("upp") or scale_labels.label_upp(lbl)
                is_cad_scale = scale_obj.get("source") == "cad"
                scale_reads_map[f"{sha}:{p_1based - 1}"] = {
                    "label": lbl,
                    "source": "cad" if is_cad_scale else "plan",
                    "why": scale_why,
                    "ft_per_pt": (upp_val * 2.0) if upp_val else scale_labels.NOTE_SCALES.get(lbl),
                    "upp": upp_val,
                    "dims": {"measured": len([e for e in cad_sc.get("entities") or [] if e.get("type") == "DIMENSION"]) if is_cad_scale else 0, "agree": 0},
                    "verified": bool(scale_obj.get("verified")),
                    "printed": not is_cad_scale,
                }
            else:
                scale_reads_map[f"{sha}:{p_1based - 1}"] = None

            spans_out = []
            if os_pg.get("spans") and not used_ocr:
                wpx = max(1.0, float(os_pg.get("width_px") or (w * 2.0)))
                hpx = max(1.0, float(os_pg.get("height_px") or (h * 2.0)))
                for sp in os_pg["spans"]:
                    sx0, sy0 = _clamp01(float(sp["x0"]) / wpx), _clamp01(float(sp["y0"]) / hpx)
                    sx1, sy1 = _clamp01(float(sp["x1"]) / wpx), _clamp01(float(sp["y1"]) / hpx)
                    spans_out.append([
                        str(sp.get("str") or ""),
                        round(sx0, 6),
                        round(sy0, 6),
                        round(max(0.0, sx1 - sx0), 6),
                        round(max(0.0, sy1 - sy0), 6),
                        int(sp.get("rot") or 0),
                    ])
            else:
                for it in items:
                    spans_out.append([
                        it[0],
                        it[1],
                        it[2],
                        round(max(0.0, it[3] - it[1]), 6),
                        round(max(0.0, it[4] - it[2]), 6),
                        0,
                    ])

            has_items = bool(items)
            has_text = has_items or is_cad_bundle
            raw_joined = "\n".join(ld["text"] for ld in line_dicts)
            if has_items:
                non_empty_pages += 1
                if spec_sniff._marks(raw_joined):
                    spec_mark_pages += 1
            file_texts.append(re.sub(r"\s+", " ", raw_joined).strip().upper())

            page_row: dict[str, Any] = {
                "page": p_1based,
                "w": w,
                "h": h,
                "rotation": rot,
                "has_text": has_text,
                **({"is_cad": True} if is_cad_bundle else {}),
                "shx_labels": 0,
                "sheet_no": sheet_no,
                **({"sheet_no_bbox": sheet_no_bbox} if sheet_no_bbox else {}),
                "scale": scale_obj,
                "items": items,
                "item_sources": item_sources,
                "item_confidences": item_confs,
                "lines": lines,
                "spans": spans_out,
                "reading": {
                    "engines": [
                        {
                            "engine": "local_ocr" if used_ocr else "local_text",
                            "version": "1.0",
                            "mode": "on",
                            "status": "read" if has_text else "blank",
                        }
                    ]
                },
            }
            file_pages_rows.append(page_row)
            pages_by_sheet[skey] = page_row
            lines_by_sheet[skey] = line_dicts
            sha_by_sheet[skey] = sha
            sheet_no_by_key[skey] = sheet_no
            visual_words_by_sheet[skey] = (v_words, w, h)
            used_ocr_by_sheet[skey] = used_ocr
            img_frac_by_sheet[skey] = 0.0 if is_cad_bundle else pinfo["img_frac"]
            all_sheet_ids.append(skey)
            if not has_text:
                not_searched_sheets.append(skey)

            n_chars = sum(len(it[0]) for it in items)
            file_cov_pages[str(p_1based)] = {
                "scanned": False if is_cad_bundle else (not has_text),
                "image_fraction": 0.0 if is_cad_bundle else round(pinfo["img_frac"], 4),
                "text_chars": n_chars,
                "text_objects": len(items),
                "unread_fraction": 0.0 if is_cad_bundle else (round(pinfo["img_frac"], 4) if not has_text else 0.0),
            }

        pages_out[sha] = {"pages": file_pages_rows}
        page_text_out[sha] = file_texts
        page_blocks_out[sha] = file_blocks_all
        text_coverage_out[sha] = {"version": text_coverage.COVERAGE_VERSION, "pages": file_cov_pages}

        # Check if this file is also (or actually) a specification book!
        role_info = spec_roles.describe(rf)
        is_spec_book = role_info["role"] in ("specification", "mixed") or (
            role_info["role"] == "unknown"
            and spec_mark_pages >= 1
            and spec_mark_pages * 2 >= max(1, non_empty_pages)
        )
        if is_spec_book:
            try:
                gen = local_spec_indexer.build_spec_generation(project_id, project_dir, rf)
                dumped_gen = gen.model_dump(mode="json")
                spec_active[sha] = {"generation_id": gen.id}
                spec_generations[sha] = {gen.id: {"sha256": sha, "generation": dumped_gen}}
                extra_spec_books.append(_spec_book_summary_from_generation(gen, rf))
            except Exception:  # noqa: BLE001
                log.warning("local spec generation inside drawings pass failed for %s", fname, exc_info=True)

    # 2.5. AI Vision indexing (default whenever signed into Google/Claude AI; opt-out via OTP_VISION_INDEX=0).
    vision_by_sheet: dict[str, dict[str, Any]] = {}
    vision_titles_by_sheet: dict[str, str] = {}
    if resolved_files and _vision_indexing_enabled():
        cache_dir = _vision_cache_dir(project_dir)
        # Preload any already-cached Vision reads (zero API cost) so cached sheet_no/title always win over callout typos.
        for skey_c, pr_c in pages_by_sheet.items():
            sha_c = sha_by_sheet.get(skey_c, "")
            if not sha_c:
                continue
            cached_v = _read_vision_cache_from_dir(cache_dir, sha_c, int(pr_c.get("page") or 1), skey=skey_c)
            if isinstance(cached_v, dict):
                vision_by_sheet[skey_c] = cached_v

        vision_targets = _select_vision_pages(resolved_files, pages_out, lines_by_sheet, img_frac_by_sheet)
        if vision_targets:
            vision_total = len(vision_targets)
            vision_done = 0
            _report_progress(on_progress, 0, vision_total, "ai_vision_indexing")
            import ai_features
            max_workers = ai_features.vision_concurrency(vision_total, env_var="OTP_VISION_INDEX_CONCURRENCY")

            def _run_one(target: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
                try:
                    data = _vision_index_sheet(
                        target["pdf_path"],
                        target["page"],
                        target["w"],
                        target["h"],
                        target["skey"],
                        target["sha"],
                        cache_dir,
                    )
                    return target["skey"], data
                except Exception:  # noqa: BLE001
                    log.warning("AI vision plan indexing failed for %s; keeping local read", target["skey"], exc_info=True)
                    return target["skey"], None

            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="vision-plan-idx") as pool:
                futures = [pool.submit(_run_one, t) for t in vision_targets]
                try:
                    for fut in as_completed(futures):
                        skey_v, vdata = fut.result()
                        if isinstance(vdata, dict):
                            vision_by_sheet[skey_v] = vdata
                        vision_done += 1
                        _report_progress(on_progress, vision_done, vision_total, "ai_vision_indexing")
                except BaseException:
                    for fut in futures:
                        fut.cancel()
                    raise

        if vision_by_sheet:
            # Merge AI Vision sheet numbers, titles, scales, and reading status back into page records.
            for skey_v, vdata in vision_by_sheet.items():
                pr = pages_by_sheet.get(skey_v)
                if not pr:
                    continue
                sha_v = sha_by_sheet.get(skey_v, "")
                p_1based = int(pr.get("page") or 1)
                v_sno = _valid_vision_sheet_no(vdata.get("sheet_no"))
                if v_sno and not _PAGE_PLACEHOLDER_RE.match(v_sno):
                    v_sno_norm = v_sno.upper() if _SHEET_NO_RE.match(v_sno) else v_sno
                    pr["sheet_no"] = v_sno_norm
                    sheet_no_by_key[skey_v] = v_sno_norm
                    v_bbox = _find_sheet_no_bbox(v_sno_norm, pr.get("items") or [], lines_by_sheet.get(skey_v) or [])
                    if v_bbox:
                        pr["sheet_no_bbox"] = v_bbox
                    else:
                        pr.pop("sheet_no_bbox", None)
                v_title = _clean_sheet_title(vdata.get("sheet_title"), pr.get("sheet_no"))
                if v_title:
                    vision_titles_by_sheet[skey_v] = v_title

                v_scale_raw = str(vdata.get("scale") or "").strip()
                v_where = str(vdata.get("scale_where") or "").strip()
                norm_views: list[dict[str, Any]] = []
                for sv in vdata.get("scale_views") or []:
                    if not isinstance(sv, dict):
                        continue
                    sv_lbl, sv_upp = scale_labels.vision_scale_upp(sv.get("scale"))
                    if not sv_lbl or not sv_upp:
                        continue
                    sv_box = _clamp_bbox_norm(sv.get("bbox"))
                    norm_views.append({
                        "title": str(sv.get("title") or "").strip(),
                        "label": sv_lbl,
                        "upp": sv_upp,
                        "is_plan": bool(sv.get("is_plan")) or bool(
                            sv.get("title")
                            and scale_labels.PLAN_TITLE.search(str(sv.get("title")))
                            and not scale_labels.NOT_PLAN.search(str(sv.get("title")))
                        ),
                        **({"bounds_norm": sv_box} if sv_box else {}),
                    })

                canon_label, canon_upp = scale_labels.vision_scale_upp(v_scale_raw)
                distinct_view_labels = list(dict.fromkeys(v["label"] for v in norm_views))
                multi_views = len(distinct_view_labels) > 1
                is_nts = bool(vdata.get("is_not_to_scale")) or scale_labels.is_nts_text(v_scale_raw)

                if not canon_label and len(distinct_view_labels) == 1:
                    canon_label = norm_views[0]["label"]
                    canon_upp = norm_views[0]["upp"]
                    v_where = v_where or norm_views[0].get("title") or ""
                elif not canon_label and norm_views:
                    plan_vs = [v for v in norm_views if v["is_plan"]]
                    if len({v["label"] for v in plan_vs}) == 1:
                        canon_label = plan_vs[0]["label"]
                        canon_upp = plan_vs[0]["upp"]
                        v_where = v_where or plan_vs[0].get("title") or ""

                if is_nts and not norm_views and not canon_label:
                    pr["not_to_scale"] = True
                    scale_reads_map[f"{sha_v}:{p_1based - 1}"] = None
                elif canon_label and canon_upp:
                    # Override missing or unverified local scale so AI Vision wins on SHX/metric/scanned sheets.
                    pr["not_to_scale"] = False
                    pr["scale"] = {
                        "label": canon_label,
                        "upp": canon_upp,
                        "source": "ai_vision",
                        **({"multi": True} if multi_views else {}),
                    }
                    view_title = v_where or (norm_views[0]["title"] if len(norm_views) == 1 else "")
                    why = f"AI Vision read {canon_label}" + (f" from {v_where}" if v_where else " from sheet image")
                    scale_reads_map[f"{sha_v}:{p_1based - 1}"] = {
                        "label": canon_label,
                        "source": "ai_vision",
                        "why": why,
                        "where": v_where,
                        "view_title": view_title,
                        "ft_per_pt": canon_upp * scale_labels.PX_PER_PT,
                        "upp": canon_upp,
                        "dims": {"measured": 0, "agree": 0},
                        "verified": False,
                        "printed": True,
                        "ai": True,
                        **({"multi": True} if multi_views else {}),
                        **({"views": norm_views} if norm_views else {}),
                    }
                elif multi_views and norm_views:
                    scale_reads_map[f"{sha_v}:{p_1based - 1}"] = {
                        "label": norm_views[0]["label"],
                        "source": "ai_vision",
                        "why": f"AI Vision found {len(distinct_view_labels)} view scales on this sheet",
                        "where": v_where,
                        "view_title": norm_views[0]["title"],
                        "ft_per_pt": norm_views[0]["upp"] * scale_labels.PX_PER_PT,
                        "upp": norm_views[0]["upp"],
                        "dims": {"measured": 0, "agree": 0},
                        "verified": False,
                        "printed": True,
                        "ai": True,
                        "multi": True,
                        "views": norm_views,
                    }

                engines = (pr.setdefault("reading", {})).setdefault("engines", [])
                engines.append({"engine": "ai_vision", "version": "1.0", "mode": "on", "status": "read"})
                if not pr.get("has_text") and (
                    vdata.get("tables")
                    or v_sno
                    or v_title
                    or canon_label
                    or norm_views
                    or vdata.get("level_markers")
                    or vdata.get("grid_bubbles")
                ):
                    pr["has_text"] = True
                    if skey_v in not_searched_sheets:
                        not_searched_sheets.remove(skey_v)

    # 3. Enrich sheet graph: tables (text_tables + drawing index tables + AI Vision tables), sheets, rooms, tags, callouts, source_links.
    sched_total = max(1, len(visual_words_by_sheet))
    _report_progress(on_progress, 0, sched_total, "extracting_schedules")

    existing_tables: list[dict] = [
        _normalize_table(t, sheet_no_by_key)
        for t in (graph.get("tables") or [])
        if isinstance(t, dict) and t.get("sheet")
    ]

    for s_idx, (skey, (v_words, w, h)) in enumerate(visual_words_by_sheet.items()):
        _report_progress(on_progress, s_idx + 1, sched_total, "extracting_schedules")
        if not v_words:
            continue
        extra_tbls = [
            _normalize_table(c, sheet_no_by_key)
            for c in (tables_on_page(v_words, w, h, skey) + _drawing_index_tables_on_page(v_words, w, h, skey))
        ]
        # Fence side-by-side schedules so a left-hand schedule does not absorb a right-hand schedule's columns.
        for norm_cand in extra_tbls:
            tb_box = (norm_cand.get("title") or {}).get("bbox")
            reg = norm_cand.get("region")
            if not (isinstance(tb_box, list) and len(tb_box) == 4 and isinstance(reg, list) and len(reg) == 4):
                continue
            right_stops = [
                other_tb[0]
                for other in extra_tbls
                if other is not norm_cand
                and _canonical(_table_title_str(other)) != _canonical(_table_title_str(norm_cand))
                and isinstance((other_tb := (other.get("title") or {}).get("bbox")), list)
                and len(other_tb) == 4
                and other_tb[0] > tb_box[2] + 0.01
                and other_tb[1] <= reg[3]
                and (other.get("region") or other_tb)[3] >= tb_box[1]
            ]
            if right_stops:
                fence_x = min(right_stops) - 0.005
                kept_headers: list[str] = []
                trimmed_rows: list[dict] = []
                for row in norm_cand.get("rows") or []:
                    new_cells = {
                        col: cell
                        for col, cell in (row.get("cells") or {}).items()
                        if not (isinstance(cell, dict) and isinstance(cell.get("bbox"), list) and cell["bbox"][0] >= fence_x)
                    }
                    for col in norm_cand.get("headers") or []:
                        if col in new_cells and col not in kept_headers:
                            kept_headers.append(col)
                    if new_cells:
                        first_col = kept_headers[0] if kept_headers else next(iter(new_cells))
                        rkey = (new_cells.get(first_col) or {}).get("text") or row.get("key") or ""
                        if str(rkey).strip():
                            trimmed_rows.append({**row, "key": str(rkey).strip(), "cells": new_cells})
                if trimmed_rows and kept_headers:
                    xs = [c["bbox"][0] for r in trimmed_rows for c in r["cells"].values() if isinstance(c.get("bbox"), list)] + [
                        c["bbox"][2] for r in trimmed_rows for c in r["cells"].values() if isinstance(c.get("bbox"), list)
                    ]
                    ys = [c["bbox"][3] for r in trimmed_rows for c in r["cells"].values() if isinstance(c.get("bbox"), list)]
                    norm_cand["headers"] = kept_headers
                    norm_cand["columns"] = kept_headers
                    norm_cand["rows"] = trimmed_rows
                    if xs and ys:
                        norm_cand["region"] = [min(xs + [tb_box[0]]), tb_box[1], max(xs + [tb_box[2]]), max(ys + [tb_box[3]])]

        for norm_cand in extra_tbls:
            cand_title = _canonical(_table_title_str(norm_cand))
            dup = False
            for idx_et, et in enumerate(existing_tables):
                if et["sheet"] != norm_cand["sheet"]:
                    continue
                et_title = _canonical(_table_title_str(et))
                titles_conflict = bool(cand_title and et_title and cand_title != et_title)
                if not titles_conflict and (
                    (cand_title and cand_title == et_title) or _boxes_overlap(et.get("region"), norm_cand.get("region"))
                ):
                    if len(norm_cand.get("rows") or []) > len(et.get("rows") or []):
                        existing_tables[idx_et] = norm_cand
                    dup = True
                    break
            if not dup:
                existing_tables.append(norm_cand)

    # Merge AI Vision tables: prefer vision extraction over overlapping/same-title local tables when equal or richer.
    for skey_v, vdata in vision_by_sheet.items():
        v_words, w, h = visual_words_by_sheet.get(skey_v, ([], 1.0, 1.0))
        for raw_vt in vdata.get("tables") or []:
            norm_vt = _vision_table_to_graph_table(raw_vt, skey_v, v_words, w, h, sheet_no_by_key)
            if not norm_vt:
                continue
            vt_title = _canonical(_table_title_str(norm_vt))
            dup = False
            for idx_et, et in enumerate(existing_tables):
                if et["sheet"] != norm_vt["sheet"]:
                    continue
                et_title = _canonical(_table_title_str(et))
                titles_conflict = bool(vt_title and et_title and vt_title != et_title)
                if not titles_conflict and (
                    (vt_title and vt_title == et_title) or _boxes_overlap(et.get("region"), norm_vt.get("region"))
                ):
                    is_both_idx = (
                        (et.get("schedule_type") == "drawing-index" or sheet_set.is_drawing_index_title(_table_title_str(et)))
                        and (norm_vt.get("schedule_type") == "drawing-index" or sheet_set.is_drawing_index_title(_table_title_str(norm_vt)))
                    )
                    if is_both_idx:
                        et_keys = {_norm_sheet_no(r.get("key")) for r in (et.get("rows") or []) if r.get("key")}
                        vt_keys = {_norm_sheet_no(r.get("key")) for r in (norm_vt.get("rows") or []) if r.get("key")}
                        overlap_keys = len(et_keys & vt_keys)
                        if vt_keys and (
                            not _boxes_overlap(et.get("region"), norm_vt.get("region"))
                            or overlap_keys * 2 < min(len(et_keys or vt_keys), len(vt_keys))
                        ):
                            merged_rows = list(et.get("rows") or [])
                            seen_k = set(et_keys)
                            for vr in norm_vt.get("rows") or []:
                                vk = _norm_sheet_no(vr.get("key"))
                                if vk and vk not in seen_k:
                                    seen_k.add(vk)
                                    merged_rows.append(vr)
                            et["rows"] = merged_rows
                            er, nr = et.get("region"), norm_vt.get("region")
                            if isinstance(er, list) and len(er) == 4 and isinstance(nr, list) and len(nr) == 4:
                                et["region"] = [min(er[0], nr[0]), min(er[1], nr[1]), max(er[2], nr[2]), max(er[3], nr[3])]
                            dup = True
                            break
                    if (
                        len(norm_vt.get("rows") or []) >= len(et.get("rows") or [])
                        or len(norm_vt.get("headers") or []) > len(et.get("headers") or [])
                    ):
                        existing_tables[idx_et] = norm_vt
                    dup = True
                    break
            if not dup:
                existing_tables.append(norm_vt)

    graph["tables"] = existing_tables
    graph["available"] = True
    graph["vision_used"] = bool(vision_by_sheet)
    graph["vision_indexed_sheets"] = len(vision_by_sheet)

    # Collect drawing-index titles and scales so sheet_index & unscaled pages get metadata from cover indexes.
    drawing_index_titles: dict[str, str] = {}
    drawing_index_scales: dict[str, str] = {}
    drawing_index_entries: list[dict] = []
    seen_idx_keys: set[str] = set()
    for tbl in graph["tables"]:
        if sheet_set.is_drawing_index_title(_table_title_str(tbl)) or tbl.get("schedule_type") == "drawing-index":
            for r in tbl.get("rows") or []:
                cells = r.get("cells") or {}
                raw_key = str(r.get("key") or "").strip()
                if not raw_key or _VISION_ORDINAL_VALUE_RE.match(raw_key):
                    raw_key = ""
                    for hname, cell in cells.items():
                        if not (isinstance(cell, dict) and cell.get("text")):
                            continue
                        if re.search(
                            r"KODE\s*GAMBAR|NO\.?\s*GAMBAR|NOMOR\s*GAMBAR|SHEET(?:\s*NO\.?|\s*NUMBER)?|"
                            r"DWG(?:\s*NO\.?|\s*CODE)?|DRAWING(?:\s*CODE|\s*NO\.?|\s*NUMBER)?",
                            str(hname),
                            re.I,
                        ):
                            cand_k = str(cell["text"]).strip()
                            if _is_valid_sheet_no_token(cand_k):
                                raw_key = cand_k
                                break
                rk = _norm_sheet_no(raw_key)
                if not rk:
                    continue
                row_title = ""
                row_scale = ""
                for hname, cell in cells.items():
                    if not (isinstance(cell, dict) and cell.get("text")):
                        continue
                    ctext = str(cell["text"]).strip()
                    if re.search(r"TITLE|DESCRIPTION|JUDUL|NAMA|NAME|COL2", str(hname), re.I):
                        if not row_title:
                            row_title = ctext
                    elif re.search(r"SCALE|SKALA", str(hname), re.I):
                        if not row_scale:
                            row_scale = ctext
                if row_title:
                    m_sc = _INDEX_TRAILING_SCALE_RE.search(row_title)
                    if m_sc:
                        stripped = row_title[: m_sc.start()].strip(" -–—:")
                        if stripped:
                            if not row_scale:
                                row_scale = m_sc.group(0).strip()
                            row_title = stripped
                if row_title:
                    drawing_index_titles.setdefault(rk, row_title)
                if row_scale:
                    drawing_index_scales.setdefault(rk, row_scale)
                if rk not in seen_idx_keys:
                    seen_idx_keys.add(rk)
                    parsed_idx = sheetmeta.parse_number(raw_key) if raw_key else {}
                    disc_idx = (
                        parsed_idx.get("discipline")
                        or inventory.discipline_of_words(row_title)
                        or inventory.discipline_of_words(_table_title_str(tbl))
                    )
                    bbs = [
                        c["bbox"]
                        for c in cells.values()
                        if isinstance(c, dict) and isinstance(c.get("bbox"), list) and len(c["bbox"]) == 4
                    ]
                    ebbox = (
                        [min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs)]
                        if bbs
                        else None
                    )
                    drawing_index_entries.append({
                        "number": raw_key.upper() if _is_valid_sheet_no_token(raw_key) else raw_key,
                        "title": re.sub(r"\s+", " ", row_title).strip()[:120],
                        "group": _table_title_str(tbl)[:60],
                        "discipline": disc_idx,
                        "listed_on": str(r.get("sheet") or tbl.get("sheet") or ""),
                        **({"bbox_norm": [round(v, 5) for v in ebbox]} if ebbox else {}),
                    })

    # Apply drawing-index SKALA/SCALE fallback for pages that still lack a scale and are not NTS.
    for rf in resolved_files:
        sha = rf["sha256"]
        for pr in pages_out[sha]["pages"]:
            if pr.get("scale") or pr.get("not_to_scale"):
                continue
            rk = _norm_sheet_no(pr.get("sheet_no"))
            if not rk or rk not in drawing_index_scales:
                continue
            canon_lbl, canon_upp = scale_labels.vision_scale_upp(drawing_index_scales[rk])
            if not canon_lbl or not canon_upp:
                continue
            p_1based = int(pr["page"])
            pr["scale"] = {"label": canon_lbl, "upp": canon_upp, "source": "drawing_index"}
            scale_reads_map[f"{sha}:{p_1based - 1}"] = {
                "label": canon_lbl,
                "source": "drawing_index",
                "why": f"Read from drawing index schedule ({canon_lbl})",
                "where": "drawing index table",
                "view_title": drawing_index_titles.get(rk, ""),
                "ft_per_pt": canon_upp * scale_labels.PX_PER_PT,
                "upp": canon_upp,
                "dims": {"measured": 0, "agree": 0},
                "verified": False,
                "printed": True,
                "ai": False,
            }

    # Populate sheet_index[sha] and legends.files[sha] now that tables and drawing_index_titles are ready.
    tables_by_sheet: dict[str, list[dict]] = defaultdict(list)
    for tbl in graph["tables"]:
        tables_by_sheet[tbl["sheet"]].append(tbl)

    sheet_index_by_sheet: dict[str, dict] = {}
    all_legend_entries: list[dict] = []
    for rf in resolved_files:
        fname, sha = rf["name"], rf["sha256"]
        sidx_rows: list[dict] = []
        file_leg_entries: list[dict] = []
        file_leg_titles: list[dict] = []
        p_rows = pages_out[sha]["pages"]
        cand_leg_pages = set(legend_index.candidate_pages(p_rows))

        for pr in p_rows:
            p_1based = int(pr["page"])
            skey = _sheet_key(fname, p_1based)
            local_title, strong_local_title = _extract_sheet_title_with_source(
                pr.get("sheet_no"),
                pr,
                lines_by_sheet.get(skey) or [],
                drawing_index_titles,
                tables_by_sheet.get(skey) or [],
            )
            raw_vision_title = _clean_sheet_title(vision_titles_by_sheet.get(skey), pr.get("sheet_no"))
            vision_title = (
                raw_vision_title
                if (raw_vision_title and not inventory.is_generic_title(raw_vision_title))
                else None
            )
            cad_title = _clean_sheet_title(cad_title_by_sheet.get(skey), pr.get("sheet_no"))
            clean_cad_title = (
                cad_title
                if (cad_title and not inventory.is_generic_title(cad_title))
                else None
            )
            title = (
                vision_title
                or (local_title if strong_local_title else None)
                or clean_cad_title
                or local_title
                or cad_title
                or raw_vision_title
            )
            used_ocr = used_ocr_by_sheet.get(skey, False)
            used_vision = skey in vision_by_sheet
            has_text = bool(pr.get("has_text"))
            read_by = (
                "ai_vision" if used_vision
                else (("ocr" if used_ocr else "text") if (pr.get("sheet_no") or has_text) else None)
            )
            vmeta = vision_by_sheet.get(skey) or {}
            srow = {
                "page": p_1based,
                "sheet_no": pr.get("sheet_no"),
                "title": title,
                "page_pt": [pr["w"], pr["h"]],
                "rotation": pr["rotation"],
                "read_by": read_by,
                "has_text": has_text,
                "image_frac": round(img_frac_by_sheet.get(skey, 0.0), 4),
                "rev_notes": [],
                **({"sheet_kind": vmeta["sheet_kind"]} if vmeta.get("sheet_kind") else {}),
                **({"floor_name": vmeta["floor_name"]} if vmeta.get("floor_name") else {}),
                **({"elevation_m": vmeta["elevation_m"]} if vmeta.get("elevation_m") is not None else {}),
                **({"ceiling_height_m": vmeta["ceiling_height_m"]} if vmeta.get("ceiling_height_m") is not None else {}),
                **({"level_markers": vmeta["level_markers"]} if vmeta.get("level_markers") else {}),
                **({"grid_bubbles": vmeta["grid_bubbles"]} if vmeta.get("grid_bubbles") else {}),
            }
            sidx_rows.append(srow)
            sheet_index_by_sheet[skey] = srow

            seen_leg_codes: set[str] = set()
            if p_1based in cand_leg_pages or any(
                re.search(r"\b(?:LEGEND|LEGENDA)\b", _table_title_str(t), re.I) for t in (tables_by_sheet.get(skey) or [])
            ):
                ents, lmeta = _extract_legends_for_sheet(skey, lines_by_sheet.get(skey) or [], tables_by_sheet.get(skey) or [])
                for ent in ents:
                    seen_leg_codes.add(_canonical(ent.get("code")))
                file_leg_entries.extend(ents)
                file_leg_titles.extend(lmeta)
                all_legend_entries.extend(ents)

            # Supplement legends extracted by AI Vision.
            v_legs = (vision_by_sheet.get(skey) or {}).get("legends") or []
            for vl in v_legs:
                if not isinstance(vl, dict):
                    continue
                code = str(vl.get("code") or vl.get("symbol") or "").strip()
                desc = str(vl.get("description") or vl.get("meaning") or vl.get("label") or "").strip()
                ck = _canonical(code)
                if not code or not desc or ck in seen_leg_codes:
                    continue
                seen_leg_codes.add(ck)
                ent = {
                    "sheet_id": skey,
                    "legend_title": str(vl.get("legend_title") or vl.get("legend") or "AI Vision Legend").strip() or "AI Vision Legend",
                    "kind": str(vl.get("kind") or "symbol").strip().lower() or "symbol",
                    "code": code,
                    "description": desc,
                    "swatch_bbox_norm": None,
                    "signature": {"type": "ai_vision"},
                    "text_bbox_norm": None,
                    "source": "ai_vision",
                }
                file_leg_entries.append(ent)
                all_legend_entries.append(ent)

        sheet_index_out[sha] = sidx_rows
        legends_files_out[sha] = {
            "name": fname,
            "version": legend_index.LEGEND_VERSION,
            "entries": file_leg_entries,
            "legends": file_leg_titles,
            "failures": [],
            "sheets_read": len(p_rows),
            "pages_considered": len(cand_leg_pages),
            "seconds": 0.0,
        }

    # Ensure graph["sheets"], graph["rooms"], graph["tags"], and graph["callouts"] are complete and normalized.
    os_sheets_map = {_norm_key(s.get("key") or ""): s for s in (graph.get("sheets") or []) if isinstance(s, dict) and s.get("key")}
    graph_sheets: list[dict] = []
    for skey in all_sheet_ids:
        existing_s = os_sheets_map.get(skey) or {}
        sno = sheet_no_by_key.get(skey)
        srow = sheet_index_by_sheet.get(skey) or {}
        vmeta = vision_by_sheet.get(skey) or {}
        parsed = sheetmeta.parse_number(sno or "") if sno else {}
        role = existing_s.get("role") or (
            vmeta.get("sheet_kind")
            or (
                "plan" if sheetmeta.sheet_type(parsed.get("sheet_type") or "", srow.get("title") or "") == "plans"
                else ("schedule" if tables_by_sheet.get(skey) else "unknown")
            )
        )
        graph_sheets.append({
            **existing_s,
            "key": skey,
            "role": role,
            "sheet_no": sno,
            "sheet_number": sno,
            "schedules": [_table_title_str(t) for t in (tables_by_sheet.get(skey) or []) if _table_title_str(t)],
            **({"sheet_kind": vmeta["sheet_kind"]} if vmeta.get("sheet_kind") else {}),
            **({"floor_name": vmeta["floor_name"]} if vmeta.get("floor_name") else {}),
            **({"elevation_m": vmeta["elevation_m"]} if vmeta.get("elevation_m") is not None else {}),
        })
    graph["sheets"] = graph_sheets

    # Supplement rooms & tags per page.
    existing_rooms = [
        {**r, "sheet": _norm_key(r.get("sheet") or "")}
        for r in (graph.get("rooms") or [])
        if isinstance(r, dict) and r.get("sheet")
    ]
    have_room_keys = {(r["sheet"], _canonical(r.get("tag") or r.get("number"))) for r in existing_rooms}
    for skey_v, vdata in vision_by_sheet.items():
        for vr in vdata.get("rooms") or []:
            if not isinstance(vr, dict):
                continue
            rtag = str(vr.get("tag") or vr.get("number") or "").strip()
            rname = str(vr.get("name") or "").strip()
            if not (rtag or rname):
                continue
            rk = (skey_v, _canonical(rtag or rname))
            if rk in have_room_keys:
                continue
            have_room_keys.add(rk)
            rbox = _clamp_bbox_norm(vr.get("bbox"))
            existing_rooms.append({
                "sheet": skey_v,
                "tag": rtag or rname,
                "number": rtag,
                "name": rname,
                **({"bbox": rbox} if rbox else {}),
                "source": "ai_vision",
            })
    graph_tags: list[dict] = [
        {**t, "sheet": _norm_key(t.get("sheet") or "")}
        for t in (graph.get("tags") or [])
        if isinstance(t, dict) and t.get("sheet")
    ]
    have_tag_boxes = {
        (t["sheet"], _canonical(t.get("text")), tuple(round(float(v), 3) for v in (t.get("bbox") or ())))
        for t in graph_tags
    }

    defined_row_keys = {
        _canonical(r.get("key"))
        for tbl in graph["tables"]
        for r in (tbl.get("rows") or [])
        if _canonical(r.get("key")) and len(_canonical(r.get("key"))) >= 2
    }

    for skey, (v_words, w, h) in visual_words_by_sheet.items():
        t_regions = [t["region"] for t in (tables_by_sheet.get(skey) or []) if isinstance(t.get("region"), list) and len(t["region"]) == 4]
        s_role = next((gs["role"] for gs in graph_sheets if gs["key"] == skey), "unknown")
        if s_role in ("plan", "unknown"):
            for extra_rm in _find_rooms_on_plan_page(skey, lines_by_sheet.get(skey) or [], t_regions):
                rk = (skey, _canonical(extra_rm["tag"]))
                if rk not in have_room_keys:
                    have_room_keys.add(rk)
                    existing_rooms.append(extra_rm)
        for tg in free_reading.tags_on_page(v_words, w, h, skey, t_regions):
            sig = (skey, _canonical(tg["text"]), tuple(round(float(v), 3) for v in tg["bbox"]))
            if sig not in have_tag_boxes:
                have_tag_boxes.add(sig)
                graph_tags.append({**tg, "key": _canonical(tg["text"]), "multiplier": 1})
        # Also pick up short tokens matching defined schedule keys (e.g. "VCT", "D1", "101").
        for it in pages_by_sheet[skey].get("items") or []:
            tok = str(it[0]).strip("()[]{},.;:")
            ck = _canonical(tok)
            if ck in defined_row_keys:
                bb = it[1:5]
                cx, cy = (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0
                in_tbl = any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in t_regions)
                sig = (skey, ck, tuple(round(float(v), 3) for v in bb))
                if sig not in have_tag_boxes:
                    have_tag_boxes.add(sig)
                    graph_tags.append({
                        "sheet": skey,
                        "text": tok.upper(),
                        "key": ck,
                        "bbox": bb,
                        "in_table": in_tbl,
                        "source": "local_indexer",
                        "multiplier": 1,
                    })

    graph["rooms"] = existing_rooms
    graph["tags"] = graph_tags

    # Resolve callout target_key against loaded sheet numbers.
    by_norm_no = {_norm_sheet_no(sno): sk for sk, sno in sheet_no_by_key.items() if sno}
    resolved_callouts = []
    for c in graph.get("callouts") or []:
        if not isinstance(c, dict):
            continue
        csheet = _norm_key(c.get("sheet") or "")
        tno = str(c.get("target_sheet") or "").strip().upper()
        tkey = by_norm_no.get(_norm_sheet_no(tno)) if tno else None
        resolved_callouts.append({
            **c,
            "sheet": csheet,
            "target_sheet": tno,
            "target_key": tkey,
            "resolved": bool(tkey),
            "same_sheet": bool(tkey and tkey == csheet),
        })
    graph["callouts"] = resolved_callouts

    # Build source_links over graph & pages.
    try:
        sl_pages = [
            {"key": skey, "page": pages_by_sheet[skey], "source_sha256": sha_by_sheet[skey]}
            for skey in all_sheet_ids
        ]
        graph["source_links"] = source_links.build(graph, sl_pages)
    except Exception:  # noqa: BLE001
        log.debug("source_links.build skipped", exc_info=True)

    # 4. Run WASM door-swing reader on plan sheets.
    door_total = max(1, sum(len(pages_out[rf["sha256"]]["pages"]) for rf in resolved_files))
    door_done = 0
    _report_progress(on_progress, 0, door_total, "reading_doors")
    scheduled_door_marks = {
        _canonical(r.get("key"))
        for tbl in graph["tables"]
        if re.search(r"\bDOOR\b", _table_title_str(tbl), re.I) or tbl.get("kind") == "door"
        for r in (tbl.get("rows") or [])
        if _canonical(r.get("key"))
    }
    doors_by_sheet: dict[str, dict] = {}
    for rf in resolved_files:
        fname, sha, pdf_path = rf["name"], rf["sha256"], rf["path"]
        file_door_pages: dict[str, dict] = {}
        for pr in pages_out[sha]["pages"]:
            p_1based = int(pr["page"])
            skey = _sheet_key(fname, p_1based)
            srow = sheet_index_by_sheet.get(skey) or {}
            v_titles = sheetmeta.view_titles(pr)
            try:
                if sheetmeta.is_ceiling_plan(srow.get("title") or "", *v_titles):
                    continue
                s_role = next((gs["role"] for gs in graph_sheets if gs["key"] == skey), "unknown")
                if s_role not in ("plan", "demolition", "unknown") and not pr.get("scale"):
                    continue
                sc_read = scale_reads_map.get(f"{sha}:{p_1based - 1}") or {}
                fpp = sc_read.get("ft_per_pt")
                dread = _read_placed_doors_for_page(
                    pdf_path,
                    p_1based,
                    float(pr["w"]),
                    float(pr["h"]),
                    float(fpp) if fpp else None,
                    pr.get("items") or [],
                    scheduled_door_marks,
                )
                if dread is not None and (dread.get("doors") or s_role == "plan" or fpp):
                    file_door_pages[str(p_1based)] = dread
                    doors_by_sheet[skey] = dread
            finally:
                door_done += 1
                _report_progress(on_progress, door_done, door_total, "reading_doors")
        doors_out[sha] = {
            "reader_version": doors_placed.READER_VERSION,
            "read": {
                "version": doors_placed.READER_VERSION,
                "sha256": sha,
                "name": fname,
                "pages": file_door_pages,
            },
        }

    # 5. Title-block plans_info, search_index, and Project Record.
    _report_progress(on_progress, 0, 1, "building_record")
    plans_info_data = _extract_plans_info_from_lines(all_sheet_ids, lines_by_sheet)

    search_units: list[dict] = []
    for tbl in graph["tables"]:
        tsheet = tbl["sheet"]
        ttitle = _table_title_str(tbl)
        pno = int(tsheet.rpartition("#")[2]) if "#" in tsheet and tsheet.rpartition("#")[2].isdigit() else 1
        srow = sheet_index_by_sheet.get(tsheet) or {}
        for r in tbl.get("rows") or []:
            rsheet = _norm_key(r.get("sheet") or tsheet)
            cells_flat = {
                str(k): str(v.get("text") if isinstance(v, dict) else v or "").strip()
                for k, v in (r.get("cells") or {}).items()
            }
            cells_flat = {k: v for k, v in cells_flat.items() if v}
            if not cells_flat:
                continue
            bboxes = [
                v["bbox"]
                for v in (r.get("cells") or {}).values()
                if isinstance(v, dict) and isinstance(v.get("bbox"), list) and len(v["bbox"]) == 4
            ]
            rbox = (
                [min(b[0] for b in bboxes), min(b[1] for b in bboxes), max(b[2] for b in bboxes), max(b[3] for b in bboxes)]
                if bboxes
                else tbl.get("region")
            )
            search_units.append({
                "kind": "schedule row",
                "head": ttitle,
                "text": " · ".join(f"{k}: {v}" for k, v in cells_flat.items()),
                "code": str(r.get("key") or ""),
                "cells": cells_flat,
                "sheet_id": rsheet,
                "page": pno,
                "sheet": srow.get("sheet_no") or "",
                "title": srow.get("title") or "",
                "bbox_norm": rbox,
                "place": rsheet,
            })

    for rm in graph["rooms"]:
        rsheet = rm["sheet"]
        pno = int(rsheet.rpartition("#")[2]) if "#" in rsheet and rsheet.rpartition("#")[2].isdigit() else 1
        srow = sheet_index_by_sheet.get(rsheet) or {}
        rtag = str(rm.get("tag") or rm.get("number") or "").strip()
        rname = str(rm.get("name") or "").strip()
        if rtag or rname:
            search_units.append({
                "kind": "room",
                "head": "ROOM",
                "text": f"{rtag} {rname}".strip(),
                "code": rtag,
                "sheet_id": rsheet,
                "page": pno,
                "sheet": srow.get("sheet_no") or "",
                "title": srow.get("title") or "",
                "bbox_norm": rm.get("bbox"),
                "place": rsheet,
            })

    for skey in all_sheet_ids:
        pno = int(skey.rpartition("#")[2]) if "#" in skey and skey.rpartition("#")[2].isdigit() else 1
        srow = sheet_index_by_sheet.get(skey) or {}
        for ld in lines_by_sheet.get(skey) or []:
            txt = str(ld.get("text") or "").strip()
            if len(txt) < 2:
                continue
            search_units.append({
                "kind": "sheet text",
                "head": "",
                "text": txt,
                "sheet_id": skey,
                "page": pno,
                "sheet": srow.get("sheet_no") or "",
                "title": srow.get("title") or "",
                "bbox_norm": ld.get("bbox"),
                "place": skey,
            })

    text_cov_by_sheet: dict[str, dict] = {}
    for rf in resolved_files:
        fname, sha = rf["name"], rf["sha256"]
        for p_str, cov in text_coverage_out[sha]["pages"].items():
            text_cov_by_sheet[_sheet_key(fname, int(p_str))] = text_coverage.judge(cov, pages_by_sheet.get(_sheet_key(fname, int(p_str))))

    record = _build_project_record(
        project_dir,
        graph=graph,
        pages_by_sheet=pages_by_sheet,
        sheet_index_by_sheet=sheet_index_by_sheet,
        scale_reads_map=scale_reads_map,
        sha_by_sheet=sha_by_sheet,
        legend_entries_list=all_legend_entries,
        doors_by_sheet=doors_by_sheet,
        plans_info_data=plans_info_data,
        text_cov_by_sheet=text_cov_by_sheet,
        extra_spec_books=extra_spec_books,
        drawing_index_entries=drawing_index_entries,
        trigger="read:plans",
    )

    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "drawings": {
            "pages": pages_out,
            "graph": {"graph": graph},
            "sheet_index": sheet_index_out,
            "scale_reads": {"reads": scale_reads_map, "unindexed": {}},
            "legends": {"version": legend_index.LEGEND_VERSION, "files": legends_files_out},
            "doors": doors_out,
            "page_text": page_text_out,
            "page_blocks": page_blocks_out,
            "plans_info": {"data": plans_info_data},
            "text_coverage": text_coverage_out,
        },
        "search_index": {
            "engine": "local-on-device-v1",
            "units": search_units,
            "searched": [s for s in all_sheet_ids if s not in not_searched_sheets],
            "not_searched": not_searched_sheets,
            "ocr": ocr_docs,
        },
        "record": record,
    }
    if spec_generations:
        result["specifications"] = {
            "active": spec_active,
            "generations": spec_generations,
        }
    _report_progress(on_progress, 1, 1, "done")
    return result


def refresh_record_locally(
    project_dir: Path,
    parts: set[str] | None = None,
    payload: dict | None = None,
) -> dict:
    """Rebuild the project record locally from stored index artifacts plus updated local inputs."""
    import legend_index
    import plan_index
    from project_record import inputs as rec_inputs, text_coverage

    _ = parts
    project_dir = Path(project_dir)
    project_meta = rec_inputs.project(project_dir)

    # Read stored graph directly (ungated) with fallback to inputs.graph.
    graph = plan_index._graph(project_dir)
    if not isinstance(graph, dict):
        g_path = rec_inputs._newest((project_dir / "index").glob("graph.v*.json.gz"))
        if g_path is not None:
            try:
                graph = (json.loads(gzip.decompress(g_path.read_bytes())) or {}).get("graph")
            except (OSError, ValueError, EOFError):
                graph = None
    graph = dict(graph or {"available": False, "tables": [], "sheets": [], "rooms": [], "tags": [], "callouts": []})

    pages_by_sheet: dict[str, dict] = {}
    sheet_index_by_sheet: dict[str, dict] = {}
    sha_by_sheet: dict[str, str] = {}
    doors_by_sheet: dict[str, dict] = {}
    text_cov_by_sheet: dict[str, dict] = {}

    for f in rec_inputs.plan_files(project_dir, project_meta):
        fname = str(f.get("name") or "")
        sha = str(f.get("sha256") or "")
        if not fname or not sha:
            continue
        p_rows = plan_index._pages_for(project_dir, sha)
        if p_rows is None:
            p_rows = rec_inputs.pages(project_dir, sha) or []
        s_titles = rec_inputs.sheet_titles(project_dir, sha)
        cov_measures, _ = text_coverage.source_measure(project_dir, fname, sha)

        # Load placed doors cache if present.
        best_door_doc = None
        best_ver = -1
        for dp in (project_dir / "index" / "door_reader").glob(f"{sha}.v*.json"):
            m = re.fullmatch(re.escape(sha) + r"\.v(\d+)\.json", dp.name)
            if m and int(m.group(1)) > best_ver:
                try:
                    best_door_doc = json.loads(dp.read_text())
                    best_ver = int(m.group(1))
                except (OSError, ValueError):
                    pass
        door_pages = (best_door_doc or {}).get("pages") if isinstance(best_door_doc, dict) else {}

        for pr in p_rows:
            p_1based = int(pr.get("page") or 1)
            skey = _sheet_key(fname, p_1based)
            pages_by_sheet[skey] = pr
            sha_by_sheet[skey] = sha
            if p_1based in s_titles:
                sheet_index_by_sheet[skey] = s_titles[p_1based]
            if isinstance(door_pages, dict) and str(p_1based) in door_pages:
                doors_by_sheet[skey] = door_pages[str(p_1based)]
            if cov_measures and p_1based in cov_measures:
                text_cov_by_sheet[skey] = text_coverage.judge(cov_measures[p_1based], pr)

    scale_reads_map, _ = rec_inputs.scale_reads(project_dir)
    leg_doc = legend_index._load(project_dir)
    legend_entries_list: list[dict] = []
    for lf in (leg_doc.get("files") or {}).values():
        if isinstance(lf, dict):
            legend_entries_list.extend(e for e in (lf.get("entries") or []) if isinstance(e, dict))

    plans_info_data: dict = {}
    pi_path = project_dir / "index" / "plans_info.json"
    if pi_path.is_file():
        try:
            saved_pi = json.loads(pi_path.read_text())
            if isinstance(saved_pi.get("data"), dict):
                plans_info_data = saved_pi["data"]
        except (OSError, ValueError):
            pass

    record = _build_project_record(
        project_dir,
        graph=graph,
        pages_by_sheet=pages_by_sheet,
        sheet_index_by_sheet=sheet_index_by_sheet,
        scale_reads_map=scale_reads_map,
        sha_by_sheet=sha_by_sheet,
        legend_entries_list=legend_entries_list,
        doors_by_sheet=doors_by_sheet,
        plans_info_data=plans_info_data,
        text_cov_by_sheet=text_cov_by_sheet,
        payload=payload,
        trigger="refresh",
    )
    return {"schema": RESULT_SCHEMA, "record": record}


# ── Local Served Query Engine (query_page_locally & query_job_locally) ────────────────────────────────────────────────


def _stored_or_live_ocr_words(path: Path, page_no: int) -> tuple[list[dict], float, float]:
    """Return (words [{text, bbox:[x0,y0,x1,y1], conf}], W_pt, H_pt) from retrieval/ocr cache or local ONNX OCR."""
    path = Path(path)
    if path.suffix.lower() == ".cad":
        import cad_scene
        import sheet_image

        skey = _sheet_key(path.name, page_no + 1)
        scene = cad_scene.load_cad_scene(path.parent, skey)
        v_words, _lines, _blks, w, h = sheet_image.cad_scene_words_and_lines(scene)
        return [
            {"text": str(wd[4]), "bbox": [float(wd[0]), float(wd[1]), float(wd[2]), float(wd[3])], "conf": 1.0}
            for wd in v_words
        ], w, h

    project_dir = path.parent.parent
    skey = _sheet_key(path.name, page_no + 1)
    try:
        from agent_v2 import retrieval
        ocr_file = retrieval.ocr_path(project_dir, skey)
        if ocr_file.is_file():
            doc = json.loads(ocr_file.read_text())
            if isinstance(doc.get("words"), list) and doc["words"]:
                return doc["words"], float(doc.get("w") or 612.0), float(doc.get("h") or 792.0)
    except Exception:  # noqa: BLE001
        pass

    with pdfdoc.open_pdf(path) as doc:
        rect = pdfdoc.page_rect(doc[page_no])
        w, h = max(1.0, float(rect.width)), max(1.0, float(rect.height))

    ocr_models = local_spec_indexer.local_ocr_models()
    if ocr_models is not None:
        try:
            import os_ocr
            got = os_ocr.read_pages(str(path), [page_no + 1], model_paths=ocr_models)
            words = got.get(page_no + 1) or []
            if words:
                return words, w, h
        except Exception:  # noqa: BLE001
            pass
    return [], w, h


def _local_door_swings_swings(path: Path, page_no: int, fpp: float) -> list[dict]:
    """Return door swings in unrotated page space [{hinge, radius_ft, ends:[closed_pt, tip_pt]}]."""
    if Path(path).suffix.lower() == ".cad":
        return []
    import os_reading

    try:
        job: dict[str, Any] = {"path": str(path), "page": int(page_no) + 1}
        if fpp and fpp > 0:
            job["fpp"] = float(fpp)
        got = os_reading.run("doors", job)
    except Exception:  # noqa: BLE001
        return []

    fpp_used = float(got.get("fpp") or fpp or (1.0 / 18.0))
    swings: list[dict] = []
    for d in got.get("doors") or []:
        if d.get("stall"):
            continue
        raw_leaves = d.get("leaves") or []
        jl = d.get("jambLine") or [[0.0, 0.0], [0.0, 0.0]]
        for lf_idx, lf in enumerate(raw_leaves[:2]):
            hx, hy = float(lf["hinge"][0]), float(lf["hinge"][1])
            tx, ty = float(lf["tip"][0]), float(lf["tip"][1])
            rad_pt = float(lf.get("radiusPt") or math.hypot(tx - hx, ty - hy) or 36.0)
            if len(raw_leaves) >= 2:
                other = raw_leaves[1 - lf_idx]["hinge"]
                ox, oy = float(other[0]), float(other[1])
                dist = math.hypot(ox - hx, oy - hy) or 1.0
                cx, cy = hx + (ox - hx) * min(0.5, rad_pt / dist), hy + (oy - hy) * min(0.5, rad_pt / dist)
            else:
                j0, j1 = jl[0], jl[1]
                d0 = math.hypot(float(j0[0]) - hx, float(j0[1]) - hy)
                d1 = math.hypot(float(j1[0]) - hx, float(j1[1]) - hy)
                strike = j1 if d1 >= d0 else j0
                cx, cy = float(strike[0]), float(strike[1])
            swings.append({
                "hinge": [hx, hy],
                "radius_ft": round(rad_pt * fpp_used, 4),
                "ends": [[cx, cy], [tx, ty]],
            })
    return swings


def _local_door_swings_doors(path: Path, page_no: int, fpp: float = 0.0, lines: list | None = None, **_kw) -> list[dict]:
    """Return doors on page in unrotated page space [{at, kind, leaves, width_in, hand, hinge, open_tip, tag, jamb}]."""
    if Path(path).suffix.lower() == ".cad":
        return []
    import door_swings
    import os_reading

    try:
        job: dict[str, Any] = {"path": str(path), "page": int(page_no) + 1}
        if fpp and fpp > 0:
            job["fpp"] = float(fpp)
        got = os_reading.run("doors", job)
    except Exception:  # noqa: BLE001
        return []

    w0, h0 = (got.get("page_pt") or [612.0, 792.0])[:2]
    w0, h0 = max(1.0, float(w0)), max(1.0, float(h0))
    fpp_used = float(got.get("fpp") or fpp or (1.0 / 18.0))

    tag_cands: list[tuple[str, float, float]] = []
    for ln in lines or []:
        t = str(ln.get("text") or "").strip("()[] ")
        bb = ln.get("bbox") or []
        if t and len(bb) == 4 and door_swings.DOOR_TAG.match(t):
            # `lines` bbox may be normalized (0..1) or points.
            scale_x = w0 if max(abs(float(bb[0])), abs(float(bb[2]))) <= 1.05 else 1.0
            scale_y = h0 if max(abs(float(bb[1])), abs(float(bb[3]))) <= 1.05 else 1.0
            tag_cands.append((t.upper(), (float(bb[0]) + float(bb[2])) / 2.0 * scale_x, (float(bb[1]) + float(bb[3])) / 2.0 * scale_y))

    out: list[dict] = []
    for d in got.get("doors") or []:
        if d.get("stall"):
            continue
        jl = d.get("jambLine") or []
        if len(jl) != 2:
            continue
        j0 = [float(jl[0][0]), float(jl[0][1])]
        j1 = [float(jl[1][0]), float(jl[1][1])]
        at = [(j0[0] + j1[0]) / 2.0, (j0[1] + j1[1]) / 2.0]
        raw_leaves = d.get("leaves") or []
        n_leaves = max(1, len(raw_leaves))
        if raw_leaves:
            hinge = [float(raw_leaves[0]["hinge"][0]), float(raw_leaves[0]["hinge"][1])]
            tip = [float(raw_leaves[0]["tip"][0]), float(raw_leaves[0]["tip"][1])]
            rad_pt = float(raw_leaves[0].get("radiusPt") or math.hypot(tip[0] - hinge[0], tip[1] - hinge[1]) or 36.0)
            strike = j1 if math.hypot(j1[0] - hinge[0], j1[1] - hinge[1]) >= math.hypot(j0[0] - hinge[0], j0[1] - hinge[1]) else j0
            try:
                hand = "pair" if n_leaves == 2 else door_swings.hand(hinge, tip, strike)
            except Exception:  # noqa: BLE001
                hand = None
            width_in = max(12, int(round((rad_pt * fpp_used * 12.0) / 2.0) * 2))
        else:
            hinge, tip, hand = None, None, None
            width_in = max(12, int(round((math.hypot(j1[0] - j0[0], j1[1] - j0[1]) * fpp_used * 12.0) / 2.0) * 2))

        matched_tag = None
        if tag_cands:
            rad_search = max(36.0, math.hypot(j1[0] - j0[0], j1[1] - j0[1]) * 1.8)
            near = sorted(
                ((math.hypot(tx - at[0], ty - at[1]), t) for t, tx, ty in tag_cands if math.hypot(tx - at[0], ty - at[1]) <= rad_search),
                key=lambda x: x[0],
            )
            if near:
                matched_tag = near[0][1]

        out.append({
            "at": at,
            "kind": "swing",
            "leaves": n_leaves,
            "width_in": width_in,
            "hand": hand,
            "hinge": hinge,
            "open_tip": tip,
            "tag": matched_tag,
            "confidence": d.get("confidence"),
            "jamb": [j0, j1],
            "reader": "local_door_swings",
        })
    return out


def _run_cad_page_text_call(path: Path, page_no: int, fn: str, call: dict):
    import cad_scene
    import sheet_image

    skey = _sheet_key(path.name, page_no + 1)
    if fn == "extract_sheet_text":
        return sheet_image.extract_sheet_text(
            path.parent,
            skey,
            crop=call.get("crop"),
            q=str(call.get("q") or ""),
            max_lines=int(call.get("max_lines") or sheet_image.MAX_TEXT_LINES),
            split_columns=bool(call.get("split_columns")),
        )
    if fn == "search_sheet_text":
        return sheet_image.search_sheet_text(path.parent, skey, str(call.get("q") or ""), int(call.get("limit") or 200))
    if fn == "find_tags":
        return sheet_image.find_tags(
            path.parent,
            skey,
            list(call.get("marks") or []),
            max_line_words=int(call.get("max_line_words") or 3),
            linework=bool(call.get("linework", True)),
        )
    if fn in ("door_swings_swings", "door_swings_doors"):
        return []
    scene = cad_scene.load_cad_scene(path.parent, skey)
    v_words, cad_lines, _blks, w, h = sheet_image.cad_scene_words_and_lines(scene)
    if fn == "ocr_page_text":
        return "\n".join(str(ln.get("text") or "") for ln in cad_lines)
    if fn == "ocr_spans":
        box_norm = [float(v) for v in (call.get("box_norm") or (0.0, 0.0, 1.0, 1.0))]
        bx0, by0, bx1, by1 = box_norm[0], box_norm[1], box_norm[2], box_norm[3]
        spans = []
        for wd in v_words:
            cx, cy = (wd[0] + wd[2]) / 2.0 / max(1.0, w), (wd[1] + wd[3]) / 2.0 / max(1.0, h)
            if bx0 <= cx <= bx1 and by0 <= cy <= by1:
                spans.append({
                    "text": str(wd[4]),
                    "x0": round(float(wd[0]) * 2.0, 2),
                    "y0": round(float(wd[1]) * 2.0, 2),
                    "x1": round(float(wd[2]) * 2.0, 2),
                    "y1": round(float(wd[3]) * 2.0, 2),
                })
        return spans
    if fn == "native_words":
        return [{"text": str(wd[4]), "bbox": _norm_box(wd[0], wd[1], wd[2], wd[3], w, h)} for wd in v_words]
    if fn == "sheet_words":
        return ([list(wd) for wd in v_words], w, h)
    if fn == "line_texts":
        return [
            ({"bbox": [ln["bbox"][0] * w, ln["bbox"][1] * h, ln["bbox"][2] * w, ln["bbox"][3] * h]}, ln["text"])
            for ln in cad_lines
        ]
    raise LookupError(fn)


def _run_page_text_call(path: Path, page_no: int, call: dict):
    import free_reading

    fn = str(call.pop("fn"))
    if Path(path).suffix.lower() == ".cad":
        return _run_cad_page_text_call(Path(path), page_no, fn, call)
    if fn == "ocr_page_text":
        words, _w, _h = _stored_or_live_ocr_words(path, page_no)
        if words:
            return "\n".join(str(w.get("text") or "").strip() for w in words if str(w.get("text") or "").strip())
        return free_reading.plain_text(path, page_no)

    if fn == "ocr_spans":
        box_norm = [float(v) for v in (call.get("box_norm") or (0.0, 0.0, 1.0, 1.0))]
        bx0, by0, bx1, by1 = box_norm[0], box_norm[1], box_norm[2], box_norm[3]
        words, w, h = _stored_or_live_ocr_words(path, page_no)
        out_spans: list[dict] = []
        if words:
            for ow in words:
                txt = str(ow.get("text") or "").strip()
                bb = ow.get("bbox") or []
                conf = float(ow.get("conf") if ow.get("conf") is not None else 1.0)
                if not txt or len(bb) != 4 or conf < 0.5:
                    continue
                cx, cy = (float(bb[0]) + float(bb[2])) / 2.0 / w, (float(bb[1]) + float(bb[3])) / 2.0 / h
                if bx0 <= cx <= bx1 and by0 <= cy <= by1:
                    out_spans.append({
                        "text": txt,
                        "x0": round(float(bb[0]) * 2.0, 2),
                        "y0": round(float(bb[1]) * 2.0, 2),
                        "x1": round(float(bb[2]) * 2.0, 2),
                        "y1": round(float(bb[3]) * 2.0, 2),
                    })
            return out_spans
        # Fallback to native words in canvas px (2 px per pt) when the region has native text.
        v_words, vw, vh = free_reading.sheet_words(path, page_no)
        for wd in v_words:
            cx, cy = (wd[0] + wd[2]) / 2.0 / max(1.0, vw), (wd[1] + wd[3]) / 2.0 / max(1.0, vh)
            if bx0 <= cx <= bx1 and by0 <= cy <= by1:
                out_spans.append({
                    "text": str(wd[4]),
                    "x0": round(float(wd[0]) * 2.0, 2),
                    "y0": round(float(wd[1]) * 2.0, 2),
                    "x1": round(float(wd[2]) * 2.0, 2),
                    "y1": round(float(wd[3]) * 2.0, 2),
                })
        return out_spans

    if fn == "door_swings_swings":
        return _local_door_swings_swings(path, page_no, float(call.get("fpp") or 0.0))

    if fn == "door_swings_doors":
        return _local_door_swings_doors(path, page_no, **call)

    got = free_reading.call(path, page_no, fn, **call)
    # If native text layer was empty on a scanned sheet, merge stored/live OCR words transparently.
    if fn == "native_words" and not got:
        owords, w, h = _stored_or_live_ocr_words(path, page_no)
        if owords:
            return [
                {"text": str(ow["text"]), "bbox": _norm_box(ow["bbox"][0], ow["bbox"][1], ow["bbox"][2], ow["bbox"][3], w, h)}
                for ow in owords
                if str(ow.get("text") or "").strip() and isinstance(ow.get("bbox"), (list, tuple)) and len(ow["bbox"]) == 4
            ]
    if fn == "sheet_words" and isinstance(got, tuple) and not got[0]:
        owords, w, h = _stored_or_live_ocr_words(path, page_no)
        if owords:
            return (
                [
                    [float(ow["bbox"][0]), float(ow["bbox"][1]), float(ow["bbox"][2]), float(ow["bbox"][3]), str(ow["text"]), i, 0]
                    for i, ow in enumerate(owords)
                    if str(ow.get("text") or "").strip() and isinstance(ow.get("bbox"), (list, tuple)) and len(ow["bbox"]) == 4
                ],
                w,
                h,
            )
    if fn == "extract_sheet_text" and isinstance(got, dict) and not got.get("lines"):
        owords, w, h = _stored_or_live_ocr_words(path, page_no)
        if owords:
            crop = [float(v) for v in (call.get("crop") or (0.0, 0.0, 1.0, 1.0))]
            needle = str(call.get("q") or "").strip().lower()
            cap = max(1, int(call.get("max_lines") or 800))
            v_like = [
                (float(ow["bbox"][0]), float(ow["bbox"][1]), float(ow["bbox"][2]), float(ow["bbox"][3]), str(ow["text"]))
                for ow in owords
                if str(ow.get("text") or "").strip() and isinstance(ow.get("bbox"), (list, tuple)) and len(ow["bbox"]) == 4
            ]
            inside = [
                wd for wd in v_like
                if crop[0] <= (wd[0] + wd[2]) / 2.0 / w <= crop[2] and crop[1] <= (wd[1] + wd[3]) / 2.0 / h <= crop[3]
            ]
            lines = []
            for ln in free_reading._lines(inside):
                if needle and needle not in ln["text"].lower():
                    continue
                lines.append({"text": ln["text"], "bbox": _norm_box(ln["bbox"][0], ln["bbox"][1], ln["bbox"][2], ln["bbox"][3], w, h)})
            return {**got, "line_count": len(lines), "lines": lines[:cap], "truncated": len(lines) > cap}
    return got


def _point_in_ring(px: float, py: float, ring: list) -> bool:
    n = len(ring)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def query_page_locally(path: Path, page_no: int, reader: str, body: dict) -> dict:
    """Answer `served_reading.query` locally for `page-text` and `page-ocr`."""
    import free_reading

    path = Path(path)
    page_no = int(page_no)
    body = dict(body or {})

    if reader == "page-text":
        calls = list(body.get("calls") or [])
        return {"results": [_run_page_text_call(path, page_no, dict(c)) for c in calls]}

    if reader == "page-ocr":
        rings = [r for r in (body.get("rooms") or []) if isinstance(r, list) and len(r) >= 3]
        if not rings:
            return {"codes": []}
        if path.suffix.lower() == ".cad":
            words = _run_cad_page_text_call(path, page_no, "native_words", {})
        else:
            words = free_reading.native_words(path, page_no)
            owords, ow, oh = _stored_or_live_ocr_words(path, page_no)
            for item in owords:
                txt = str(item.get("text") or "").strip()
                bb = item.get("bbox") or []
                if txt and len(bb) == 4:
                    words.append({"text": txt, "bbox": _norm_box(bb[0], bb[1], bb[2], bb[3], ow, oh)})
        codes: list[list] = []
        for wd in words:
            tok = str(wd.get("text") or "").strip(".,;:()[] ").upper()
            bb = wd.get("bbox") or []
            if len(bb) != 4 or not _FLOOR_CODE_RE.match(tok) or not any(c.isdigit() for c in tok):
                continue
            cx, cy = (float(bb[0]) + float(bb[2])) / 2.0, (float(bb[1]) + float(bb[3])) / 2.0
            if any(_point_in_ring(cx, cy, r) for r in rings):
                codes.append([tok, [round(cx, 6), round(cy, 6)]])
        return {"codes": codes}

    raise ValueError(f"Unsupported local page reader: {reader}")


def _enhanced_query_table(graph: dict, opts: dict) -> dict:
    """Run `reading.plain_query.query` enhanced with case/hyphen/punctuation-folded row_key & title matching."""
    from reading import plain_query

    title = str(opts.get("title") or "")
    row_key = str(opts.get("row_key") or "")
    column = str(opts.get("column") or "")
    cell_value = str(opts.get("cell_value") or "")
    cell_contains = str(opts.get("cell_contains") or "")
    free_q = str(opts.get("query") or opts.get("q") or "").strip()
    limit = int(opts.get("limit") or 100)
    offset = int(opts.get("offset") or 0)
    include_cells = bool(opts.get("include_cells"))
    sheet_id = _norm_key(str(opts.get("sheet_id") or ""))

    if not any((title, row_key, column, cell_value, cell_contains, sheet_id, free_q)):
        return {"error": "Pass at least one of title, row_key, column, cell_value, or cell_contains."}
    if not (graph or {}).get("available") and not (graph or {}).get("tables"):
        return {"error": "The sheet graph is unavailable; schedules may be unread."}

    # Try exact plain_query first when no hyphen/sheet normalization or free_q parameter is used.
    if not free_q:
        normalized_opts = {**opts, **({"sheet_id": sheet_id} if sheet_id else {})}
        exact = plain_query.query(graph, normalized_opts)
        if exact.get("count", 0) > 0:
            return exact

    title_clean = re.sub(r"\s+\d+\s+OF\s+\d+\s*$", "", plain_query._fold(title), flags=re.I).strip()
    title_tokens = [
        t for t in re.findall(r"[A-Z0-9]+", title_clean)
        if t not in {"SCHEDULE", "SCHEDULES", "TABLE", "THE", "OF", "AND"}
    ]
    row_fold = plain_query._fold(row_key, "")
    row_canon = _canonical(row_key)
    col_needle = plain_query._fold(column)
    col_canon = _canonical(column)
    val_fold = plain_query._fold(cell_value)
    val_canon = _canonical(cell_value)
    contains_fold = plain_query._fold(cell_contains)
    contains_canon = _canonical(cell_contains)
    free_fold = plain_query._fold(free_q)
    free_canon = _canonical(free_q)
    narrowed = bool(row_key or column or cell_value or cell_contains or free_q)

    found, seen = [], set()
    for table in graph.get("tables") or []:
        table_title = _table_title_str(table)
        t_fold = plain_query._fold(table_title)
        t_kind_fold = plain_query._fold(str(table.get("kind") or "").replace("-", " ").replace("_", " "))
        if title_clean:
            exact_sub = title_clean in t_fold
            tok_sub = bool(title_tokens) and all(tok in t_fold or tok in t_kind_fold for tok in title_tokens)
            if not (exact_sub or tok_sub):
                continue

        headers = list(table.get("headers") or table.get("columns") or [])
        if col_needle:
            selected = [h for h in headers if col_needle in h.upper() or (col_canon and col_canon in _canonical(h))]
            if not selected:
                continue
        else:
            selected = headers

        for row in table.get("rows") or []:
            sheet = _norm_key(row.get("sheet") or table.get("sheet") or "")
            if sheet_id and sheet != sheet_id and _norm_sheet_no(table.get("sheet_no")) != _norm_sheet_no(sheet_id):
                continue
            rk = str(row.get("key") or "")
            if row_fold:
                rk_fold = plain_query._fold(rk, "")
                rk_canon = _canonical(rk)
                num_eq = rk_canon.isdigit() and row_canon.isdigit() and int(rk_canon) == int(row_canon)
                if rk_fold != row_fold and rk_canon != row_canon and not num_eq:
                    continue

            cells_in = row.get("cells") or {}
            texts_fold = [plain_query._fold(c.get("text")) for c in cells_in.values() if isinstance(c, dict)]
            texts_canon = [_canonical(c.get("text")) for c in cells_in.values() if isinstance(c, dict)]
            if val_fold and (val_fold not in texts_fold and (not val_canon or val_canon not in texts_canon)):
                continue
            if contains_fold and not (
                any(contains_fold in t for t in texts_fold)
                or (contains_canon and any(contains_canon in tc for tc in texts_canon))
            ):
                continue
            if free_fold and not (
                free_fold in plain_query._fold(rk)
                or (free_canon and free_canon == _canonical(rk))
                or free_fold in t_fold
                or any(free_fold in t for t in texts_fold)
                or (free_canon and any(free_canon in tc for tc in texts_canon))
            ):
                continue

            all_cells = {h: c for h in headers if (c := plain_query._cited(cells_in.get(h), sheet))}
            cells = {h: c for h in selected if (c := plain_query._cited(cells_in.get(h), sheet))}
            if col_needle and not cells:
                continue

            dedup_key = f"{t_fold}::{row.get('section') or ''}::{_canonical(rk) or plain_query._fold(rk, '')}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            ident_header = next(
                (h for h in headers if h in all_cells and _canonical(all_cells[h]["text"]) == _canonical(rk)),
                None,
            )
            identity = (
                {"header": ident_header, "text": all_cells[ident_header]["text"], "bbox": all_cells[ident_header]["bbox"]}
                if ident_header
                else None
            )
            found.append({
                "sheet": sheet,
                "sheet_no": table.get("sheet_no"),
                "kind": table.get("kind"),
                "title": {"text": table_title, "bbox": (table.get("title") or {}).get("bbox")} if table_title else None,
                "region": table.get("region"),
                "headers": selected,
                "row": {
                    "key": row.get("key"),
                    **({"section": row["section"]} if row.get("section") else {}),
                    "identity": identity,
                    "cells": cells,
                    "all_cells": all_cells,
                },
            })

    keys_only = not narrowed and len(found) > 3 and not include_cells
    page = []
    for m in found[offset : offset + limit]:
        m = {**m, "family_mark": True, "row": {**m["row"], "family_mark": True}}
        if keys_only:
            ident = m["row"]["identity"]
            mark = {ident["header"]: {"text": ident["text"], "bbox": ident["bbox"]}} if ident else {}
            m = {
                **{k: m[k] for k in ("sheet", "sheet_no", "kind", "title", "region", "family_mark")},
                "headers": [ident["header"]] if ident else [],
                "row": {"key": m["row"]["key"], "identity": ident, "family_mark": True, "cells": mark, "all_cells": mark},
            }
        page.append(m)

    more = offset + len(page) < len(found)
    out: dict[str, Any] = {
        "query": {
            "title": title or None,
            "row_key": row_key or None,
            "column": column or None,
            "cell_value": cell_value or None,
            "cell_contains": cell_contains or None,
        },
        "count": len(found),
        "offset": offset,
        "has_more": more,
        "next_offset": offset + len(page) if more else None,
        "truncated": offset > 0 or more,
        "matches": page,
    }
    if more:
        out["page_next_move"] = (
            f"More rows remain. Repeat the same filters with offset={offset + len(page)} and a small "
            "limit. For all cited cells request include_cells=true."
        )
    if not found:
        out["next_move"] = "No matching read rows. Check coverage and inspect unread sheets before claiming absence."
    elif keys_only:
        out["next_move"] = "This broad result lists row identities. Query a row and column for cited values."
    else:
        out["next_move"] = (
            "Answer using the cited cells under their returned column names. Quote codes exactly. Partial "
            "coverage elsewhere limits absence claims, not these returned cells."
        )
    return out


def query_job_locally(project_dir: Path, reader: str, body: dict) -> dict:
    """Answer `served_reading.query_job` locally (e.g. `query-table` over the stored sheet graph)."""
    import plan_index
    from reading import source_links
    from reading.text_tables import project_tables

    project_dir = Path(project_dir)
    body = dict(body or {})

    if reader != "query-table":
        raise ValueError(f"Unsupported local job reader: {reader}")

    graph = plan_index._graph(project_dir)
    if not isinstance(graph, dict) or not graph.get("tables"):
        try:
            tables, _read = project_tables(project_dir.name, sheet_id=str(body.get("sheet_id") or ""))
        except Exception:  # noqa: BLE001
            tables = []
        if tables or not isinstance(graph, dict):
            graph = {"available": bool(tables), "tables": tables}

    out = _enhanced_query_table(graph, body)
    if isinstance(graph.get("source_links"), dict) and out.get("matches"):
        try:
            out = source_links.attach_rows(out, graph["source_links"])
        except Exception:  # noqa: BLE001
            pass
    return out
