"""Schedules found on a sheet's OWN text layer, for when the project has no Plan Indexer read (owner 2026-11-21:
"If Claude or Codex can do something, then the indexer isn't gated" — an agent can read a schedule off the sheet's
words itself, so find_schedule and query_table do it for free, on this computer).

Plain rule, no model: a line whose words name a schedule ("DOOR SCHEDULE", "ROOM FINISH SCHEDULE", "… LEGEND") is a
title; the first line under it with two or more words is its header, whose words' left edges are the columns; each
following line, until a gap of more than ~2.5 line heights or a line far to the left of the table, is one row, its words
dropped into the column whose left edge is nearest at or before them. The first column's text is the row key.

Each table has the shape the sheet graph's tables have (lib/queryTable.mjs reads both): {sheet, title: {text, bbox},
kind, columns, rows: [{key, sheet, cells: {COLUMN: {text, bbox}}}], source: "text_layer"}. Boxes are page fractions.
The index's read stays the fast and fuller path when it exists; this answers when it does not, and says so."""
from __future__ import annotations

import re
from pathlib import Path

TITLE = re.compile(
    r"\b(?:SCHEDULE|LEGEND|LEGENDA|DAFTAR|JADWAL|TABEL|REKAPITULASI|"
    r"DRAWING\s+(?:LIST|INDEX)|SHEET\s+(?:LIST|INDEX))\b",
    re.I,
)
KINDS = (
    ("DAFTAR GAMBAR", "drawing-index"), ("DAFTAR ISI GAMBAR", "drawing-index"),
    ("DRAWING LIST", "drawing-index"), ("DRAWING INDEX", "drawing-index"),
    ("SHEET INDEX", "drawing-index"), ("SHEET LIST", "drawing-index"),
    ("ROOM FINISH", "room_finish"), ("FINISHING", "finish"), ("FINISH", "finish"),
    ("DOOR", "door"), ("PINTU", "door"),
    ("WINDOW", "window"), ("JENDELA", "window"),
    ("HARDWARE", "hardware"),
    ("FIXTURE", "fixture"), ("PLUMBING", "plumbing"), ("SANITAIR", "plumbing"), ("PIPA", "plumbing"),
    ("LIGHT", "lighting"), ("LAMPU", "lighting"), ("PENERANGAN", "lighting"),
    ("PANEL", "panel"),
    ("EQUIPMENT", "equipment"), ("PERALATAN", "equipment"), ("POMPA", "equipment"),
    ("DIFFUSER", "air_device"), ("GRILLE", "air_device"), ("FAN", "equipment"),
    ("WALL", "wall_type"), ("PARTITION", "wall_type"), ("DINDING", "wall_type"),
    ("KOLOM", "structural"), ("BALOK", "structural"), ("PONDASI", "structural"),
    ("PLAT", "structural"), ("SLOOF", "structural"), ("TULANGAN", "structural"),
    ("STRUKTUR", "structural"), ("COLUMN", "structural"), ("BEAM", "structural"),
    ("FOOTING", "structural"), ("FOUNDATION", "structural"), ("SLAB", "structural"),
)
_ORDINAL_COL = re.compile(r"^\s*(?:NO\.?|#|ITEM|SR\.?\s*NO\.?|SL\.?\s*NO\.?|URUT)\s*$", re.I)
_ORDINAL_VAL = re.compile(r"^\s*\d{1,4}\.?\s*$")
_SPACED_LETTERS_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]\s+){2,}[A-Za-z](?![A-Za-z0-9])")
MAX_ROWS = 400


def _collapse_spaced_letters(text: str) -> str:
    """Join AutoCAD SHX wide-tracked single letters ('D A F T A R  G A M B A R' -> 'DAFTAR GAMBAR')."""
    if not text or " " not in text:
        return text

    def _join(match: re.Match[str]) -> str:
        # Preserve multi-space word breaks inside a spaced-letter run.
        parts = re.split(r"\s{2,}", match.group(0))
        return " ".join(re.sub(r"\s+", "", p) for p in parts if p.strip())

    return _SPACED_LETTERS_RE.sub(_join, text)


def _kind(title: str) -> str:
    t = _collapse_spaced_letters(title).upper()
    return next((k for word, k in KINDS if word in t), "schedule")


def _lines(words: list, W: float, H: float) -> list[dict]:
    """Words grouped into visual lines: [{y0, y1, x0, x1, words: [(x0, y0, x1, y1, text)]}] in points, top to bottom."""
    rows: list[dict] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        x0, y0, x1, y1, text = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])
        if not text.strip():
            continue
        cy, h = (y0 + y1) / 2, max(1.0, y1 - y0)
        hit = next((r for r in reversed(rows[-6:]) if abs((r["y0"] + r["y1"]) / 2 - cy) < h * 0.5), None)
        if hit is None:
            rows.append({"y0": y0, "y1": y1, "x0": x0, "x1": x1, "words": [(x0, y0, x1, y1, text)]})
        else:
            hit["words"].append((x0, y0, x1, y1, text))
            hit["y0"], hit["y1"] = min(hit["y0"], y0), max(hit["y1"], y1)
            hit["x0"], hit["x1"] = min(hit["x0"], x0), max(hit["x1"], x1)
    for r in rows:
        r["words"].sort()
        r["text"] = " ".join(w[4] for w in r["words"])
    return rows


def _join_words_preserving_gaps(words: list) -> str:
    """Join words with single spaces inside tight runs and double spaces across wider word gaps (for SHX spaced letters)."""
    if not words:
        return ""
    parts = [words[0][4]]
    for prev, cur in zip(words, words[1:]):
        gap = cur[0] - prev[2]
        char_h = max(1.0, prev[3] - prev[1])
        is_single = len(prev[4]) == 1 and len(cur[4]) == 1
        sep = "  " if (is_single and gap > char_h * 0.45) else " "
        parts.append(sep + cur[4])
    return "".join(parts)


def _segments(line: dict, gap: float) -> list[dict]:
    """A visual line split where its words are far apart (two schedules side by side, a note beside a table)."""
    out, cur = [], []
    for w in line["words"]:
        if cur and w[0] - cur[-1][2] > gap:
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return [{"words": s, "x0": s[0][0], "x1": s[-1][2], "y0": min(w[1] for w in s), "y1": max(w[3] for w in s),
             "text": _join_words_preserving_gaps(s)} for s in out]


def tables_on_page(words: list, W: float, H: float, sheet: str) -> list[dict]:
    lines = _lines(words, W, H)
    if not lines:
        return []
    med_h = sorted(l["y1"] - l["y0"] for l in lines)[len(lines) // 2] or 6.0
    tables = []
    covered_boxes: list[tuple[float, float, float, float]] = []
    for i, line in enumerate(lines):
        line_segs = _segments(line, med_h * 6)
        for si, seg in enumerate(line_segs):
            # Don't re-trigger on a data row inside an already-extracted table (e.g. row 1 "S-00 DAFTAR GAMBAR STRUKTUR").
            scx, scy = (seg["x0"] + seg["x1"]) * 0.5, (seg["y0"] + seg["y1"]) * 0.5
            if any(bx0 <= scx <= bx1 and by0 <= scy <= by1 for bx0, by0, bx1, by1 in covered_boxes):
                continue
            clean_title = _collapse_spaced_letters(seg["text"]).strip()
            if not TITLE.search(clean_title) or len(clean_title) > 96:
                continue
            prev_right = line_segs[si - 1]["x1"] + med_h * 2 if si > 0 else 0.0
            next_left = line_segs[si + 1]["x0"] - med_h * 2 if si + 1 < len(line_segs) else W
            x_lo, x_hi = max(prev_right, seg["x0"] - med_h * 3), min(next_left, max(seg["x1"], seg["x0"]) + W * 0.45)
            # Centered titles sit above wider tables: adopt the first header line's horizontal extent within sibling bounds.
            if i + 1 < len(lines) and lines[i + 1]["y0"] - seg["y1"] <= med_h * 4.0:
                hdr_words = [w for w in lines[i + 1]["words"] if prev_right <= w[0] <= next_left]
                if len(hdr_words) >= 2:
                    hx0, hx1 = min(w[0] for w in hdr_words), max(w[2] for w in hdr_words)
                    if hx0 < seg["x1"] and hx1 > seg["x0"]:
                        x_lo = max(prev_right, min(x_lo, hx0 - med_h * 3))
                        x_hi = min(next_left, max(x_hi, hx1 + med_h * 6))
            body = []
            last_y = seg["y1"]
            for nxt in lines[i + 1:]:
                if nxt["y0"] - last_y > med_h * 3.5:
                    break
                parts = [s for s in _segments(nxt, med_h * 6) if s["x1"] > x_lo and s["x0"] < x_hi]
                if not parts:
                    continue
                words_in = [w for s in parts for w in s["words"] if x_lo <= w[0] <= x_hi]
                if not words_in:
                    continue
                body.append({"words": words_in, "y0": min(w[1] for w in words_in), "y1": max(w[3] for w in words_in)})
                last_y = body[-1]["y1"]
                if len(body) > MAX_ROWS:
                    break
            header = next((b for b in body if len(b["words"]) >= 2), None)
            if header is None:
                continue
            cols = []
            for w in header["words"]:                     # adjacent header words close together are one column name
                if cols and w[0] - cols[-1]["x1"] < med_h * 0.9:
                    cols[-1]["name"] += " " + w[4]
                    cols[-1]["x1"] = w[2]
                else:
                    cols.append({"name": w[4], "x0": w[0], "x1": w[2]})
            names = [_collapse_spaced_letters(c["name"]).upper().strip() for c in cols]
            key_col_idx = 1 if (len(names) >= 2 and _ORDINAL_COL.match(names[0])) else 0
            rows = []
            for b in body[body.index(header) + 1:]:
                cells: dict = {}
                for w in b["words"]:
                    ci = max([k for k, c in enumerate(cols) if c["x0"] - med_h <= w[0]] or [0])
                    name = names[ci]
                    cell = cells.setdefault(name, {"text": "", "bbox": [w[0] / W, w[1] / H, w[2] / W, w[3] / H]})
                    cell["text"] = (cell["text"] + " " + w[4]).strip()
                    bb = cell["bbox"]
                    cell["bbox"] = [min(bb[0], w[0] / W), min(bb[1], w[1] / H), max(bb[2], w[2] / W), max(bb[3], w[3] / H)]
                for cell in cells.values():
                    cell["text"] = _collapse_spaced_letters(cell["text"]).strip()
                first_txt = (cells.get(names[0]) or {}).get("text", "").strip()
                alt_txt = (cells.get(names[key_col_idx]) or {}).get("text", "").strip()
                if key_col_idx == 1 and alt_txt:
                    key = alt_txt
                elif len(names) >= 2 and _ORDINAL_VAL.match(first_txt) and (cells.get(names[1]) or {}).get("text", "").strip():
                    key = (cells.get(names[1]) or {}).get("text", "").strip()
                else:
                    key = first_txt
                if key:
                    rows.append({"key": key, "sheet": sheet, "cells": cells})
            if rows:
                xs = [c["bbox"][0] for r in rows for c in r["cells"].values()] + [c["bbox"][2] for r in rows for c in r["cells"].values()]
                ys = [c["bbox"][3] for r in rows for c in r["cells"].values()]
                kind = _kind(clean_title)
                reg = [min(xs + [seg["x0"] / W]), seg["y0"] / H, max(xs + [seg["x1"] / W]), max(ys)]
                covered_boxes.append((reg[0] * W - med_h, reg[1] * H, reg[2] * W + med_h, reg[3] * H + med_h))
                tables.append({"sheet": sheet, "title": {"text": clean_title,
                                                         "bbox": [seg["x0"] / W, seg["y0"] / H, seg["x1"] / W, seg["y1"] / H]},
                               "kind": "reference" if kind == "drawing-index" else kind,
                               **({"schedule_type": "drawing-index"} if kind == "drawing-index" else {}),
                               "headers": names, "columns": names,
                               "region": reg,
                               "rows": rows, "source": "text_layer"})
    return tables


def project_tables(project_id: str, *, sheet_id: str = "", max_pages: int = 80) -> tuple[list[dict], list[str]]:
    """(tables, sheets read) from the text layer of the project's plan pages (one sheet when sheet_id is given)."""
    import page_tools
    import pdfdoc
    import store
    project = store.PROJECTS_DIR / project_id
    rec = store.get_project(project_id) or {}
    want = page_tools.sheet_key(*page_tools.parse_key(sheet_id)) if sheet_id else ""
    tables, read = [], []
    for f in rec.get("source_files") or []:
        if f.get("superseded_by"):
            continue
        path = project / "source" / Path(f["name"]).name
        if not path.exists() or not str(f["name"]).lower().endswith(".pdf"):
            continue
        with pdfdoc.open_pdf(path) as doc:
            for n in range(1, doc.page_count + 1):
                key = page_tools.sheet_key(f["name"], n)
                if want and key != want:
                    continue
                if len(read) >= max_pages:
                    return tables, read
                page = doc[n - 1]
                rect = pdfdoc.page_rect(page)
                tables += tables_on_page(pdfdoc.words(page), rect.width, rect.height, key)
                read.append(key)
    return tables, read
