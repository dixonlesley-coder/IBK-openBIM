#!/usr/bin/env python3
"""A DXF drawing's sheets as a vector PDF whose every CAD text entity is live text (ported from OpenTakeoff).

Every reader here (the canvas's vector geometry and One-Click, the text layer, find/plan search, the sheet
vectors the MCP reads) reads vector PDF. A CAD drawing enters as one more such PDF, written here at upload
(main._store_cad), so nothing downstream forks.

  WHAT A PLOT SHOWS. ezdxf's drawing frontend (MIT) resolves it: each paper-space layout that holds more than its
  own main viewport is a sheet, in tab order (model space only when no layout has content); viewports (model ->
  paper transform and clip); blocks and their attributes; dimensions; MTEXT formatting; layer visibility;
  linetypes. This file records what the frontend draws instead of painting it.

  LINES AND FILLS become PDF paths, black, as a monochrome plot would draw them.

  LAYERS are kept: each CAD layer is a PDF optional content group (a PDF layer) of the same name, and every line,
  fill and text line is drawn inside its own layer's group, as an entity inside a block takes its block's layer
  where it sits on layer 0. The readers that read a PDF's layers (layer roles for the room mask, MEP systems, the
  sheet's layer table) read a CAD drawing's the same way. Layers the plot leaves out (off, frozen) draw nothing and
  are not written.

  TEXT stays text. A plotted PDF often keeps AutoCAD's SHX lettering only as strokes; here each text line becomes
  PDF text (Courier, every glyph 600/1000 em, so its width is set exactly to the width CAD gives the line with
  horizontal scaling) under the transform CAD placed it with: rotated, mirrored and inside viewports alike.
  Formatted MTEXT is laid out word by word; one line of one entity is joined back into one string, its words parted
  by the spaces of the entity's own text. Text outside the WinAnsi code page is written as "?".

  PICTURES (raster IMAGE entities) are not drawn; they are counted in the report.

  VIEWPORTS. A layout's own paper viewport is found before drawing (mark_paper_viewport): DWG readers often mark
  every viewport active, and the frontend would otherwise leave out the drawing's real view.

Usage: cad_to_pdf.py IN.dxf OUT.pdf [--texts OUT.json] [--max-paths N]
Prints one JSON object: dxf version, entities recovered by ezdxf's auditor, and per sheet its layout, text lines,
line paths, fills, pictures and size. With --texts, every sheet's text lines are written to OUT.json.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import zlib

import ezdxf
from ezdxf import recover
from ezdxf.addons.drawing.backend import Backend
from ezdxf.addons.drawing.config import Configuration, HatchPolicy, ImagePolicy, LinePolicy, LineweightPolicy
from ezdxf.addons.drawing.frontend import UniversalFrontend, closed_loops, ignore_text_boxes
from ezdxf.addons.drawing.pipeline import RenderPipeline2d, prepare_string_for_rendering
from ezdxf.addons.drawing.properties import Filling, RenderContext
from ezdxf.math import Vec2
from ezdxf.addons.drawing import text as _drawing_text
from ezdxf.tools.text import text_wrap as _ezdxf_text_wrap

COURIER_ADVANCE = 0.6     # every Courier glyph is 600/1000 em wide
COURIER_CAP = 0.571       # Courier's cap height, 571/1000 em
PAPER_PT = {0: 72.0, 1: 72.0 / 25.4}   # a layout's plot paper units: inches, millimetres
MODEL_SHEET_IN = 36       # model space with no layout: its long side drawn 36 in long
PDF_MAX_PT = 14000        # PDF's largest page side
MARGIN_PT = 18.0


def text_wrap_per_paragraph(text, box_width, get_text_width):
    """ezdxf's MTEXT wrap, one paragraph at a time. ezdxf 1.4.4 drops a manual line break that follows a line it has
    just wrapped, joining the next paragraph's first word to the wrapped word with no space ("FLEXIBLE
    CONNECTORS\\PIF REQUIRED" in a narrow box became "CONNECTORSIF", VA SD236400-01); AutoCAD keeps the break. Each
    paragraph is wrapped alone, so no break is lost; a later paragraph's leading spaces are dropped, as ezdxf drops
    them."""
    if not text or text.isspace():
        return []
    paras = text.split("\n")
    lines: list[str] = []
    for i, para in enumerate(paras):
        wrapped = _ezdxf_text_wrap(para if i == 0 else para.lstrip(), box_width, get_text_width)
        # an empty paragraph is an empty line, but for the last: text ending in a break ends there
        lines.extend(wrapped or ([""] if i < len(paras) - 1 else []))
    return lines


_drawing_text.text_wrap = text_wrap_per_paragraph


class TooComplex(Exception):
    """The drawing emits more paths than the cap: nested blocks multiply ~10x per level, and the frontend would
    otherwise hold every path in memory before a byte is written."""


MAX_PATHS = 0   # 0 = no cap; set from --max-paths (main.py passes the server's cap)


def _norm_hex_color(color: Any) -> str:
    s = str(color or "").strip().lower()
    if s.startswith("#") and len(s) >= 7:
        return s[:7]
    return ""


class Recorder(Backend):
    """The frontend's lines and fills, in paper units."""

    def __init__(self) -> None:
        super().__init__()
        self.count = 0
        self.bg_color: str = ""
        self.lines: list[tuple[float, list[tuple[float, float]], str]] = []    # lineweight (mm), polyline, layer
        self.fills: list[tuple[list[list[tuple[float, float]]], str]] = []    # one fill = its rings (even-odd), layer
        self.pictures = 0
        self.skipped: list[str] = []

    def set_background(self, color) -> None:
        self.bg_color = _norm_hex_color(color)

    def clear(self) -> None: pass
    def draw_point(self, pos, properties) -> None: pass

    def draw_image(self, image_data, properties) -> None: pass

    def _is_bg_fill(self, properties) -> bool:
        return bool(self.bg_color and _norm_hex_color(getattr(properties, "color", "")) == self.bg_color)

    def _tick(self) -> None:
        self.count += 1
        if MAX_PATHS and self.count > MAX_PATHS:
            raise TooComplex(f"the drawing is too complex: more than {MAX_PATHS:,} lines and fills")

    def draw_line(self, start, end, properties) -> None:
        self._tick()
        self.lines.append((properties.lineweight, [(start.x, start.y), (end.x, end.y)], properties.layer))

    def draw_path(self, path, properties) -> None:
        self._tick()
        if len(path):
            pts = [(v.x, v.y) for v in path.flattening(distance=self.config.max_flattening_distance)]
            if len(pts) >= 2:
                self.lines.append((properties.lineweight, pts, properties.layer))

    def draw_filled_polygon(self, points, properties) -> None:
        if self._is_bg_fill(properties):
            return
        self._tick()
        pts = [(v.x, v.y) for v in points.vertices()]
        if len(pts) >= 3:
            self.fills.append(([pts], properties.layer))

    def draw_filled_paths(self, paths, properties) -> None:
        if self._is_bg_fill(properties):
            return
        self._tick()
        # A hatch's boundary paths are one fill: the frontend picks the paths its hatch style fills, and the holes
        # between them (lettering cut out of a solid box) stay open by the even-odd rule. ezdxf's default fills each
        # path alone, which paints the holes over.
        rings = []
        for path in paths:
            for sub in (path.sub_paths() if path.has_sub_paths else [path]):
                pts = [(v.x, v.y) for v in sub.flattening(distance=self.config.max_flattening_distance)]
                if len(pts) >= 3:
                    rings.append(pts)
        if rings:
            self.fills.append((rings, properties.layer))


class TextPipeline(RenderPipeline2d):
    """The frontend's render pipeline, recording each text line with its paper transform instead of its glyphs."""

    def __init__(self, backend: Recorder, *, fast_text: bool = False) -> None:
        super().__init__(backend)
        self.fast_text = fast_text
        self.texts: list[dict] = []

    def draw_text(self, text, transform, properties, cap_height, dxftype="TEXT") -> None:
        if not text.strip():
            return
        if MAX_PATHS and len(self.texts) > MAX_PATHS:
            raise TooComplex(f"the drawing is too complex: more than {MAX_PATHS:,} text lines")
        text = prepare_string_for_rendering(text, dxftype)
        if self.fast_text:
            width = len(text) * cap_height * 0.85
        else:
            font_face = properties.font or self.default_font_face
            try:
                width = self.text_engine.get_text_line_width(text, font_face, cap_height)
            except Exception:
                width = len(text) * cap_height * 0.9
        # Into paper space through every clipping stage (a viewport's model -> paper transform); text whose
        # insertion point the viewport clips away is not on the sheet.
        m = transform
        if self.clipping_portal.is_active and self.clipping_portal.clip_point(Vec2(m.transform((0, 0, 0)))) is None:
            return
        stages = []
        self.clipping_portal.foreach_stage(lambda st: stages.append(st) or True)
        for st in stages:
            if st.transform is not None:
                m = m * st.transform
        self.texts.append({"text": text, "m": [m[0, 0], m[0, 1], m[1, 0], m[1, 1], m[3, 0], m[3, 1]],
                           "cap": cap_height, "width": width, "handle": self._current_entity_handle, "layer": properties.layer})


class _AdaptiveFrontend(UniversalFrontend):
    """UniversalFrontend that keeps solid fills intact while outlining dense pattern hatches on large CAD sets."""

    def __init__(self, ctx: RenderContext, out: RenderPipeline2d, config: Configuration, *, simplify_pattern_hatches: bool = False) -> None:
        super().__init__(ctx, out, config)
        self.simplify_pattern_hatches = simplify_pattern_hatches

    def draw_hatch_entity(self, entity, properties, *, loops=None) -> None:
        if self.simplify_pattern_hatches and properties.filling is not None and properties.filling.type == Filling.PATTERN:
            try:
                paths = loops
                if paths is None:
                    boundary_paths = list(entity.paths.rendering_paths(entity.dxf.hatch_style))
                    paths = closed_loops(boundary_paths, entity.ocs(), entity.dxf.elevation.z)
                for p in ignore_text_boxes(paths):
                    self.pipeline.draw_path(p, properties)
            except Exception:  # noqa: BLE001 - malformed hatch boundary should not abort sheet render
                pass
            return
        super().draw_hatch_entity(entity, properties, loops=loops)


def plain_lookup(doc):
    """An MTEXT's (or an attribute's embedded MTEXT's) plain text by handle, whitespace collapsed."""
    cache: dict[str, str] = {}

    def plain_of(handle: str) -> str:
        if handle not in cache:
            e = doc.entitydb.get(handle)
            txt = ""
            try:
                if e is not None and e.dxftype() == "MTEXT":
                    txt = e.plain_text()
                elif e is not None and getattr(e, "has_embedded_mtext_entity", False):
                    txt = e.virtual_mtext_entity().plain_text()
            except Exception:
                txt = ""
            cache[handle] = " ".join(txt.split())
        return cache[handle]
    return plain_of


def merge_words(texts: list[dict], plain_of) -> list[dict]:
    """One line of one entity as one string: consecutive pieces of the same entity, same size and direction, on one
    baseline, are joined; whether a space parts them is read from the entity's own text (ezdxf's measured word
    widths are too rough to tell a space from a style change inside a word)."""
    out: list[dict] = []
    for t in texts:
        prev = out[-1] if out else None
        if prev is not None and prev["handle"] and prev["handle"] == t["handle"] and prev.get("layer") == t.get("layer") \
                and abs(prev["cap"] - t["cap"]) < 1e-6 * max(1.0, t["cap"]) \
                and all(abs(x - y) < 1e-6 * max(1.0, abs(x)) for x, y in zip(prev["m"][:4], t["m"][:4])):
            a, b, c, d, e, f = prev["m"]
            dx, dy = t["m"][4] - e, t["m"][5] - f
            along = (dx * a + dy * b) / (a * a + b * b)                    # glyph units along the line
            across = abs(dx * c + dy * d) / max(c * c + d * d, 1e-12)       # glyph units off it
            if across < 0.2 * t["cap"] and along > 0:
                plain = plain_of(t["handle"])
                tail = prev["text"].split(" ")[-1]
                sep = "" if (tail + t["text"]) in plain and (tail + " " + t["text"]) not in plain else " "
                prev["text"] = prev["text"] + sep + t["text"]
                prev["width"] = along + t["width"]
                continue
        out.append(dict(t))
    return out


def text_corners(t: dict) -> list[tuple[float, float]]:
    """A text line's four corners in paper units: its width along the line, its cap height across it."""
    a, b, c, d, e, f = t["m"]
    w, h = t["width"], t["cap"]
    return [(e, f), (e + a * w, f + b * w), (e + c * h, f + d * h), (e + a * w + c * h, f + b * w + d * h)]


def pdf_string(s: str) -> bytes:
    b = s.encode("cp1252", errors="replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def mark_paper_viewport(layout) -> None:
    """The frontend leaves out the one viewport marked active (status 1), taking it for the sheet's own paper view,
    and draws the rest. DWG readers often mark every viewport active, so the first, which may be the drawing's real
    view, was left out (VA SD211313-02 lost its detail). Mark the sheet's own viewport, found as: the one its layout
    names; else the one whose view is its own frame (centre and height unscaled); else the first. The rest are
    numbered after it."""
    vps = [vp for vp in layout.query("VIEWPORT") if vp.dxf.get("status", 1) > 0]
    if len(vps) < 2:
        return
    named = layout.dxf_layout.dxf.get("viewport_handle")
    def frames_itself(vp) -> bool:
        c, v = vp.dxf.center, vp.dxf.view_center_point
        h, vh = vp.dxf.height, vp.dxf.view_height
        tol = 1e-6 * max(1.0, abs(h))
        return abs(c.x - v.x) < tol and abs(c.y - v.y) < tol and abs(h - vh) < tol
    paper = next((vp for vp in vps if vp.dxf.handle == named), None) or next((vp for vp in vps if frames_itself(vp)), None) or vps[0]
    paper.dxf.status = 1
    for i, vp in enumerate(v for v in vps if v is not paper):
        vp.dxf.status = 2 + i


def unwrap_degenerate_mtext(doc) -> None:
    """An MTEXT frame whose width is (nearly) zero means "do not wrap" to AutoCAD; ezdxf's layout takes it as a frame
    with no room and leaves the text out (VA SD233100-13 lost its whole duct-bracing table). Such a width is set to 0,
    which ezdxf, too, reads as no wrapping."""
    for e in doc.entitydb.values():
        if e.dxftype() == "MTEXT" and e.dxf.hasattr("width"):
            w, h = e.dxf.width, e.dxf.get("char_height", 1.0) or 1.0
            if 0 < w < 1e-6 * max(1.0, abs(h)):
                e.dxf.width = 0


def _estimate_layout_span(doc, layout) -> float:
    xs: list[float] = []
    ys: list[float] = []
    if layout.name != "Model":
        try:
            vps = list(layout.query("VIEWPORT"))
            # Skip status==1 paper frame viewport if there are other viewports or drawn entities
            candidates = [vp for vp in vps if int(vp.dxf.get("status", 1) or 0) > 1] if len(vps) > 1 else vps
            for vp in candidates:
                c = vp.dxf.get("center")
                w = float(vp.dxf.get("width") or 0.0)
                h = float(vp.dxf.get("height") or 0.0)
                if c is not None and w > 0.0 and h > 0.0:
                    xs.extend([float(c.x) - w / 2.0, float(c.x) + w / 2.0])
                    ys.extend([float(c.y) - h / 2.0, float(c.y) + h / 2.0])
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            extmin = doc.header.get("$EXTMIN")
            extmax = doc.header.get("$EXTMAX")
            if extmin is not None and extmax is not None:
                dx = float(extmax[0]) - float(extmin[0])
                dy = float(extmax[1]) - float(extmin[1])
                if 0.01 < dx < 1e9 and 0.01 < dy < 1e9:
                    return max(dx, dy)
        except Exception:  # noqa: BLE001
            pass

    try:
        for i, ent in enumerate(layout):
            if i >= 300:
                break
            et = ent.dxftype()
            if et == "LINE":
                xs.extend([float(ent.dxf.start.x), float(ent.dxf.end.x)])
                ys.extend([float(ent.dxf.start.y), float(ent.dxf.end.y)])
            elif et == "CIRCLE":
                c = ent.dxf.center
                r = float(ent.dxf.radius or 0.0)
                xs.extend([float(c.x) - r, float(c.x) + r])
                ys.extend([float(c.y) - r, float(c.y) + r])
            elif et == "LWPOLYLINE":
                for p in ent.get_points("xy"):
                    xs.append(float(p[0]))
                    ys.append(float(p[1]))
                    if len(xs) >= 1200:
                        break
            elif et in ("INSERT", "TEXT", "MTEXT"):
                pt = ent.dxf.get("insert")
                if pt is not None:
                    xs.append(float(pt.x))
                    ys.append(float(pt.y))
    except Exception:  # noqa: BLE001
        pass

    if len(xs) >= 2:
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        if 0.01 < span < 1e9:
            return span

    if layout.name != "Model":
        try:
            pw = float(layout.dxf_layout.dxf.get("paper_width") or 0.0)
            ph = float(layout.dxf_layout.dxf.get("paper_height") or 0.0)
            if pw > 0.01 and ph > 0.01:
                return max(pw, ph)
            if int(layout.dxf_layout.dxf.get("plot_paper_units", 0) or 0) == 1:
                return 841.0
        except Exception:  # noqa: BLE001
            pass
        return 36.0

    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    return 50000.0 if insunits == 4 else 100.0


def render_layout(doc, layout, *, dxf_size_bytes: int = 0, full_hatches: bool = False) -> tuple[Recorder, TextPipeline]:
    if layout.name != "Model":
        mark_paper_viewport(layout)
    rec = Recorder()
    try:
        entity_count = len(layout) + (
            len(doc.modelspace()) if layout.name != "Model" and len(layout.query("VIEWPORT")) > 1 else 0
        )
    except Exception:  # noqa: BLE001
        entity_count = 0
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    span = _estimate_layout_span(doc, layout)
    is_large = (not full_hatches) and (
        entity_count >= 500 or dxf_size_bytes >= 512_000 or insunits == 4 or span >= 500.0
    )
    fast_text = entity_count >= 500 or dxf_size_bytes >= 512_000
    flat_dist = max(1e-5, min(25.0, span / 2500.0)) if is_large else min(0.01, max(1e-5, span / 2500.0))
    pipe = TextPipeline(rec, fast_text=fast_text)
    # Pictures are left out (a missing one would otherwise be drawn as its file's path, which the sheet does not print)
    # and counted.
    cfg = Configuration(
        lineweight_policy=LineweightPolicy.ABSOLUTE,
        image_policy=ImagePolicy.IGNORE,
        line_policy=LinePolicy.SOLID if is_large else LinePolicy.APPROXIMATE,
        hatch_policy=HatchPolicy.NORMAL,
        circle_approximation_count=24 if is_large else 64,
        max_flattening_distance=flat_dist,
        hatching_timeout=1.0,
        min_hatch_line_distance=max(1e-5, flat_dist),
        infinite_line_length=max(1.0, min(span * 1.25, 1000.0)),
    )
    # ezdxf prints what it skips ("skipping MTEXT(#2A836) - …") to stdout; it is kept as the sheet's report instead.
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        _AdaptiveFrontend(
            RenderContext(doc),
            pipe,
            cfg,
            simplify_pattern_hatches=is_large,
        ).draw_layout(layout, finalize=True)
    rec.skipped = [line.strip() for line in printed.getvalue().splitlines() if line.strip()]
    rec.pictures = len(layout.query("IMAGE")) + (len(doc.modelspace().query("IMAGE")) if layout.name != "Model" and len(layout.query("VIEWPORT")) > 1 else 0)
    return rec, pipe


def page_stream(rec: Recorder, texts: list[dict], k: float, ox: float, oy: float, layer_tag) -> bytes:
    """The sheet's content: fills, lines, then text, each run of one layer inside that layer's optional content group
    (`layer_tag` names a layer's group on the page)."""
    X = lambda x: (x - ox) * k + MARGIN_PT
    Y = lambda y: (y - oy) * k + MARGIN_PT
    out: list[bytes] = [b"1 J 1 j 0 g 0 G\n"]
    current = [None]

    def enter(layer: str) -> None:
        if layer != current[0]:
            if current[0] is not None:
                out.append(b"EMC\n")
            out.append(b"/OC /%s BDC\n" % layer_tag(layer))
            current[0] = layer

    for rings, layer in rec.fills:
        enter(layer)
        out.append(b"".join(b"%.2f %.2f m " % (X(pts[0][0]), Y(pts[0][1])) + b" ".join(b"%.2f %.2f l" % (X(x), Y(y)) for x, y in pts[1:]) + b" h "
                            for pts in rings) + b"f*\n")
    last = None
    for lw, pts, layer in rec.lines:
        enter(layer)
        if lw != last:
            out.append(b"%.2f w\n" % max(0.1, (lw if lw and lw > 0 else 0.25) / 25.4 * 72))
            last = lw
        out.append(b"%.2f %.2f m " % (X(pts[0][0]), Y(pts[0][1])) + b" ".join(b"%.2f %.2f l" % (X(x), Y(y)) for x, y in pts[1:]) + b" S\n")
    # Text in one text object per run of a layer: a marked-content sequence holds whole text objects.
    for i, t in enumerate(texts):
        if t["layer"] != current[0] or i == 0:
            if i > 0:
                out.append(b"ET\n")
            enter(t["layer"])
            out.append(b"BT /F1 1 Tf\n")
        a, b, c, d, e, f = t["m"]
        # The transform maps glyph units, in which the cap height is `cap`, to paper; Courier at size s has cap height
        # 0.571 s, so s = cap / 0.571 glyph units, and paper -> PDF points is the uniform scale k.
        size = t["cap"] / COURIER_CAP
        n = len(t["text"])
        tz = 100.0 if n == 0 else max(1.0, 100.0 * t["width"] / (n * COURIER_ADVANCE * size))
        out.append(b"%.2f Tz %.6f %.6f %.6f %.6f %.3f %.3f Tm (" % (
            tz, a * k * size, b * k * size, c * k * size, d * k * size, X(e), Y(f)) + pdf_string(t["text"]) + b") Tj\n")
    if texts:
        out.append(b"ET\n")
    if current[0] is not None:
        out.append(b"EMC\n")
    return b"".join(out)


def build_pdf_bytes(pages: list[tuple[float, float, bytes, str, list[str]]], title: str, layers: list[str]) -> bytes:
    """Build a minimal PDF 1.5 document from rendered page tuples and return raw bytes."""
    objs: list[bytes] = []
    n_fixed = 4
    first_ocg = n_fixed + 2 * len(pages) + 1
    ocg_ref = {name: b"%d 0 R" % (first_ocg + j) for j, name in enumerate(layers)}
    kids = " ".join(f"{n_fixed + 1 + 2 * i} 0 R" for i in range(len(pages))).encode()
    labels = b" ".join(b"%d << /P (%s) >>" % (i, pdf_string(name)) for i, (_w, _h, _s, name, _l) in enumerate(pages))
    refs = b" ".join(ocg_ref[name] for name in layers)
    oc = b" /OCProperties << /OCGs [" + refs + b"] /D << /Order [" + refs + b"] /ON [" + refs + b"] >> >>" if layers else b""
    objs.append(b"<< /Type /Catalog /Pages 2 0 R /PageLabels << /Nums [" + labels + b"] >>" + oc + b" >>")
    objs.append(b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(pages))
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
    objs.append(b"<< /Title (" + pdf_string(title) + b") /Producer (OpenTakeoff cad_to_pdf, ezdxf) >>")
    for i, (w, h, stream, _name, used) in enumerate(pages):
        data = zlib.compress(stream)
        props = b" ".join(b"/L%d %s" % (layers.index(name), ocg_ref[name]) for name in used)
        res = b"<< /Font << /F1 3 0 R >>" + (b" /Properties << " + props + b" >>" if used else b"") + b" >>"
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Resources " % (w, h) + res + b" /Contents %d 0 R >>" % (n_fixed + 2 + 2 * i))
        objs.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream")
    for name in layers:
        objs.append(b"<< /Type /OCG /Name (" + pdf_string(name) + b") >>")
    buf = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for num, body in enumerate(objs, 1):
        offsets.append(len(buf))
        buf += b"%d 0 obj\n" % num + body + b"\nendobj\n"
    xref = len(buf)
    buf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    buf += b"trailer\n<< /Size %d /Root 1 0 R /Info 4 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(buf)


def write_pdf(path: str, pages: list[tuple[float, float, bytes, str, list[str]]], title: str, layers: list[str]) -> None:
    """A minimal PDF 1.5: one standard font (Courier, not embedded), Flate content streams, a page label per sheet
    naming its CAD layout, and one optional content group per CAD layer (`layers`, in the order the drawing first
    draws them; every one on, as plotted), each page naming the layers it draws in (`/L<n>`)."""
    with open(path, "wb") as fh:
        fh.write(build_pdf_bytes(pages, title, layers))


def _write_sheet_preview(
    preview_dir: Path | None,
    page_num: int,
    page_tuple: tuple[float, float, bytes, str, list[str]],
    layers: list[str],
    width: int = 2400,
) -> str | None:
    """Render one emitted page tuple into preview_dir/sheet_NNN.webp using pypdfium2 (best-effort).

    Also stores the single-page vector PDF (sheet_NNN.pdf) so zoomed previews can re-render up to
    4096px on demand with razor-sharp CAD text.
    """
    if preview_dir is None:
        return None
    try:
        try:
            import pdfium_guard  # noqa: F401
        except ImportError:
            pass
        import pypdfium2 as pdfium
        from PIL import Image  # noqa: F401
    except Exception:  # noqa: BLE001
        return None
    try:
        preview_dir.mkdir(parents=True, exist_ok=True)
        single_pdf = build_pdf_bytes([page_tuple], page_tuple[3], list(layers))
        pdf_name = f"sheet_{page_num:03d}.pdf"
        pdf_tmp = preview_dir / f".{pdf_name}.tmp"
        pdf_tmp.write_bytes(single_pdf)
        os.replace(pdf_tmp, preview_dir / pdf_name)
        doc = pdfium.PdfDocument(single_pdf)
        try:
            pg = doc[0]
            try:
                w_pt, h_pt = pg.get_size()
                scale = max(0.05, min(8.0, float(width) / max(float(w_pt), 1.0)))
                if max(float(w_pt), float(h_pt)) * scale > 2800.0:
                    scale = 2800.0 / max(float(w_pt), float(h_pt), 1.0)
                img = pg.render(scale=scale).to_pil().convert("RGB")
                fname = f"sheet_{page_num:03d}.webp"
                out_path = preview_dir / fname
                tmp_path = preview_dir / f".{fname}.tmp"
                img.save(str(tmp_path), format="WEBP", lossless=True, method=0, quality=10)
                os.replace(tmp_path, out_path)
                return fname
            finally:
                pg.close()
        finally:
            doc.close()
    except Exception:  # noqa: BLE001
        return None


def _write_progress(progress_path: Path | None, payload: dict) -> None:
    if progress_path is None:
        return
    try:
        progress_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = progress_path.parent / f".{progress_path.name}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, progress_path)
    except OSError:
        pass


def _trim_extreme_outliers(
    rec_lines: list,
    rec_fills: list,
    texts: list[dict],
    ox: float,
    oy: float,
    mx: float,
    my: float,
) -> tuple[list, list, list[dict], float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for _w, pts, _l in rec_lines:
        for x, y in pts:
            xs.append(x)
            ys.append(y)
    for rings, _l in rec_fills:
        for pts in rings:
            for x, y in pts:
                xs.append(x)
                ys.append(y)
    for t in texts:
        for x, y in text_corners(t):
            xs.append(x)
            ys.append(y)

    if len(xs) < 40:
        return rec_lines, rec_fills, texts, ox, oy, mx, my

    xs_s = sorted(xs)
    ys_s = sorted(ys)
    n = len(xs_s)
    i0 = min(n - 1, max(0, int(0.02 * (n - 1))))
    i1 = min(n - 1, max(i0, int(0.98 * (n - 1))))
    qx0, qx1 = xs_s[i0], xs_s[i1]
    qy0, qy1 = ys_s[i0], ys_s[i1]
    full_w = max(mx - ox, 1e-9)
    full_h = max(my - oy, 1e-9)
    cw = qx1 - qx0
    ch = qy1 - qy0
    if not (cw > 0 and ch > 0 and cw < 0.20 * full_w and ch < 0.20 * full_h):
        return rec_lines, rec_fills, texts, ox, oy, mx, my

    pad = 0.15 * max(cw, ch)
    px0, py0, px1, py1 = qx0 - pad, qy0 - pad, qx1 + pad, qy1 + pad

    def _hit(bx0: float, by0: float, bx1: float, by1: float) -> bool:
        return not (bx1 < px0 or bx0 > px1 or by1 < py0 or by0 > py1)

    kept_lines = [
        item for item in rec_lines
        if item[1] and _hit(
            min(p[0] for p in item[1]),
            min(p[1] for p in item[1]),
            max(p[0] for p in item[1]),
            max(p[1] for p in item[1]),
        )
    ]
    kept_fills = []
    for item in rec_fills:
        pts_all = [p for ring in item[0] for p in ring]
        if pts_all and _hit(
            min(p[0] for p in pts_all),
            min(p[1] for p in pts_all),
            max(p[0] for p in pts_all),
            max(p[1] for p in pts_all),
        ):
            kept_fills.append(item)
    kept_texts = []
    for t in texts:
        cs = text_corners(t)
        if cs and _hit(
            min(p[0] for p in cs),
            min(p[1] for p in cs),
            max(p[0] for p in cs),
            max(p[1] for p in cs),
        ):
            kept_texts.append(t)

    kxs = (
        [x for _w, pts, _l in kept_lines for x, _y in pts]
        + [x for rings, _l in kept_fills for pts in rings for x, _y in pts]
        + [x for t in kept_texts for x, _y in text_corners(t)]
    )
    kys = (
        [y for _w, pts, _l in kept_lines for _x, y in pts]
        + [y for rings, _l in kept_fills for pts in rings for _x, y in pts]
        + [y for t in kept_texts for _x, y in text_corners(t)]
    )
    if not kxs:
        return rec_lines, rec_fills, texts, ox, oy, mx, my
    return kept_lines, kept_fills, kept_texts, min(kxs), min(kys), max(kxs), max(kys)


def _paper_space_scale(lay, span: float) -> float:
    plot_paper_units = int(lay.dxf_layout.dxf.get("plot_paper_units", 0) or 0)
    base_k = PAPER_PT.get(plot_paper_units, 72.0)
    try:
        scale_num = float(lay.dxf_layout.dxf.get("scale_numerator") or 0.0)
        scale_den = float(lay.dxf_layout.dxf.get("scale_denominator") or 0.0)
    except (TypeError, ValueError):
        scale_num, scale_den = 0.0, 0.0
    try:
        pw = float(lay.dxf_layout.dxf.get("paper_width") or 0.0)
        ph = float(lay.dxf_layout.dxf.get("paper_height") or 0.0)
    except (TypeError, ValueError):
        pw, ph = 0.0, 0.0
    paper_pt = max(pw, ph) * (72.0 / 25.4) if (pw > 0.0 and ph > 0.0) else 0.0

    k = base_k
    if scale_num > 0.0 and scale_den > 0.0 and abs(scale_num / scale_den - 1.0) > 1e-6:
        cand = base_k * (scale_num / scale_den)
        if 500.0 <= span * cand <= PDF_MAX_PT - 2 * MARGIN_PT:
            k = cand

    if span * k < 500.0:
        cands = [m for m in (10.0, 100.0, 1000.0) if 500.0 <= span * k * m <= 4000.0]
        if cands:
            if 500.0 <= paper_pt <= 4000.0:
                best_m = min(cands, key=lambda m: abs(span * k * m - paper_pt))
            else:
                pref = [m for m in cands if 700.0 <= span * k * m <= 3600.0] or cands
                best_m = min(pref, key=lambda m: abs(span * k * m - 2384.0))
            k *= best_m
        elif 500.0 <= paper_pt <= 4000.0:
            k = max(k, (paper_pt - 2 * MARGIN_PT) / span)
        else:
            k = (MODEL_SHEET_IN * 72.0) / span
    elif plot_paper_units == 0 and span * k > 6000.0 and 500.0 <= span * (72.0 / 25.4) <= 4000.0:
        k = 72.0 / 25.4

    return min(k, (PDF_MAX_PT - 2 * MARGIN_PT) / span)


def sheets_of(doc) -> tuple[list, str]:
    """Real paper-space layouts (with a viewport or drawn entities) in tab order; else model space."""
    import cad_sheets

    layouts = [doc.layouts.get(name) for name in doc.layouts.names_in_taborder() if name != "Model"]
    real = [lay for lay in layouts if cad_sheets.is_real_paper_layout(lay)]
    if len(real) == 1:
        ps_lay = real[0]
        named = None
        try:
            dxf_lay = getattr(ps_lay, "dxf_layout", None)
            if dxf_lay is not None:
                named = dxf_lay.dxf.get("viewport_handle")
        except Exception:  # noqa: BLE001
            named = None
        active_vps = [vp for vp in ps_lay.query("VIEWPORT") if vp.dxf.get("status", 1) > 0]
        model_vps = [vp for vp in active_vps if not cad_sheets._is_paper_canvas_viewport(vp, named)]
        msp = doc.modelspace()
        if (len(ps_lay) < 80 or len(model_vps) == 0) and len(msp) >= 200:
            try:
                rec, pipe = render_layout(doc, msp)
                texts = merge_words(pipe.texts, plain_lookup(doc))
                frames = cad_sheets.detect_model_frames(doc, rec, texts)
                if len(frames) >= 2:
                    return [msp], "model_frames"
            except Exception:  # noqa: BLE001
                pass
    if real:
        return real, "paper_space"
    return [doc.modelspace()], "model_single"


def _emit_sheet_page(
    doc,
    lay,
    rec_lines: list,
    rec_fills: list,
    texts: list[dict],
    layer_tag,
    layers: list[str],
    *,
    bbox_override: tuple[float, float, float, float] | None = None,
    frame_index: int = 0,
    frame_name: str = "",
    sheet_no: str = "",
    sheet_title: str = "",
    split_mode: str = "paper_space",
    skipped: list[str] | None = None,
    pictures: int = 0,
    index_titles: dict[str, str] | None = None,
) -> tuple[tuple[float, float, bytes, str, list[str]], dict, dict, dict] | None:
    import cad_sheets

    if bbox_override is not None:
        ox, oy, mx, my = bbox_override
    else:
        corners = [c for t in texts for c in text_corners(t)]
        xs = (
            [x for _w, pts, _l in rec_lines for x, _y in pts]
            + [x for rings, _l in rec_fills for pts in rings for x, _y in pts]
            + [x for x, _y in corners]
        )
        ys = (
            [y for _w, pts, _l in rec_lines for _x, y in pts]
            + [y for rings, _l in rec_fills for pts in rings for _x, y in pts]
            + [y for _x, y in corners]
        )
        if not xs:
            return None
        ox, oy, mx, my = min(xs), min(ys), max(xs), max(ys)
        rec_lines, rec_fills, texts, ox, oy, mx, my = _trim_extreme_outliers(
            rec_lines, rec_fills, texts, ox, oy, mx, my
        )

    if isinstance(index_titles, dict):
        parsed_idx = cad_sheets.extract_drawing_index_from_cad_texts(texts, (ox, oy, mx, my))
        for k_no, k_title in parsed_idx.items():
            index_titles.setdefault(k_no, k_title)

    if not sheet_no or not sheet_title:
        auto_no, auto_title = cad_sheets.extract_layout_title(doc, lay, (ox, oy, mx, my), texts)
        if not sheet_no and auto_no:
            sheet_no = auto_no
        if not sheet_title and auto_title:
            sheet_title = auto_title

    if sheet_no and not sheet_title and isinstance(index_titles, dict):
        norm_no = re.sub(r"[\s\-_]", "", sheet_no.upper())
        if index_titles.get(norm_no):
            sheet_title = index_titles[norm_no]

    span = max(mx - ox, my - oy, 1e-9)
    if lay.name == "Model":
        k = MODEL_SHEET_IN * 72 / span
    else:
        k = _paper_space_scale(lay, span)
    k = min(k, (PDF_MAX_PT - 2 * MARGIN_PT) / span)
    w, h = (mx - ox) * k + 2 * MARGIN_PT, (my - oy) * k + 2 * MARGIN_PT

    rec_box = Recorder()
    rec_box.lines = rec_lines
    rec_box.fills = rec_fills
    stream = page_stream(rec_box, texts, k, ox, oy, layer_tag)
    used = list(dict.fromkeys([layer for _r, layer in rec_fills] + [layer for _w, _p, layer in rec_lines] + [t["layer"] for t in texts]))
    page_label = frame_name or lay.name
    page_tuple = (w, h, stream, page_label, used)
    dump_entry = {"layout": page_label, "texts": [t["text"] for t in texts]}
    rep_entry = {
        "layout": page_label,
        "sheet_no": sheet_no,
        "sheet_title": sheet_title,
        "text_lines": len(texts),
        "line_paths": len(rec_lines),
        "fills": len(rec_fills),
        "layers": len(used),
        "pictures": pictures,
        "width_in": round(w / 72, 2),
        "height_in": round(h / 72, 2),
        **({"skipped": skipped[:20], "skipped_count": len(skipped)} if skipped else {}),
    }
    meta_entry = cad_sheets.compute_sheet_cad_meta(
        doc,
        lay,
        (ox, oy, mx, my),
        k,
        w,
        h,
        texts,
        used,
        frame_index=frame_index,
        frame_name=frame_name,
        sheet_no=sheet_no,
        sheet_title=sheet_title,
        split_mode=split_mode,
    )
    return page_tuple, dump_entry, rep_entry, meta_entry


def convert(
    src: str,
    dst: str,
    texts_out: str | None = None,
    meta_out: str | None = None,
    explicit_norm_frames: list[list[float]] | None = None,
    *,
    progress_file: str | None = None,
    preview_dir: str | None = None,
    full_hatches: bool = False,
) -> dict:
    import cad_sheets

    src_path = Path(src)
    progress_path = Path(progress_file) if progress_file else None
    preview_path = Path(preview_dir) if preview_dir else None

    if src_path.suffix.lower() == ".dwg":
        from reading.cad import dwg_to_dxf
        data = src_path.read_bytes()
        dxf_bytes, dwg_rep = dwg_to_dxf(data)
        with tempfile.TemporaryDirectory(prefix="otp-dwg2dxf-") as td:
            dxf_p = Path(td) / "converted.dxf"
            dxf_p.write_bytes(dxf_bytes)
            report = convert(
                str(dxf_p),
                dst,
                texts_out=texts_out,
                meta_out=meta_out,
                explicit_norm_frames=explicit_norm_frames,
                progress_file=progress_file,
                preview_dir=preview_dir,
                full_hatches=full_hatches,
            )
            report["converted_from"] = "dwg"
            report["dwg"] = dwg_rep
            return report

    dxf_size_bytes = src_path.stat().st_size if src_path.is_file() else 0
    progress_state: dict = {
        "stage": "reading_cad",
        "pct_inner": 0.05,
        "message": "Reading CAD entities...",
        "sheets_done": 0,
        "sheets_total": 0,
        "current_sheet": "",
        "sheets": [],
    }
    _write_progress(progress_path, progress_state)

    recovered = 0
    try:
        doc = ezdxf.readfile(src)
    except Exception:
        doc, auditor = recover.readfile(src)
        recovered = len(auditor.errors)
    unwrap_degenerate_mtext(doc)
    plain_of = plain_lookup(doc)
    pages, report, dumped, meta_sheets = [], [], [], []
    cad_index_titles: dict[str, str] = {}
    layers: list[str] = []   # every layer drawn on any sheet, in the order the drawing first draws them

    def layer_tag(name: str) -> bytes:
        if name not in layers:
            layers.append(name)
        return b"L%d" % layers.index(name)

    selected_layouts, split_mode = sheets_of(doc)
    layout_total = len(selected_layouts)
    progress_state.update({
        "stage": "detecting_sheets",
        "pct_inner": 0.25,
        "message": "Detecting drawing sheets...",
        "sheets_total": layout_total if split_mode == "paper_space" else 0,
    })
    _write_progress(progress_path, progress_state)

    def _record_emitted(pt, de, re_row, me, *, total_est: int) -> None:
        pages.append(pt)
        dumped.append(de)
        report.append(re_row)
        meta_sheets.append(me)
        page_num = len(pages)
        prev_file = _write_sheet_preview(preview_path, page_num, pt, layers)
        done_count = page_num
        tot = max(done_count, int(total_est or 0))
        progress_state["sheets"].append({
            "page": page_num,
            "layout": re_row["layout"],
            "sheet_no": str(me.get("sheet_no") or ""),
            "sheet_title": str(me.get("sheet_title") or ""),
            "width_in": re_row["width_in"],
            "height_in": re_row["height_in"],
            **({"preview_file": prev_file} if prev_file else {}),
        })
        progress_state.update({
            "stage": "rendering_sheets",
            "pct_inner": 0.30 + 0.62 * (done_count / max(1, tot)),
            "message": f"Rendered {done_count} of {tot} sheet{'s' if tot != 1 else ''}",
            "sheets_done": done_count,
            "sheets_total": tot,
            "current_sheet": str(me.get("sheet_no") or re_row["layout"] or f"Sheet {page_num}"),
        })
        _write_progress(progress_path, progress_state)

    for lay in selected_layouts:
        try:
            rec, pipe = render_layout(doc, lay, dxf_size_bytes=dxf_size_bytes, full_hatches=full_hatches)
        except (TooComplex, MemoryError):
            raise
        except Exception as exc:  # noqa: BLE001 - isolate bad Paper-Space layout when others exist
            if layout_total <= 1:
                raise
            report.append({"layout": lay.name, "error": str(exc)})
            continue
        texts = merge_words(pipe.texts, plain_of)

        # In Model Space, detect side-by-side title-block frames and emit 1 PDF page per frame
        if lay.name == "Model":
            frames = []
            if explicit_norm_frames and len(explicit_norm_frames) >= 2:
                bounds = cad_sheets.content_bounds(rec.lines, rec.fills, texts)
                if bounds is not None:
                    ax0, ay0, ax1, ay1 = bounds
                    aw, ah = max(1e-6, ax1 - ax0), max(1e-6, ay1 - ay0)
                    for idx, nf in enumerate(explicit_norm_frames):
                        if len(nf) != 4:
                            continue
                        nx0, ny0, nx1, ny1 = [max(0.0, min(1.0, float(v))) for v in nf]
                        # Note: image normalized coords use top-left origin; CAD Y increases upward
                        cx0 = ax0 + min(nx0, nx1) * aw
                        cx1 = ax0 + max(nx0, nx1) * aw
                        cy0 = ay1 - max(ny0, ny1) * ah
                        cy1 = ay1 - min(ny0, ny1) * ah
                        if cx1 > cx0 and cy1 > cy0:
                            frames.append({
                                "frame_index": idx,
                                "bbox": [cx0, cy0, cx1, cy1],
                                "name": f"Sheet-{idx + 1}",
                                "sheet_no": "",
                                "sheet_title": "",
                                "source": "vision_frames",
                            })
            if not frames:
                frames = cad_sheets.detect_model_frames(doc, rec, texts)

            if len(frames) >= 2:
                split_mode = "model_frames"
                total_frames = len(frames)
                progress_state.update({
                    "stage": "rendering_sheets",
                    "pct_inner": 0.30,
                    "message": f"Detected {total_frames} sheets in Model Space...",
                    "sheets_total": total_frames,
                })
                _write_progress(progress_path, progress_state)
                buckets = cad_sheets.partition_geometry_by_frames(rec.lines, rec.fills, texts, frames)
                for fr, (f_lines, f_fills, f_texts) in zip(frames, buckets):
                    if not f_lines and not f_fills and not f_texts:
                        continue
                    fb = tuple(fr["bbox"])
                    emitted = _emit_sheet_page(
                        doc,
                        lay,
                        f_lines,
                        f_fills,
                        f_texts,
                        layer_tag,
                        layers,
                        bbox_override=fb,
                        frame_index=int(fr.get("frame_index") or 0),
                        frame_name=str(fr.get("name") or ""),
                        sheet_no=str(fr.get("sheet_no") or ""),
                        sheet_title=str(fr.get("sheet_title") or ""),
                        split_mode=split_mode,
                        skipped=rec.skipped,
                        pictures=rec.pictures,
                        index_titles=cad_index_titles,
                    )
                    if emitted is not None:
                        _record_emitted(*emitted, total_est=total_frames)
                continue

        emitted = _emit_sheet_page(
            doc,
            lay,
            rec.lines,
            rec.fills,
            texts,
            layer_tag,
            layers,
            frame_index=len(pages),
            frame_name=lay.name,
            split_mode=split_mode,
            skipped=rec.skipped,
            pictures=rec.pictures,
            index_titles=cad_index_titles,
        )
        if emitted is None:
            report.append({"layout": lay.name, "empty": True})
            continue
        _record_emitted(*emitted, total_est=max(1, layout_total))

    if cad_index_titles:
        for rep_row in report:
            if not isinstance(rep_row, dict) or rep_row.get("empty") or rep_row.get("error"):
                continue
            rno = str(rep_row.get("sheet_no") or "").strip()
            rtitle = str(rep_row.get("sheet_title") or "").strip()
            if rno and not rtitle:
                filled = cad_index_titles.get(re.sub(r"[\s\-_]", "", rno.upper()))
                if filled:
                    rep_row["sheet_title"] = filled
        for me_row in meta_sheets:
            if not isinstance(me_row, dict):
                continue
            rno = str(me_row.get("sheet_no") or "").strip()
            rtitle = str(me_row.get("sheet_title") or "").strip()
            if rno and not rtitle:
                filled = cad_index_titles.get(re.sub(r"[\s\-_]", "", rno.upper()))
                if filled:
                    me_row["sheet_title"] = filled
        for ps_row in progress_state.get("sheets") or []:
            if not isinstance(ps_row, dict):
                continue
            rno = str(ps_row.get("sheet_no") or "").strip()
            rtitle = str(ps_row.get("sheet_title") or "").strip()
            if rno and not rtitle:
                filled = cad_index_titles.get(re.sub(r"[\s\-_]", "", rno.upper()))
                if filled:
                    ps_row["sheet_title"] = filled

    if not pages:
        raise ValueError("the drawing has nothing to draw on any layout or in model space")
    progress_state.update({
        "stage": "saving",
        "pct_inner": 0.95,
        "message": "Writing vector PDF...",
    })
    _write_progress(progress_path, progress_state)
    write_pdf(dst, pages, src.replace("\\", "/").rsplit("/", 1)[-1], layers)
    if texts_out:
        with open(texts_out, "w") as fh:
            json.dump(dumped, fh)
    if meta_out:
        insunits_code = int(doc.header.get("$INSUNITS", 0) or 0)
        cad_meta_payload = {
            "version": 1,
            "dxf_version": doc.dxfversion,
            "insunits_code": insunits_code,
            "insunits": cad_sheets.INSUNITS_MAP.get(insunits_code, ("unitless", None))[0],
            "split_mode": split_mode,
            "sheets": meta_sheets,
        }
        with open(meta_out, "w", encoding="utf-8") as fh:
            json.dump(cad_meta_payload, fh, ensure_ascii=False)
    return {"dxf_version": doc.dxfversion, "recovered_errors": recovered, "split_mode": split_mode, "sheets": report}


def main() -> None:
    args = sys.argv[1:]
    texts_out = None
    if "--texts" in args:
        i = args.index("--texts")
        texts_out = args[i + 1]
        del args[i:i + 2]
    meta_out = None
    if "--meta" in args:
        i = args.index("--meta")
        meta_out = args[i + 1]
        del args[i:i + 2]
    explicit_frames = None
    if "--frames-json" in args:
        i = args.index("--frames-json")
        with open(args[i + 1], encoding="utf-8") as fh:
            explicit_frames = json.load(fh)
        del args[i:i + 2]
    progress_file = None
    if "--progress-file" in args:
        i = args.index("--progress-file")
        progress_file = args[i + 1]
        del args[i:i + 2]
    preview_dir = None
    if "--preview-dir" in args:
        i = args.index("--preview-dir")
        preview_dir = args[i + 1]
        del args[i:i + 2]
    full_hatches = False
    if "--full-hatches" in args:
        full_hatches = True
        args.remove("--full-hatches")
    global MAX_PATHS
    if "--max-paths" in args:
        i = args.index("--max-paths")
        MAX_PATHS = int(args[i + 1])
        del args[i:i + 2]
    try:
        print(json.dumps({
            "ok": True,
            **convert(
                args[0],
                args[1],
                texts_out,
                meta_out=meta_out,
                explicit_norm_frames=explicit_frames,
                progress_file=progress_file,
                preview_dir=preview_dir,
                full_hatches=full_hatches,
            ),
        }))
    except TooComplex as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)
    except MemoryError:
        print(json.dumps({"ok": False, "error": "the drawing is too complex to draw within the memory limit"}))
        sys.exit(1)
    except Exception as e:  # reported to the caller in words, not as a trace
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
