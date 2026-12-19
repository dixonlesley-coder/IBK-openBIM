"""2D CAD/PDF -> 3D Architectural, Structural, and MEP BIM Builder.

Orchestrates level detection, multi-sheet structural grid alignment, and
unified 3D solid synthesis from:
  - Architectural: Takeoff Canvas shapes (``annotations.json``), cached
    ``plan_models.py`` wall/window detections, cached ``door_detect.py`` doors,
    and CAD/PDF vector wall geometry (``.cad_meta.json`` / ``pdfdoc``).
  - Structural: ``rebar_details.resolve_project_rebar(project_id)`` members
    (``K1``, ``B1``, ``TB1``, ``PC1``, ``PL1``, ...) combined with linked
    Canvas shapes, plan-sheet tag coordinates, and structural grid lattices.
  - MEP: ``mep_plan_bridge`` local plan readers (linear networks, grids,
    risers, devices) + ``mep_api.seed_model`` + engineering solve + 3D clash
    check against freshly synced ``ifc/obstacles.json``.

Safety rule: elements marked ``manual_edit=True`` or ``reviewed=True`` are
NEVER overwritten or removed on rebuild.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import bim_model
import mep_api
import mep_estimating_bridge as est_bridge
import page_tools
import rebar_details
import store
from export_units import M_PER_FT
from project_lock import project_write_lock

if TYPE_CHECKING:
    import pdfdoc
else:
    class _LazyPdfDoc:
        __slots__ = ("_mod",)

        def __init__(self) -> None:
            object.__setattr__(self, "_mod", None)

        def _load(self):
            mod = object.__getattribute__(self, "_mod")
            if mod is None:
                import pdfdoc as _pdfdoc

                object.__setattr__(self, "_mod", _pdfdoc)
                if globals().get("pdfdoc") is self:
                    globals()["pdfdoc"] = _pdfdoc
                mod = _pdfdoc
            return mod

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._load(), attr)

    pdfdoc = _LazyPdfDoc()

log = logging.getLogger("spline.bim_builder")

PX_PER_PT = 2.0
VALID_DISCIPLINES: tuple[str, ...] = ("architectural", "structural", "mep")

_WALL_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:A[-_]?WALL|WALL|DINDING|PART(?:ITION)?|MASONRY|BATA|ARS[-_]?DINDING|ARCH[-_]?WALL)",
    re.I,
)
_WALL_TRADE_RE = re.compile(
    r"\b(?:wall|walls|partition|partitions|framing|drywall|gypsum|masonry|brick|cmu|dinding|bata|partisi)\b",
    re.I,
)
_DOOR_RE = re.compile(r"(?<![a-z])(?:door|doors|pintu|entry|egress|gate)(?![a-z])", re.I)
_WINDOW_RE = re.compile(
    r"(?<![a-z])(?:win|window|windows|jendela|glazing|glaz|boven|storefront|curtain\s*wall|louv(?:er|re))(?![a-z])",
    re.I,
)
_BOVEN_RE = re.compile(r"(?<![a-z])(?:bv|boven|high\s*win|transom)(?![a-z0-9])", re.I)
_NON_WALL_LAYER_RE = re.compile(
    r"(?:^|[-_\s])(?:GRID|GRIDS|BORDER|TITLE|FRAME|TB|DIM|DIMS|DIMENSION|"
    r"ANNO|NOTE|NOTES|FURN|FURNITURE|SANITARY|FIXTURE|DOOR|PINTU|WIN(?:DOW)?|"
    r"JENDELA|GLAZ\w*|CURTAIN|OPENING|HATCH)(?:$|[-_\s0-9])",
    re.I,
)
_SLAB_ARCH_RE = re.compile(
    r"\b(?:floor|flooring|room|tile|carpet|lvt|vct|terrazzo|wood|vinyl|finish|lantai|ruang|slab)\b",
    re.I,
)
_MEP_TRADE_RE = re.compile(
    r"\b(?:plumbing|hvac|mechanical|fire|sprinkler|hydrant|electrical|lighting|power|conduit|duct|pipe)\b",
    re.I,
)
_MEP_SHEET_RE = re.compile(
    r"(?:^(?:M|E|P|FP|FA|EL|PL|ME|HV)\d|\b(?:MEP|HVAC|PLUMB\w*|MECH\w*|ELEC\w*|FIRE|SPRINKLER|HYDRANT|SANITARY|WATER|DUCT|RISER|POWER|LIGHTING)\b)",
    re.I,
)
_RISER_SHEET_RE = re.compile(r"\b(?:RISER|ISOMETRIC|SCHEMATIC|DIAGRAM|STACK)\b", re.I)
_STRUCT_SHEET_RE = re.compile(
    r"(?:^(?:S|ST)\d|\b(?:STRUCT\w*|STRUKTUR|FRAMING|FOUNDATION|PONDASI|KOLOM|BALOK|SLOOF|COLUMN|BEAM|SLAB|PELAT)\b)",
    re.I,
)
_ARCH_SHEET_RE = re.compile(
    r"(?:^(?:A|AR)\d|\b(?:ARCH\w*|ARSITEK\w*|FLOOR\s*PLAN|DENAH|LAYOUT|PARTITION|REFLECTED|FINISH)\b)",
    re.I,
)
_NON_PLAN_SHEET_RE = re.compile(
    r"\b(?:SECTIONS?|POTONGAN|ELEVATIONS?|TAMPAK|DETAILS?|SCHEDULES?|DAFTAR|LEGENDS?|COVERS?|NOTES|INDEX)\b",
    re.I,
)
_FLOOR_PLAN_EXPLICIT_RE = re.compile(
    r"\b(?:FLOOR\s+PLAN|DENAH\s+(?:LANTAI|LT|PONDASI|BALOK|KOLOM|ATAP|ROOF))\b",
    re.I,
)
_AUX_SHEET_RE = re.compile(
    r"\b(?:"
    r"SITE\s*PLAN|DENAH\s*SITUASI|"
    r"POS\s*(?:SATPAM|JAGA)|GUARD\s*HOUSE|SECURITY\s*POST|"
    r"KANTIN|CANTEEN|GAPURA|LAPANGAN|"
    r"RUANG\s*UTILITAS|UTILITY\s*ROOM|"
    r"PAGAR|FENCE|"
    r"DENAH\s*TANGGA|DETAIL\s*TANGGA|"
    r"TITIK\s*PANCANG|PILING\s*PLAN|"
    r"RANGKA\s*ATAP"
    r")\b",
    re.I,
)
_NON_WALL_ARCH_PLAN_RE = re.compile(
    r"\b(?:"
    r"PLAFON[D]?|CEILING|RCP|"
    r"FINISHING\s*LANTAI|POLA\s*LANTAI|FLOOR\s*FINISH(?:ING)?|"
    r"ATAP|ROOF|"
    r"PENEMPATAN\s*KUSEN|KUSEN"
    r")\b",
    re.I,
)
_PRIMARY_ARCH_FLOOR_PLAN_RE = re.compile(
    r"(?:^A[-_.]?2[-_.]?\d|\bDENAH\s+LANTAI\b|\bFLOOR\s+PLAN\b)",
    re.I,
)


def _is_auxiliary_sheet(sh_row: Mapping[str, Any]) -> bool:
    """Return True for site/outbuilding/fence/stair/pile/truss sheets excluded from 3D floor plans."""
    sno = str(sh_row.get("sheet_no") or "")
    ttl = str(sh_row.get("title") or "")
    lay = str(sh_row.get("layout") or "")
    sid_s = str(sh_row.get("sheet_id") or "")
    blob = f"{sno} {ttl} {lay} {sid_s}".strip()
    return bool(_AUX_SHEET_RE.search(blob))
_DOOR_TAG_WORD_RE = re.compile(r"^(?:D|DR|P|PJ)\s*[-.]?\s*\d{1,3}[A-Z]?$", re.I)
_WINDOW_TAG_WORD_RE = re.compile(r"^(?:W|WIN|J|BV)\s*[-.]?\s*\d{1,3}[A-Z]?$", re.I)


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw or "")).strip("_") or "item"


def _num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _sheet_pdf_path_and_page(project_id: str, sheet_id: str) -> tuple[Path, int]:
    """Return ``(pdf_path, one_based_page_no)`` for ``sheet_id``."""
    fname, one_based = page_tools.parse_key(sheet_id)
    root = (store.PROJECTS_DIR / project_id / "source").resolve()
    path = (root / Path(fname).name).resolve()
    return path, max(1, int(one_based))


def _sheet_size_px(project_id: str, sheet_id: str, mechx: Mapping[str, Any] | None = None) -> tuple[float, float]:
    got = mep_api._sheet_px(project_id, sheet_id)
    if got is not None and got[0] > 0 and got[1] > 0:
        return float(got[0]), float(got[1])
    pdf_path, page_1 = _sheet_pdf_path_and_page(project_id, sheet_id)
    if pdf_path.is_file() and pdf_path.suffix.lower() == ".cad":
        try:
            import cad_scene
            sc = cad_scene.load_cad_scene(pdf_path.parent, sheet_id)
            vp = sc.get("viewport") or {}
            if float(vp.get("logical_w") or 0) > 0 and float(vp.get("logical_h") or 0) > 0:
                return float(vp["logical_w"]), float(vp["logical_h"])
        except Exception:  # noqa: BLE001
            pass
    elif pdf_path.is_file():
        try:
            with pdfdoc.open_pdf(pdf_path) as doc:
                if 1 <= page_1 <= len(doc):
                    rect = doc[page_1 - 1].rect
                    return float(rect.width) * PX_PER_PT, float(rect.height) * PX_PER_PT
        except Exception:  # noqa: BLE001
            pass
    if isinstance(mechx, Mapping):
        tk = page_tools.parse_key(sheet_id)
        for s in mechx.get("sheets") or []:
            if isinstance(s, Mapping) and s.get("id") and page_tools.parse_key(str(s["id"])) == tk:
                w, h = _num(s.get("w")), _num(s.get("h"))
                if w > 0 and h > 0:
                    return w, h
    return 1584.0, 1224.0


def _cad_meta_for_sheet(project_id: str, sheet_id: str) -> dict[str, Any] | None:
    pdf_path, page_1 = _sheet_pdf_path_and_page(project_id, sheet_id)
    meta_path = store.cad_meta_path(project_id, pdf_path.name) or pdf_path.with_name(f"{pdf_path.stem}.cad_meta.json")
    entry: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            sheets = raw.get("sheets") if isinstance(raw, Mapping) else None
            if isinstance(sheets, list) and 0 <= page_1 - 1 < len(sheets) and isinstance(sheets[page_1 - 1], Mapping):
                entry = dict(sheets[page_1 - 1])
        except (OSError, ValueError):
            pass
    if pdf_path.suffix.lower() == ".cad" and pdf_path.is_file():
        try:
            import cad_scene
            sc = cad_scene.load_cad_scene(pdf_path.parent, sheet_id)
            vp = sc.get("viewport") or {}
            units = sc.get("units") or {}
            if vp.get("units_per_px"):
                entry.setdefault("units_per_px", float(vp["units_per_px"]))
            if units.get("code"):
                entry.setdefault("insunits", str(units["code"]))
            if sc.get("sheet_no"):
                entry.setdefault("sheet_no", str(sc["sheet_no"]))
            if sc.get("sheet_title"):
                entry.setdefault("sheet_title", str(sc["sheet_title"]))
            if sc.get("layout"):
                entry.setdefault("layout", str(sc["layout"]))
        except Exception:  # noqa: BLE001
            pass
    return entry or None


def _resolve_sheet_alignment(
    project_id: str,
    sheet_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the alignment dict for ``sheet_id``, falling back cleanly to ``sheet_origin``."""
    aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    tk = page_tools.parse_key(sheet_id)
    if sheet_id in aligns and isinstance(aligns[sheet_id], Mapping):
        al = dict(aligns[sheet_id])
        if _num(al.get("meters_per_px")) > 0:
            return al
    for sid, entry in aligns.items():
        if isinstance(entry, Mapping) and page_tools.parse_key(str(sid)) == tk:
            al = dict(entry)
            if _num(al.get("meters_per_px")) > 0:
                return al

    # Resolve mpp from annotations.json -> mep_model.json -> .cad_meta.json -> default 0.02
    mpp = 0.0
    for s in ann.get("sheets") or []:
        if isinstance(s, Mapping) and s.get("sheet_id") and page_tools.parse_key(str(s["sheet_id"])) == tk:
            upp = _num(s.get("units_per_px"))
            if upp > 0:
                mpp = upp * M_PER_FT
                break
    if mpp <= 0 and isinstance(mechx, Mapping):
        cals = (mechx.get("project") or {}).get("calibrations") or {}
        for k, v in cals.items():
            if page_tools.parse_key(str(k)) == tk:
                cand = _num(v.get("meters_per_pixel") if isinstance(v, Mapping) else v)
                if cand > 0:
                    mpp = cand
                    break
    if mpp <= 0:
        cm = _cad_meta_for_sheet(project_id, sheet_id)
        if cm and _num(cm.get("units_per_px")) > 0:
            mpp = _num(cm["units_per_px"]) * M_PER_FT
    if mpp <= 0:
        mpp = 0.02

    # Floor index from mep_model sheetFloors or default 0
    fl_idx = 0
    if isinstance(mechx, Mapping):
        sf = mechx.get("sheetFloors") or {}
        for k, v in sf.items():
            if page_tools.parse_key(str(k)) == tk:
                fl_idx = int(_num(v, 0))
                break

    return {
        "sheet_id": sheet_id,
        "floor_index": fl_idx,
        "floor_name": "",
        "origin_x_px": 0.0,
        "origin_y_px": 0.0,
        "meters_per_px": mpp,
        "rotation_deg": 0.0,
        "method": "sheet_origin",
        "matched_grids": [],
        "confidence": "low",
        "manual_edit": False,
    }


def _px_to_world_m(alignment: Mapping[str, Any], x_px: float, y_px: float) -> tuple[float, float]:
    """Convert sheet canvas pixel ``(x_px, y_px)`` to aligned BIM world SI meters ``(x_m, y_m)``."""
    try:
        import bim_levels
        if hasattr(bim_levels, "sheet_px_to_world_m"):
            wx, wy = bim_levels.sheet_px_to_world_m(alignment, x_px, y_px)
            return round(float(wx), 4), round(float(wy), 4)
    except Exception:  # noqa: BLE001
        pass

    mpp = max(1e-6, _num(alignment.get("meters_per_px"), 0.02))
    ox = _num(alignment.get("origin_x_px"), 0.0)
    oy = _num(alignment.get("origin_y_px"), 0.0)
    rot_deg = _num(alignment.get("rotation_deg"), 0.0)
    dx = (float(x_px) - ox) * mpp
    dy = (float(y_px) - oy) * mpp
    if abs(rot_deg) > 1e-6:
        rad = math.radians(rot_deg)
        c, s = math.cos(rad), math.sin(rad)
        return round(dx * c - dy * s, 4), round(dx * s + dy * c, 4)
    return round(dx, 4), round(dy, 4)


def _is_generic_sheet_title(title: str, sheet_no: str) -> bool:
    t = str(title or "").strip()
    if not t:
        return True
    if sheet_no and t.upper() == str(sheet_no).strip().upper():
        return True
    return bool(re.fullmatch(r"(?:[A-Z]{1,3}[-.]?\d{1,3}[A-Z]?|Sheet\s*\d+)", t, re.I))


def _discover_project_sheets(
    project_id: str,
    ann: Mapping[str, Any],
    bim: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    sheet_ids: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """Collect metadata ``[{sheet_id, sheet_no, title, layout}]`` for all active candidate sheets in the project."""
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    rec = store.get_project(project_id) or {}
    sf_list = [sf for sf in (rec.get("source_files") or []) if isinstance(sf, Mapping) and sf.get("name")]
    superseded_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("superseded_by")}
    attachment_names = {Path(str(sf["name"])).name for sf in sf_list if sf.get("kind") == "attachment"}
    active_sf_names = {
        Path(str(sf["name"])).name
        for sf in sf_list
        if not sf.get("superseded_by") and sf.get("kind") != "attachment"
    }
    src_dir = store.PROJECTS_DIR / project_id / "source"
    has_src_files_on_disk = src_dir.is_dir() and (any(src_dir.glob("*.pdf")) or any(src_dir.glob("*.cad")))

    def _is_active_sheet_file(sid: str) -> bool:
        if not sid:
            return False
        fname = Path(page_tools.parse_key(sid)[0]).name
        if fname in superseded_names or fname in attachment_names:
            return False
        if sf_list and fname not in active_sf_names:
            return False
        if has_src_files_on_disk and not (src_dir / fname).is_file():
            return False
        return True

    def _add(sid: str, sheet_no: str = "", title: str = "", layout: str = "") -> None:
        if not _is_active_sheet_file(sid):
            return
        k = page_tools.parse_key(sid)
        sno_clean = str(sheet_no or "").strip()
        ttl_clean = str(title or "").strip()
        lay_clean = str(layout or "").strip()
        cur = by_key.get(k)
        if cur is None:
            by_key[k] = {"sheet_id": sid, "sheet_no": sno_clean, "title": ttl_clean, "layout": lay_clean}
        else:
            if sno_clean and not cur["sheet_no"]:
                cur["sheet_no"] = sno_clean
            if lay_clean and not cur["layout"]:
                cur["layout"] = lay_clean
            if ttl_clean:
                if not cur["title"]:
                    cur["title"] = ttl_clean
                elif _is_generic_sheet_title(cur["title"], cur["sheet_no"]) and not _is_generic_sheet_title(ttl_clean, cur["sheet_no"] or sno_clean):
                    cur["title"] = ttl_clean

    try:
        import plan_index
        summary = plan_index.summary(project_id, sheets=True) or {}
        for sh in summary.get("sheets") or []:
            if isinstance(sh, Mapping) and not sh.get("superseded_by"):
                sid = str(sh.get("sheet_id") or sh.get("key") or "")
                _add(sid, str(sh.get("sheet_no") or ""), str(sh.get("title") or ""))
    except Exception:  # noqa: BLE001
        pass

    for s in ann.get("sheets") or []:
        if isinstance(s, Mapping) and s.get("sheet_id"):
            _add(str(s["sheet_id"]), "", str(s.get("label") or s.get("page_label") or ""))

    for sh in ann.get("shapes") or []:
        if isinstance(sh, Mapping) and sh.get("sheet_id"):
            _add(str(sh["sheet_id"]))

    for sid in (bim.get("sheet_alignments") or {}).keys():
        _add(str(sid))

    if isinstance(mechx, Mapping):
        for s in mechx.get("sheets") or []:
            if isinstance(s, Mapping) and s.get("id"):
                _add(str(s["id"]), "", str(s.get("name") or ""))

    if src_dir.is_dir():
        for pdf in sorted(src_dir.glob("*.pdf")):
            if pdf.name.startswith("ifc_storey_") or not _is_active_sheet_file(pdf.name):
                continue
            try:
                with pdfdoc.open_pdf(pdf) as doc:
                    n_pages = len(doc)
            except Exception:  # noqa: BLE001
                n_pages = 1
            if n_pages <= 1:
                _add(pdf.name)
            else:
                for p in range(1, n_pages + 1):
                    _add(page_tools.sheet_key(pdf.name, p))
        for cad_f in sorted(src_dir.glob("*.cad")):
            if not _is_active_sheet_file(cad_f.name):
                continue
            try:
                import cad_scene
                manifest = cad_scene.read_cad_manifest(src_dir, cad_f.name)
                for row in manifest.get("sheets") or []:
                    sid = str(row.get("sheet_id") or "")
                    if sid:
                        _add(
                            sid,
                            str(row.get("sheet_no") or ""),
                            str(row.get("sheet_title") or ""),
                            str(row.get("layout") or ""),
                        )
            except Exception:  # noqa: BLE001
                _add(cad_f.name)

    if sheet_ids:
        wanted = {page_tools.parse_key(str(s)) for s in sheet_ids if str(s).strip()}
        out = [v for k, v in by_key.items() if k in wanted]
        for s in sheet_ids:
            k = page_tools.parse_key(str(s))
            if k not in by_key and _is_active_sheet_file(str(s)):
                out.append({"sheet_id": str(s), "sheet_no": "", "title": "", "layout": ""})
        return out

    return list(by_key.values())


# ── Geometry helpers ────────────────────────────────────────────────────────


def _parse_thickness_m(text: str, default: float = 0.15) -> float:
    m_mm = re.search(r"(\d{2,3})\s*mm\b", text, re.I)
    if m_mm:
        val = float(m_mm.group(1)) / 1000.0
        if 0.05 <= val <= 0.8:
            return round(val, 4)
    m_cm = re.search(r"(\d{1,2})\s*cm\b", text, re.I)
    if m_cm:
        val = float(m_cm.group(1)) / 100.0
        if 0.05 <= val <= 0.8:
            return round(val, 4)
    m_in = re.search(r'(\d+(?:\.\d+)?)\s*(?:"|in\b)', text, re.I)
    if m_in:
        val = float(m_in.group(1)) * 0.0254
        if 0.05 <= val <= 0.8:
            return round(val, 4)
    return default


def _convert_dim_val_m(
    val: float,
    raw_num_str: str,
    unit_tok: str,
    *,
    default_unit: str = "mm",
    is_sill: bool = False,
    key_hint: str = "",
) -> float:
    u = str(unit_tok or "").strip().lower()
    if u in ('"', "”", "″", "in", "inch", "inches"):
        return val * 0.0254
    if u in ("'", "’", "′", "ft", "feet"):
        return val * 0.3048
    if u == "mm":
        return val / 1000.0
    if u == "cm":
        return val / 100.0
    if u == "m":
        return val

    kh = str(key_hint or "").upper()
    if kh.endswith("_IN") or "INCH" in kh:
        return val * 0.0254
    if kh.endswith("_FT") or "FEET" in kh:
        return val * 0.3048
    if kh.endswith("_CM"):
        return val / 100.0
    if kh.endswith("_MM"):
        return val / 1000.0
    if kh.endswith("_M"):
        return val

    du = str(default_unit or "mm").strip().lower()
    if du in ("in", "inch", "inches"):
        if val >= 300.0:
            return val / 1000.0
        if is_sill:
            return val * 0.0254 if val > 4.0 else val
        return val * 0.0254 if val >= 10.0 else val
    if du in ("ft", "feet"):
        if val >= 300.0:
            return val / 1000.0
        return val * 0.3048 if val >= 1.0 else val
    if du == "cm":
        if val >= 800.0:
            return val / 1000.0
        if is_sill:
            return val / 100.0 if val > 4.0 else val
        return val / 100.0 if val >= 15.0 else val
    if du == "m":
        if val >= 100.0:
            return val / 1000.0
        return val

    # Default mm
    if is_sill:
        return val / 1000.0 if val > 10.0 else val
    if "." in raw_num_str and val <= 8.0:
        return val
    return val / 1000.0 if val >= 100.0 else val


def _parse_dim_token_m(
    raw_str: str,
    *,
    default_unit: str = "mm",
    is_sill: bool = False,
    key_hint: str = "",
) -> float | None:
    s = str(raw_str or "").strip()
    if not s:
        return None
    m_ft_in = re.search(r"(\d+(?:\.\d+)?)\s*['’′]\s*-?\s*(\d+(?:\.\d+)?)?\s*([\"”″])?", s)
    if m_ft_in:
        ft = float(m_ft_in.group(1))
        inch = float(m_ft_in.group(2) or 0.0)
        return ft * 0.3048 + inch * 0.0254
    m_num = re.search(r'(\d+(?:[.,]\d+)?)\s*(\"|”|″|in(?:ch(?:es)?)?|ft|feet|cm|mm|m|\'|’|′)?', s, re.I)
    if not m_num:
        return None
    raw_num = m_num.group(1)
    sv = float(raw_num.replace(",", "."))
    su = m_num.group(2) or ""
    return _convert_dim_val_m(sv, raw_num, su, default_unit=default_unit, is_sill=is_sill, key_hint=key_hint)


def _parse_opening_dims(
    text: str,
    kind: str,
    *,
    attribs: Mapping[str, Any] | None = None,
    bw_m: float = 0.0,
    bh_m: float = 0.0,
    units_code: str = "mm",
) -> tuple[float, float, float]:
    """Parse ``(width_m, height_m, sill_m)`` from block name, labels, ATTRIBs, or block bbox."""
    default_w = 0.9 if kind == "door" else 1.2
    default_h = 2.1 if kind == "door" else 1.2
    default_sill = 0.0 if kind == "door" else 0.9
    du = str(units_code or "mm").strip().lower()

    attr_map = {str(k).strip().upper(): v for k, v in (attribs or {}).items()}
    blob = f"{text} " + " ".join(f"{k}={v}" for k, v in attr_map.items())

    sill_m: float | None = None
    for skey in ("SILL", "SILL_MM", "SILL_IN", "SILL_CM", "SILL_M", "SILL_H", "SILL_HEIGHT"):
        if skey in attr_map and attr_map[skey] not in (None, ""):
            sv = _parse_dim_token_m(str(attr_map[skey]), default_unit=du, is_sill=True, key_hint=skey)
            if sv is not None and 0.0 <= sv <= 4.0:
                sill_m = round(sv, 4)
                break
    if sill_m is None:
        m_sill_txt = re.search(
            r'\bSILL\s*[:=\-]?\s*(\d+(?:[.,]\d+)?\s*(?:\"|\u2033|in|cm|mm|m|\'|ft)?|\d+\s*[\'’′]\s*-?\s*\d*\s*[\"”″]?)',
            blob,
            re.I,
        )
        if m_sill_txt:
            sv = _parse_dim_token_m(m_sill_txt.group(1), default_unit=du, is_sill=True)
            if sv is not None and 0.0 <= sv <= 4.0:
                sill_m = round(sv, 4)
    if sill_m is None:
        sill_m = 1.8 if _BOVEN_RE.search(blob) else default_sill

    w_attr: float | None = None
    h_attr: float | None = None
    for wkey in ("WIDTH", "WIDTH_MM", "WIDTH_IN", "WIDTH_CM", "W"):
        if wkey in attr_map and attr_map[wkey] not in (None, ""):
            wv = _parse_dim_token_m(str(attr_map[wkey]), default_unit=du, is_sill=False, key_hint=wkey)
            if wv is not None and 0.3 <= wv <= 8.0:
                w_attr = round(wv, 4)
                break
    for hkey in ("HEIGHT", "HEIGHT_MM", "HEIGHT_IN", "HEIGHT_CM", "H"):
        if hkey in attr_map and attr_map[hkey] not in (None, ""):
            hv = _parse_dim_token_m(str(attr_map[hkey]), default_unit=du, is_sill=False, key_hint=hkey)
            if hv is not None and 0.2 <= hv <= 4.5:
                h_attr = round(hv, 4)
                break

    if w_attr is not None and h_attr is not None:
        return w_attr, h_attr, sill_m

    m_pair = re.search(
        r'(\d+(?:\.\d+)?)\s*(\"|”|″|in|ft|cm|mm|m|\')?\s*[x×]\s*(\d+(?:\.\d+)?)\s*(\"|”|″|in|ft|cm|mm|m|\')?',
        blob,
        re.I,
    )
    if m_pair:
        u1 = m_pair.group(2) or m_pair.group(4) or ""
        u2 = m_pair.group(4) or m_pair.group(2) or ""
        w = _convert_dim_val_m(float(m_pair.group(1)), m_pair.group(1), u1, default_unit=du)
        h = _convert_dim_val_m(float(m_pair.group(3)), m_pair.group(3), u2, default_unit=du)
        if 0.3 <= w <= 8.0 and 0.2 <= h <= 4.5:
            return round(w_attr if w_attr is not None else w, 4), round(h_attr if h_attr is not None else h, 4), sill_m

    if w_attr is None:
        m_single = re.search(r'(?:^|[-_\s])(\d{2,4})\s*(\"|”|″|in|ft|cm|mm|m|\')?(?=$|[-_\s])', str(text or ""), re.I)
        if m_single:
            su = m_single.group(2) or ""
            cand_w = _convert_dim_val_m(float(m_single.group(1)), m_single.group(1), su, default_unit=du)
            if 0.4 <= cand_w <= 8.0:
                w_attr = round(cand_w, 4)
    if w_attr is None:
        span_max = max(float(bw_m or 0.0), float(bh_m or 0.0))
        if 0.45 <= span_max <= 6.0:
            w_attr = round(span_max, 4)

    return w_attr or default_w, h_attr or default_h, sill_m


def _seg_distance_and_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Return ``(midpoint_perp_distance, overlap_fraction)`` for nearly-parallel segments."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    adx, ady = ax2 - ax1, ay2 - ay1
    bdx, bdy = bx2 - bx1, by2 - by1
    la = math.hypot(adx, ady)
    lb = math.hypot(bdx, bdy)
    if la < 1e-4 or lb < 1e-4:
        return 1e9, 0.0
    ux, uy = adx / la, ady / la
    vx, vy = bdx / lb, bdy / lb
    if abs(ux * vx + uy * vy) < 0.96:
        return 1e9, 0.0
    # Project b endpoints onto a's axis
    t1 = (bx1 - ax1) * ux + (by1 - ay1) * uy
    t2 = (bx2 - ax1) * ux + (by2 - ay1) * uy
    lo, hi = max(0.0, min(t1, t2)), min(la, max(t1, t2))
    ov = max(0.0, hi - lo)
    if ov <= 0.0:
        return 1e9, 0.0
    # Perpendicular distance of b midpoint to line a
    bmx, bmy = 0.5 * (bx1 + bx2), 0.5 * (by1 + by2)
    perp = abs((bmx - ax1) * (-uy) + (bmy - ay1) * ux)
    return perp, ov / min(la, lb)


def _is_duplicate_wall(
    cand: tuple[float, float, float, float],
    existing: Sequence[Mapping[str, Any]],
    floor_index: int,
    tol_m: float = 0.30,
) -> bool:
    la = math.hypot(cand[2] - cand[0], cand[3] - cand[1])
    for w in existing:
        if int(w.get("floor_index") or 0) != floor_index:
            continue
        wx1, wy1, wx2, wy2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
        lb = math.hypot(wx2 - wx1, wy2 - wy1)
        perp, ov_frac = _seg_distance_and_overlap(cand, (wx1, wy1, wx2, wy2))
        if perp <= tol_m and ov_frac >= 0.55:
            ov_on_cand = ov_frac * min(la, lb) / max(1e-6, la)
            if la <= lb * 1.35 or ov_on_cand >= 0.55:
                return True
    return False


def _point_to_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> tuple[float, float, float]:
    """Return ``(distance, along_m, seg_len)`` from ``(px, py)`` to segment ``(x1,y1)->(x2,y2)``."""
    dx, dy = x2 - x1, y2 - y1
    seg_len = math.hypot(dx, dy)
    if seg_len < 1e-6:
        return math.hypot(px - x1, py - y1), 0.0, 0.0
    t = ((px - x1) * dx + (py - y1) * dy) / (seg_len * seg_len)
    t_clamped = max(0.0, min(1.0, t))
    qx = x1 + t_clamped * dx
    qy = y1 + t_clamped * dy
    return math.hypot(px - qx, py - qy), t_clamped * seg_len, seg_len


# ── Architectural Extraction ────────────────────────────────────────────────


def _extract_native_cad_walls(
    src_dir: Path,
    sheet_id: str,
    alignment: Mapping[str, Any],
    floor_index: int,
    floor_height_m: float,
    existing_walls: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract walls (native WALL primitives + double-line wall pairs) and door/window openings from a `.cad` scene."""
    import cad_scene
    import sheet_image

    try:
        scene = cad_scene.load_cad_scene(src_dir, sheet_id)
    except Exception:  # noqa: BLE001
        return [], []

    frame = scene.get("frame") or scene.get("extents") or {}
    try:
        fx0, fy0 = float(frame["minX"]), float(frame["minY"])
        fw = max(1e-9, float(frame["maxX"]) - fx0)
        fh = max(1e-9, float(frame["maxY"]) - fy0)
    except (KeyError, TypeError, ValueError):
        return [], []

    vp = scene.get("viewport") or {}
    w_px = max(1.0, float(vp.get("logical_w") or 2400.0))
    h_px = max(1.0, float(vp.get("logical_h") or 1695.0))
    units_obj = scene.get("units") or {}
    m_per_u = float(units_obj.get("meters_per_unit") or 0.001)
    units_code = str(units_obj.get("code") or "mm").strip().lower()
    safe_sid = _safe_id(sheet_id)
    layer_map = {str(l["name"]): l for l in (scene.get("layers") or []) if isinstance(l, Mapping) and l.get("name")}
    blocks = scene.get("blocks") or {}

    def to_world(wx: float, wy: float) -> tuple[float, float]:
        px_x = (float(wx) - fx0) / fw * w_px
        px_y = (1.0 - (float(wy) - fy0) / fh) * h_px
        return _px_to_world_m(alignment, px_x, px_y)

    walls: list[dict[str, Any]] = []
    openings: list[dict[str, Any]] = []
    wall_layer_segs: list[tuple[float, float, float, float]] = []
    general_segs: list[tuple[float, float, float, float]] = []
    rect_walls: list[tuple[float, float, float, float, float]] = []

    def _walk(ent: Mapping[str, Any], *, depth: int = 0, parent_layer: str | None = None) -> None:
        lay_name = str(ent.get("layer") or "0")
        if lay_name == "0" and parent_layer:
            lay_name = parent_layer
        lay = layer_map.get(lay_name)
        if lay is not None and (not lay.get("on", True) or lay.get("frozen", False)):
            return
        is_wall_layer = bool(lay_name and _WALL_LAYER_RE.search(lay_name))
        is_non_wall_layer = bool(lay_name and _NON_WALL_LAYER_RE.search(lay_name))
        et = ent.get("type")

        if et == "WALL":
            pts = ent.get("pts") or []
            thick_m = max(0.05, min(1.0, float(ent.get("thickness") or (0.15 / m_per_u)) * m_per_u))
            h_m = max(0.3, min(20.0, float(ent["height"]) * m_per_u)) if ent.get("height") else floor_height_m
            w_type = str(ent.get("wall_type") or "Masonry")
            raw_ops = ent.get("openings") or []
            cum_m = 0.0
            for si in range(len(pts) - 1):
                wx1, wy1 = to_world(pts[si][0], pts[si][1])
                wx2, wy2 = to_world(pts[si + 1][0], pts[si + 1][1])
                seg_len = math.hypot(wx2 - wx1, wy2 - wy1)
                if seg_len < 0.15:
                    cum_m += seg_len
                    continue
                if not _is_duplicate_wall((wx1, wy1, wx2, wy2), [*existing_walls, *walls], floor_index):
                    wall_ops = []
                    for op in raw_ops:
                        if not isinstance(op, Mapping):
                            continue
                        off_m = float(op.get("offset") or 0.0) * m_per_u
                        op_seg = op.get("seg_index")
                        if op_seg is not None and int(op_seg) != si:
                            continue
                        if op_seg is None and not (cum_m <= off_m <= cum_m + seg_len):
                            continue
                        local_off = off_m if op_seg is not None else (off_m - cum_m)
                        okind = "window" if str(op.get("kind") or "").lower() == "window" else "door"
                        ow = max(0.3, min(seg_len - 0.1, float(op.get("width") or (0.9 / m_per_u)) * m_per_u))
                        oh = max(0.3, min(h_m - 0.05, float(op.get("height") or ((2.1 if okind == "door" else 1.2) / m_per_u)) * m_per_u))
                        osill = max(0.0, float(op.get("sill") or ((0.0 if okind == "door" else 0.9) / m_per_u)) * m_per_u)
                        wall_ops.append(bim_model.normalize_opening({
                            "kind": okind,
                            "offset_m": round(max(0.05, min(local_off, seg_len - ow - 0.05)), 4),
                            "width_m": round(ow, 4),
                            "height_m": round(oh, 4),
                            "sill_m": round(osill, 4),
                            "tag": str(op.get("tag") or ("W" if okind == "window" else "D")),
                            "source": "cad_native",
                        }))
                    walls.append(bim_model.normalize_element({
                        "id": f"cad_wall_{safe_sid}_{len(walls) + 1}",
                        "kind": "wall",
                        "discipline": "architectural",
                        "name": str(ent.get("name") or f"CAD Wall {len(walls) + 1}"),
                        "tag": str(ent.get("tag") or "W"),
                        "floor_index": floor_index,
                        "x1_m": wx1,
                        "y1_m": wy1,
                        "x2_m": wx2,
                        "y2_m": wy2,
                        "thickness_m": thick_m,
                        "height_m": h_m,
                        "z_offset_m": 0.0,
                        "material": w_type,
                        "openings": wall_ops,
                        "source": "cad_native",
                        "source_sheet": sheet_id,
                        "manual_edit": False,
                        "reviewed": False,
                    }))
                cum_m += seg_len
        elif et == "LINE":
            if is_non_wall_layer:
                return
            wx1, wy1 = to_world(ent["x1"], ent["y1"])
            wx2, wy2 = to_world(ent["x2"], ent["y2"])
            if math.hypot(wx2 - wx1, wy2 - wy1) >= 0.60:
                (wall_layer_segs if is_wall_layer else general_segs).append((wx1, wy1, wx2, wy2))
        elif et == "LWPOLYLINE":
            if is_non_wall_layer:
                return
            pts = ent.get("pts") or []
            closed = bool(ent.get("closed"))
            has_bulge = any(len(p) >= 3 and abs(float(p[2] or 0.0)) > 1e-6 for p in pts)
            if has_bulge:
                sampled_cad = cad_scene._sample_lwpoly_pts(pts, closed)
                wpts = [to_world(px, py) for px, py in sampled_cad]
                min_seg = 0.15 if is_wall_layer else 0.60
                for a, b in zip(wpts, wpts[1:]):
                    if math.hypot(b[0] - a[0], b[1] - a[1]) >= min_seg:
                        (wall_layer_segs if is_wall_layer else general_segs).append((a[0], a[1], b[0], b[1]))
                return
            wpts = [to_world(p[0], p[1]) for p in pts if len(p) >= 2]
            if closed and len(wpts) == 4 and (is_wall_layer or depth == 0):
                raw_xs = [float(p[0]) for p in pts if len(p) >= 2]
                raw_ys = [float(p[1]) for p in pts if len(p) >= 2]
                if raw_xs and raw_ys and (max(raw_xs) - min(raw_xs)) >= 0.85 * fw and (max(raw_ys) - min(raw_ys)) >= 0.85 * fh:
                    return
                xs = [p[0] for p in wpts]
                ys = [p[1] for p in wpts]
                dx, dy = max(xs) - min(xs), max(ys) - min(ys)
                short_s, long_s = min(dx, dy), max(dx, dy)
                if 0.06 <= short_s <= 0.45 and long_s >= 0.60:
                    if dx >= dy:
                        ym = 0.5 * (min(ys) + max(ys))
                        rect_walls.append((min(xs), ym, max(xs), ym, short_s))
                    else:
                        xm = 0.5 * (min(xs) + max(xs))
                        rect_walls.append((xm, min(ys), xm, max(ys), short_s))
                    return
            seq = [*wpts, wpts[0]] if (closed and len(wpts) >= 3) else wpts
            for a, b in zip(seq, seq[1:]):
                if math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.60:
                    (wall_layer_segs if is_wall_layer else general_segs).append((a[0], a[1], b[0], b[1]))
        elif et == "ARC":
            if not is_wall_layer or is_non_wall_layer:
                return
            cx_a = float(ent.get("cx") or 0.0)
            cy_a = float(ent.get("cy") or 0.0)
            r_a = abs(float(ent.get("r") or 0.0))
            sa_a = float(ent.get("startAngle") or 0.0)
            ea_a = float(ent.get("endAngle") or 0.0)
            if r_a * m_per_u >= 0.25:
                arc_pts = cad_scene._sample_arc_pts(cx_a, cy_a, r_a, sa_a, ea_a, steps=24)
                w_arc = [to_world(px, py) for px, py in arc_pts]
                for a, b in zip(w_arc, w_arc[1:]):
                    if math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.15:
                        wall_layer_segs.append((a[0], a[1], b[0], b[1]))
        elif et == "INSERT":
            bname = str(ent.get("block") or "")
            attribs = ent.get("attribs") if isinstance(ent.get("attribs"), Mapping) else {}
            is_door_blk = bool(_DOOR_RE.search(bname) or (_DOOR_RE.search(lay_name) and not _WINDOW_RE.search(bname)))
            is_win_blk = bool(_WINDOW_RE.search(bname) or (_WINDOW_RE.search(lay_name) and not _DOOR_RE.search(bname))) and not is_door_blk
            blk = blocks.get(bname)
            if is_door_blk or is_win_blk:
                okind = "window" if is_win_blk else "door"
                wx, wy = to_world(ent.get("x") or 0.0, ent.get("y") or 0.0)
                bw_m, bh_m = 0.0, 0.0
                if isinstance(blk, Mapping) and blk.get("entities"):
                    try:
                        geom_ents = [
                            ce for ce in (blk.get("entities") or [])
                            if isinstance(ce, Mapping) and ce.get("type") not in ("ATTDEF", "TEXT", "MTEXT")
                        ]
                        if geom_ents:
                            clean_blocks = {
                                **blocks,
                                bname: {**blk, "entities": geom_ents},
                            }
                            bb = cad_scene._entity_bbox_local(dict(ent), clean_blocks)
                            if bb is not None:
                                bw_m = abs(bb[2] - bb[0]) * m_per_u
                                bh_m = abs(bb[3] - bb[1]) * m_per_u
                    except Exception:  # noqa: BLE001
                        pass
                ow, oh, osill = _parse_opening_dims(
                    bname, okind, attribs=attribs, bw_m=bw_m, bh_m=bh_m, units_code=units_code
                )
                op_tag = str(attribs.get("TAG") or attribs.get("MARK") or bname or ("W" if okind == "window" else "D")).strip()[:24].upper()
                openings.append({
                    "kind": okind,
                    "x_m": wx,
                    "y_m": wy,
                    "width_m": ow,
                    "height_m": oh,
                    "sill_m": osill,
                    "tag": op_tag,
                    "floor_index": floor_index,
                    "source_sheet": sheet_id,
                    "from_insert": True,
                })
                return
            if depth < 5 and not is_non_wall_layer and isinstance(blk, Mapping):
                base = blk.get("base") or [0.0, 0.0]
                ox, oy = float(base[0]), float(base[1])
                sx, sy = float(ent.get("sx") or 1.0), float(ent.get("sy") or 1.0)
                rot = math.radians(float(ent.get("rotation") or 0.0))
                ca, sa = math.cos(rot), math.sin(rot)
                m_a, m_b = ca * sx, sa * sx
                m_c, m_d = -sa * sy, ca * sy
                m_tx = float(ent.get("x") or 0.0) - (m_a * ox + m_c * oy)
                m_ty = float(ent.get("y") or 0.0) - (m_b * ox + m_d * oy)
                mat = (m_a, m_b, m_c, m_d, m_tx, m_ty)
                for ce in blk.get("entities") or []:
                    if isinstance(ce, Mapping):
                        _walk(cad_scene._transform_entity(dict(ce), mat), depth=depth + 1, parent_layer=lay_name)

    for ent in scene.get("entities") or []:
        if isinstance(ent, Mapping):
            _walk(ent)

    rect_walls.sort(key=lambda r: -math.hypot(r[2] - r[0], r[3] - r[1]))
    for x1, y1, x2, y2, thick in rect_walls:
        if _is_duplicate_wall((x1, y1, x2, y2), [*existing_walls, *walls], floor_index):
            continue
        walls.append(bim_model.normalize_element({
            "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
            "kind": "wall",
            "discipline": "architectural",
            "name": f"Wall {len(walls) + 1}",
            "tag": "W",
            "floor_index": floor_index,
            "x1_m": x1,
            "y1_m": y1,
            "x2_m": x2,
            "y2_m": y2,
            "thickness_m": thick,
            "height_m": floor_height_m,
            "z_offset_m": 0.0,
            "material": "Masonry",
            "openings": [],
            "source": "cad_vector",
            "source_sheet": sheet_id,
            "manual_edit": False,
            "reviewed": False,
        }))

    pool = wall_layer_segs if wall_layer_segs else general_segs[:600]
    used: set[int] = set()
    for i in range(len(pool)):
        if i in used:
            continue
        a = pool[i]
        best_j = -1
        best_perp = 1e9
        for j in range(i + 1, len(pool)):
            if j in used:
                continue
            perp, ov = _seg_distance_and_overlap(a, pool[j])
            if 0.07 <= perp <= 0.42 and ov >= 0.70 and perp < best_perp:
                best_perp = perp
                best_j = j
        if best_j >= 0:
            used.add(i)
            used.add(best_j)
            b = pool[best_j]
            ax1, ay1, ax2, ay2 = a
            adx, ady = ax2 - ax1, ay2 - ay1
            la = math.hypot(adx, ady)
            ux, uy = adx / la, ady / la
            bx1, by1, bx2, by2 = b
            if (bx2 - bx1) * ux + (by2 - by1) * uy < 0:
                bx1, by1, bx2, by2 = bx2, by2, bx1, by1
            cx1, cy1 = 0.5 * (ax1 + bx1), 0.5 * (ay1 + by1)
            cx2, cy2 = 0.5 * (ax2 + bx2), 0.5 * (ay2 + by2)
            if math.hypot(cx2 - cx1, cy2 - cy1) >= 0.15 and not _is_duplicate_wall(
                (cx1, cy1, cx2, cy2), [*existing_walls, *walls], floor_index
            ):
                walls.append(bim_model.normalize_element({
                    "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": f"Wall {len(walls) + 1}",
                    "tag": "W",
                    "floor_index": floor_index,
                    "x1_m": cx1,
                    "y1_m": cy1,
                    "x2_m": cx2,
                    "y2_m": cy2,
                    "thickness_m": best_perp,
                    "height_m": floor_height_m,
                    "z_offset_m": 0.0,
                    "material": "Masonry",
                    "openings": [],
                    "source": "cad_vector",
                    "source_sheet": sheet_id,
                    "manual_edit": False,
                    "reviewed": False,
                }))

    if wall_layer_segs:
        for i, seg in enumerate(wall_layer_segs):
            if i in used:
                continue
            x1, y1, x2, y2 = seg
            if not _is_duplicate_wall(seg, [*existing_walls, *walls], floor_index):
                walls.append(bim_model.normalize_element({
                    "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": f"Wall {len(walls) + 1}",
                    "tag": "W",
                    "floor_index": floor_index,
                    "x1_m": x1,
                    "y1_m": y1,
                    "x2_m": x2,
                    "y2_m": y2,
                    "thickness_m": 0.15,
                    "height_m": floor_height_m,
                    "z_offset_m": 0.0,
                    "material": "Masonry",
                    "openings": [],
                    "source": "cad_vector",
                    "source_sheet": sheet_id,
                    "manual_edit": False,
                    "reviewed": False,
                }))

    if walls or existing_walls:
        words, _l, _b, _w, _h = sheet_image.cad_scene_words_and_lines(scene)
        for w in words:
            txt = str(w[4] or "").strip()
            if not txt:
                continue
            okind: str | None = None
            if _DOOR_TAG_WORD_RE.match(txt):
                okind = "door"
            elif _WINDOW_TAG_WORD_RE.match(txt):
                okind = "window"
            if okind is None:
                continue
            cx_px = float(w[0] + w[2])
            cy_px = float(w[1] + w[3])
            wx, wy = _px_to_world_m(alignment, cx_px, cy_px)
            openings.append({
                "kind": okind,
                "x_m": wx,
                "y_m": wy,
                "width_m": 0.9 if okind == "door" else 1.2,
                "height_m": 2.1 if okind == "door" else 1.2,
                "sill_m": 0.0 if okind == "door" else 0.9,
                "tag": txt.upper(),
                "floor_index": floor_index,
                "source_sheet": sheet_id,
            })

    return walls, openings


def _extract_cad_pdf_vector_walls(
    project_id: str,
    sheet_id: str,
    alignment: Mapping[str, Any],
    floor_index: int,
    floor_height_m: float,
    existing_walls: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract architectural walls (and door/window tag candidates) from vector CAD/PDF drawings."""
    pdf_path, page_1 = _sheet_pdf_path_and_page(project_id, sheet_id)
    if not pdf_path.is_file():
        return [], []
    if pdf_path.suffix.lower() == ".cad":
        return _extract_native_cad_walls(pdf_path.parent, sheet_id, alignment, floor_index, floor_height_m, existing_walls)

    walls: list[dict[str, Any]] = []
    openings: list[dict[str, Any]] = []
    has_cad_meta = _cad_meta_for_sheet(project_id, sheet_id) is not None
    src_tag = "cad_vector" if has_cad_meta else "pdf_vector"
    safe_sid = _safe_id(sheet_id)

    try:
        with pdfdoc.open_pdf(pdf_path) as doc:
            if not (1 <= page_1 <= len(doc)):
                return [], []
            page = doc[page_1 - 1]
            pw_pt = max(1.0, float(page.rect.width))
            ph_pt = max(1.0, float(page.rect.height))
            drawings = page.get_drawings() or []
    except Exception:  # noqa: BLE001
        return [], []

    # Collect candidate vector lines (world SI meters) separated into explicit wall layers vs general lines
    wall_layer_segs: list[tuple[float, float, float, float]] = []
    general_segs: list[tuple[float, float, float, float]] = []
    rect_walls: list[tuple[float, float, float, float, float]] = []  # (x1, y1, x2, y2, thickness_m)

    margin_x = pw_pt * 0.025
    margin_y = ph_pt * 0.025

    def _in_plan_area(x_pt: float, y_pt: float) -> bool:
        return margin_x <= x_pt <= pw_pt - margin_x and margin_y <= y_pt <= ph_pt - margin_y

    for d in drawings:
        layer = str(d.get("layer") or "")
        is_wall_layer = bool(layer and _WALL_LAYER_RE.search(layer))
        # Skip colored MEP lines when scanning non-wall layers
        col = d.get("color")
        if not is_wall_layer and isinstance(col, (list, tuple)) and len(col) == 3:
            if (max(col) - min(col)) > 0.25:
                continue

        items = d.get("items") or []
        for it in items:
            op = it[0] if it else ""
            if op == "re" and len(it) >= 2:
                r = it[1]
                x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                if not (_in_plan_area(x0, y0) and _in_plan_area(x1, y1)):
                    continue
                if (x1 - x0) > pw_pt * 0.85 or (y1 - y0) > ph_pt * 0.85:
                    continue
                wx0, wy0 = _px_to_world_m(alignment, x0 * PX_PER_PT, y0 * PX_PER_PT)
                wx1, wy1 = _px_to_world_m(alignment, x1 * PX_PER_PT, y1 * PX_PER_PT)
                dx, dy = abs(wx1 - wx0), abs(wy1 - wy0)
                short_s, long_s = min(dx, dy), max(dx, dy)
                if 0.06 <= short_s <= 0.45 and long_s >= 0.60:
                    if dx >= dy:
                        ym = 0.5 * (wy0 + wy1)
                        rect_walls.append((min(wx0, wx1), ym, max(wx0, wx1), ym, short_s))
                    else:
                        xm = 0.5 * (wx0 + wx1)
                        rect_walls.append((xm, min(wy0, wy1), xm, max(wy0, wy1), short_s))
            elif op == "l" and len(it) >= 3:
                p1, p2 = it[1], it[2]
                x1_pt, y1_pt = float(p1.x), float(p1.y)
                x2_pt, y2_pt = float(p2.x), float(p2.y)
                if not (_in_plan_area(x1_pt, y1_pt) and _in_plan_area(x2_pt, y2_pt)):
                    continue
                if abs(x2_pt - x1_pt) > pw_pt * 0.85 or abs(y2_pt - y1_pt) > ph_pt * 0.85:
                    continue
                wx1, wy1 = _px_to_world_m(alignment, x1_pt * PX_PER_PT, y1_pt * PX_PER_PT)
                wx2, wy2 = _px_to_world_m(alignment, x2_pt * PX_PER_PT, y2_pt * PX_PER_PT)
                if math.hypot(wx2 - wx1, wy2 - wy1) < 0.60:
                    continue
                if is_wall_layer:
                    wall_layer_segs.append((wx1, wy1, wx2, wy2))
                else:
                    general_segs.append((wx1, wy1, wx2, wy2))

    # 1. Add rectangular wall solids directly
    for x1, y1, x2, y2, thick in rect_walls:
        if _is_duplicate_wall((x1, y1, x2, y2), [*existing_walls, *walls], floor_index):
            continue
        walls.append(bim_model.normalize_element({
            "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
            "kind": "wall",
            "discipline": "architectural",
            "name": f"Wall {len(walls) + 1}",
            "tag": "W",
            "floor_index": floor_index,
            "x1_m": x1,
            "y1_m": y1,
            "x2_m": x2,
            "y2_m": y2,
            "thickness_m": thick,
            "height_m": floor_height_m,
            "z_offset_m": 0.0,
            "material": "Masonry",
            "openings": [],
            "source": src_tag,
            "source_sheet": sheet_id,
            "manual_edit": False,
            "reviewed": False,
        }))

    # 2. Pair parallel double-line walls (0.08m .. 0.42m apart) — prioritize wall-layer segs
    pool = wall_layer_segs if wall_layer_segs else general_segs[:600]
    used: set[int] = set()
    for i in range(len(pool)):
        if i in used:
            continue
        a = pool[i]
        best_j = -1
        best_perp = 1e9
        for j in range(i + 1, len(pool)):
            if j in used:
                continue
            perp, ov = _seg_distance_and_overlap(a, pool[j])
            if 0.07 <= perp <= 0.42 and ov >= 0.70 and perp < best_perp:
                best_perp = perp
                best_j = j
        if best_j >= 0:
            used.add(i)
            used.add(best_j)
            b = pool[best_j]
            # Compute centerline along the overlapping span
            ax1, ay1, ax2, ay2 = a
            adx, ady = ax2 - ax1, ay2 - ay1
            la = math.hypot(adx, ady)
            ux, uy = adx / la, ady / la
            bx1, by1, bx2, by2 = b
            # Orient b with a
            if (bx2 - bx1) * ux + (by2 - by1) * uy < 0:
                bx1, by1, bx2, by2 = bx2, by2, bx1, by1
            cx1, cy1 = 0.5 * (ax1 + bx1), 0.5 * (ay1 + by1)
            cx2, cy2 = 0.5 * (ax2 + bx2), 0.5 * (ay2 + by2)
            if math.hypot(cx2 - cx1, cy2 - cy1) >= 0.60 and not _is_duplicate_wall(
                (cx1, cy1, cx2, cy2), [*existing_walls, *walls], floor_index
            ):
                walls.append(bim_model.normalize_element({
                    "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": f"Wall {len(walls) + 1}",
                    "tag": "W",
                    "floor_index": floor_index,
                    "x1_m": cx1,
                    "y1_m": cy1,
                    "x2_m": cx2,
                    "y2_m": cy2,
                    "thickness_m": best_perp,
                    "height_m": floor_height_m,
                    "z_offset_m": 0.0,
                    "material": "Masonry",
                    "openings": [],
                    "source": src_tag,
                    "source_sheet": sheet_id,
                    "manual_edit": False,
                    "reviewed": False,
                }))

    # 3. Any remaining unpaired segments on EXPLICIT wall layers -> single-line walls (0.15m)
    if wall_layer_segs:
        for i, seg in enumerate(wall_layer_segs):
            if i in used:
                continue
            x1, y1, x2, y2 = seg
            if not _is_duplicate_wall(seg, [*existing_walls, *walls], floor_index):
                walls.append(bim_model.normalize_element({
                    "id": f"vec_wall_{safe_sid}_{len(walls) + 1}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": f"Wall {len(walls) + 1}",
                    "tag": "W",
                    "floor_index": floor_index,
                    "x1_m": x1,
                    "y1_m": y1,
                    "x2_m": x2,
                    "y2_m": y2,
                    "thickness_m": 0.15,
                    "height_m": floor_height_m,
                    "z_offset_m": 0.0,
                    "material": "Masonry",
                    "openings": [],
                    "source": src_tag,
                    "source_sheet": sheet_id,
                    "manual_edit": False,
                    "reviewed": False,
                }))

    # 4. Scan PDF text for door/window tags (D1, P1, W1, J1) near extracted walls
    if walls or existing_walls:
        try:
            words = pdfdoc.page_words(pdf_path, page=page_1) or []
        except Exception:  # noqa: BLE001
            words = []
        for w in words:
            if len(w) < 5:
                continue
            txt = str(w[4] or "").strip()
            if not txt:
                continue
            kind: str | None = None
            if _DOOR_TAG_WORD_RE.match(txt):
                kind = "door"
            elif _WINDOW_TAG_WORD_RE.match(txt):
                kind = "window"
            if kind is None:
                continue
            cx_px = float(w[0] + w[2])  # ((x0+x1)/2) * PX_PER_PT (2.0) == x0+x1
            cy_px = float(w[1] + w[3])
            wx, wy = _px_to_world_m(alignment, cx_px, cy_px)
            openings.append({
                "kind": kind,
                "x_m": wx,
                "y_m": wy,
                "width_m": 0.9 if kind == "door" else 1.2,
                "height_m": 2.1 if kind == "door" else 1.2,
                "sill_m": 0.0 if kind == "door" else 0.9,
                "tag": txt.upper(),
                "floor_index": floor_index,
                "source_sheet": sheet_id,
            })

    return walls, openings


def _snap_openings_to_walls(
    walls: Sequence[dict[str, Any]],
    candidate_openings: Sequence[Mapping[str, Any]],
) -> int:
    """Snap candidate door & window openings onto nearest wall on the same floor.

    Returns the number of openings attached.
    """
    ordered = sorted(
        candidate_openings,
        key=lambda o: (0 if o.get("from_insert") else 1, -float(o.get("width_m") or 0.0)),
    )
    attached = 0
    for oi, op in enumerate(ordered):
        fl_idx = int(op["floor_index"])
        cx, cy = float(op["x_m"]), float(op["y_m"])
        op_w = float(op.get("width_m") or (0.9 if op.get("kind") == "door" else 1.2))
        op_h = float(op.get("height_m") or (2.1 if op.get("kind") == "door" else 1.2))
        op_sill = float(op.get("sill_m") or 0.0)
        min_wall_len = max(0.35, min(op_w - 0.05, 0.55))
        best_wall: dict[str, Any] | None = None
        best_dist = 1e9
        best_along = 0.0
        best_len = 0.0
        for w in walls:
            if int(w["floor_index"]) != fl_idx:
                continue
            dist, along, wlen = _point_to_segment(cx, cy, w["x1_m"], w["y1_m"], w["x2_m"], w["y2_m"])
            snap_tol = max(1.2, float(w.get("thickness_m") or 0.15) * 4.0)
            if dist <= snap_tol and dist < best_dist and wlen >= min_wall_len:
                best_dist = dist
                best_wall = w
                best_along = along
                best_len = wlen
        if best_wall is None:
            continue
        ow = min(op_w, max(0.3, best_len - 0.04))
        oh = min(op_h, max(0.3, float(best_wall["height_m"]) - op_sill - 0.05))
        offset_m = round(max(0.02, min(best_along - ow * 0.5, best_len - ow - 0.02)), 4)
        new_mid = offset_m + ow * 0.5
        # Deduplicate overlapping/close openings on the same wall
        if any(
            abs((float(ex["offset_m"]) + float(ex["width_m"]) * 0.5) - new_mid) < max(0.45, 0.45 * (float(ex["width_m"]) + ow))
            for ex in best_wall["openings"]
        ):
            continue
        best_wall["openings"].append(bim_model.normalize_opening({
            "id": f"op_{_safe_id(best_wall['id'])}_{len(best_wall['openings']) + 1}",
            "kind": op["kind"],
            "offset_m": offset_m,
            "width_m": ow,
            "height_m": oh,
            "sill_m": op_sill,
            "tag": op.get("tag") or "",
        }, oi))
        best_wall["openings"].sort(key=lambda o: (o["offset_m"], o["id"]))
        attached += 1
    return attached


def _build_architectural_elements(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    target_sheets: Sequence[Mapping[str, Any]],
    rebar_condition_ids: set[str],
    rebar_codes: set[str],
) -> list[dict[str, Any]]:
    walls: list[dict[str, Any]] = []
    slabs: list[dict[str, Any]] = []
    candidate_openings: list[dict[str, Any]] = []

    target_keys = {page_tools.parse_key(str(s["sheet_id"])) for s in target_sheets}
    aux_keys = {
        page_tools.parse_key(str(s["sheet_id"]))
        for s in target_sheets
        if _is_auxiliary_sheet(s)
    }
    grid_env = _grid_envelope(bim)
    has_strong_grid_alignment = grid_env is not None and _count_grid_aligned_sheets(bim) >= 2
    _align_method_cache: dict[str, str] = {}

    def _sheet_align_method(sid_s: str) -> str:
        if not sid_s:
            return "sheet_origin"
        if sid_s not in _align_method_cache:
            al = _resolve_sheet_alignment(project_id, sid_s, bim, ann, mechx)
            _align_method_cache[sid_s] = str(al.get("method") or "sheet_origin").strip().lower()
        return _align_method_cache[sid_s]
    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }

    # 1. Canvas shapes (annotations.json)
    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected"):
            continue
        sid = str(sh.get("sheet_id") or "")
        if not sid or (target_keys and page_tools.parse_key(sid) not in target_keys):
            continue
        cid = str(sh.get("condition_id") or "")
        cond = conds.get(cid) or {}
        if cid in rebar_condition_ids:
            continue
        cond_tag = str(cond.get("rebar_code") or cond.get("finish_tag") or cond.get("tag") or "").strip().upper()
        if cond_tag and cond_tag in rebar_codes:
            continue

        trade = str(cond.get("trade") or "").strip().lower()
        label = " ".join(str(cond.get(k) or "") for k in ("finish_tag", "name", "label", "description")).strip()
        if _MEP_TRADE_RE.search(trade):
            continue

        stype = str(sh.get("type") or "").strip().lower()
        verts = sh.get("verts_norm") or []
        if not verts:
            continue

        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        fl_idx = int(_num(align.get("floor_index"), 0))
        _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
        w_px, h_px = _sheet_size_px(project_id, sid, mechx)
        pts_m = [_px_to_world_m(align, float(v[0]) * w_px, float(v[1]) * h_px) for v in verts if len(v) >= 2]
        if not pts_m:
            continue
        shape_id = _safe_id(str(sh.get("id") or f"sh_{len(walls) + len(slabs) + 1}"))
        is_reviewed = origin.get("reviewed") is not False

        # Doors & Windows
        is_door = bool(_DOOR_RE.search(label) or (_DOOR_RE.search(trade) and not _WINDOW_RE.search(label)))
        is_window = bool(_WINDOW_RE.search(label) or (_WINDOW_RE.search(trade) and not _DOOR_RE.search(label)))
        if is_door or is_window:
            okind = "window" if is_window and not is_door else "door"
            ow, oh, osill = _parse_opening_dims(label, okind)
            if stype == "count":
                for pt in pts_m:
                    candidate_openings.append({
                        "kind": okind,
                        "x_m": pt[0],
                        "y_m": pt[1],
                        "width_m": ow,
                        "height_m": oh,
                        "sill_m": osill,
                        "tag": str(cond.get("finish_tag") or cond.get("tag") or ("W" if okind == "window" else "D")).strip(),
                        "floor_index": fl_idx,
                        "source_sheet": sid,
                    })
            else:
                cx = sum(p[0] for p in pts_m) / len(pts_m)
                cy = sum(p[1] for p in pts_m) / len(pts_m)
                xs = [p[0] for p in pts_m]
                ys = [p[1] for p in pts_m]
                span = max(max(xs) - min(xs), max(ys) - min(ys))
                if 0.35 <= span <= 6.0:
                    ow = round(span, 3)
                candidate_openings.append({
                    "kind": okind,
                    "x_m": cx,
                    "y_m": cy,
                    "width_m": ow,
                    "height_m": oh,
                    "sill_m": osill,
                    "tag": str(cond.get("finish_tag") or cond.get("tag") or ("W" if okind == "window" else "D")).strip(),
                    "floor_index": fl_idx,
                    "source_sheet": sid,
                })
            continue

        # Architectural Walls
        if stype == "polyline" and len(pts_m) >= 2 and (_WALL_TRADE_RE.search(trade) or _WALL_TRADE_RE.search(label)):
            h_ft = _num(cond.get("height_ft"), 0.0)
            h_m = _num(cond.get("height_m"), 0.0) or (h_ft * M_PER_FT if h_ft > 0 else fl_h)
            thick_m = _num(cond.get("thickness_m"), 0.0) or (
                _num(cond.get("thickness_mm"), 0.0) / 1000.0
                if _num(cond.get("thickness_mm"), 0.0) > 0
                else _parse_thickness_m(label, 0.20 if "exterior" in label.lower() else 0.15)
            )
            for si in range(len(pts_m) - 1):
                p1, p2 = pts_m[si], pts_m[si + 1]
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.15:
                    continue
                walls.append(bim_model.normalize_element({
                    "id": f"arch_wall_{shape_id}_{si}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": str(cond.get("name") or f"Wall {len(walls) + 1}"),
                    "tag": str(cond.get("finish_tag") or cond.get("tag") or "W").strip(),
                    "floor_index": fl_idx,
                    "x1_m": p1[0],
                    "y1_m": p1[1],
                    "x2_m": p2[0],
                    "y2_m": p2[1],
                    "thickness_m": thick_m,
                    "height_m": h_m,
                    "z_offset_m": 0.0,
                    "material": str(cond.get("material") or cond.get("name") or "Masonry"),
                    "openings": [],
                    "source": "canvas",
                    "source_sheet": sid,
                    "manual_edit": False,
                    "reviewed": is_reviewed,
                }))
            continue

        # Architectural Floor / Room Slabs
        if stype == "polygon" and len(pts_m) >= 3 and (
            _SLAB_ARCH_RE.search(trade) or _SLAB_ARCH_RE.search(label) or trade in ("", "general", "flooring", "architectural")
        ):
            thick_m = _num(cond.get("thickness_m"), 0.0) or (
                _num(cond.get("thickness_mm"), 0.0) / 1000.0 if _num(cond.get("thickness_mm"), 0.0) > 0 else 0.15
            )
            slabs.append(bim_model.normalize_element({
                "id": f"arch_slab_{shape_id}",
                "kind": "slab",
                "discipline": "architectural",
                "name": str(cond.get("name") or f"Floor Slab {len(slabs) + 1}"),
                "code": str(cond.get("finish_tag") or cond.get("tag") or "").strip().upper(),
                "floor_index": fl_idx,
                "polygon_m": [[p[0], p[1]] for p in pts_m],
                "thickness_m": thick_m,
                "z_offset_m": -thick_m,
                "concrete_grade": "",
                "rebar_code": "",
                "source": "canvas",
                "source_sheet": sid,
                "manual_edit": False,
                "reviewed": is_reviewed,
            }))

    # 2. Cached plan_models.py wall & window detections + cached doors
    project_dir = store.PROJECTS_DIR / project_id
    try:
        import plan_models
        cached_walls = plan_models.cached(project_dir, "walls") or {}
        for sid, read in cached_walls.items():
            sid_key = page_tools.parse_key(sid)
            if not isinstance(read, Mapping) or (target_keys and sid_key not in target_keys) or sid_key in aux_keys:
                continue
            align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
            fl_idx = int(_num(align.get("floor_index"), 0))
            _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
            w_px, h_px = _sheet_size_px(project_id, sid, mechx)
            safe_sid = _safe_id(sid)
            for wi, w_item in enumerate(read.get("walls") or []):
                if not isinstance(w_item, Mapping):
                    continue
                raw_pts = w_item.get("points") or w_item.get("verts_norm") or []
                if not isinstance(raw_pts, list) or len(raw_pts) < 2:
                    continue
                is_norm = all(0.0 <= _num(p[0]) <= 1.05 and 0.0 <= _num(p[1]) <= 1.05 for p in raw_pts if len(p) >= 2)
                img_w = _num(read.get("width") or read.get("img_w"), w_px)
                img_h = _num(read.get("height") or read.get("img_h"), h_px)
                pts_m = []
                for p in raw_pts:
                    if len(p) < 2:
                        continue
                    px_x = float(p[0]) * w_px if is_norm else float(p[0]) * (w_px / max(1.0, img_w))
                    px_y = float(p[1]) * h_px if is_norm else float(p[1]) * (h_px / max(1.0, img_h))
                    pts_m.append(_px_to_world_m(align, px_x, px_y))
                thick_in = _num(w_item.get("thickness_in"), 0.0)
                thick_m = round(thick_in * 0.0254, 4) if 2.0 <= thick_in <= 24.0 else 0.15
                for si in range(len(pts_m) - 1):
                    p1, p2 = pts_m[si], pts_m[si + 1]
                    if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.25:
                        continue
                    if _is_duplicate_wall((p1[0], p1[1], p2[0], p2[1]), walls, fl_idx):
                        continue
                    walls.append(bim_model.normalize_element({
                        "id": f"pm_wall_{safe_sid}_{wi}_{si}",
                        "kind": "wall",
                        "discipline": "architectural",
                        "name": f"Detected Wall {len(walls) + 1}",
                        "tag": "W",
                        "floor_index": fl_idx,
                        "x1_m": p1[0],
                        "y1_m": p1[1],
                        "x2_m": p2[0],
                        "y2_m": p2[1],
                        "thickness_m": thick_m,
                        "height_m": fl_h,
                        "z_offset_m": 0.0,
                        "material": "Masonry",
                        "openings": [],
                        "source": "plan_models",
                        "source_sheet": sid,
                        "manual_edit": False,
                        "reviewed": False,
                    }))

        cached_windows = plan_models.cached(project_dir, "windows") or {}
        for sid, read in cached_windows.items():
            sid_key = page_tools.parse_key(sid)
            if not isinstance(read, Mapping) or (target_keys and sid_key not in target_keys) or sid_key in aux_keys:
                continue
            align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
            fl_idx = int(_num(align.get("floor_index"), 0))
            w_px, h_px = _sheet_size_px(project_id, sid, mechx)
            img_w = _num(read.get("width") or read.get("img_w"), w_px)
            img_h = _num(read.get("height") or read.get("img_h"), h_px)
            boxes = read.get("windows") or read.get("boxes") or []
            for bi, item in enumerate(boxes):
                box = item.get("box") or item.get("bbox") if isinstance(item, Mapping) else (item if isinstance(item, list) else None)
                if not isinstance(box, list) or len(box) < 4:
                    continue
                x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
                is_norm = max(abs(x0), abs(y0), abs(x1), abs(y1)) <= 1.05
                p0 = _px_to_world_m(align, x0 * w_px if is_norm else x0 * (w_px / max(1.0, img_w)),
                                    y0 * h_px if is_norm else y0 * (h_px / max(1.0, img_h)))
                p1 = _px_to_world_m(align, x1 * w_px if is_norm else x1 * (w_px / max(1.0, img_w)),
                                    y1 * h_px if is_norm else y1 * (h_px / max(1.0, img_h)))
                span = max(abs(p1[0] - p0[0]), abs(p1[1] - p0[1]))
                candidate_openings.append({
                    "kind": "window",
                    "x_m": 0.5 * (p0[0] + p1[0]),
                    "y_m": 0.5 * (p0[1] + p1[1]),
                    "width_m": round(max(0.4, min(6.0, span)), 3) if span >= 0.35 else 1.2,
                    "height_m": 1.2,
                    "sill_m": 0.9,
                    "tag": str((item.get("tag") if isinstance(item, Mapping) else "") or f"W{bi + 1}"),
                    "floor_index": fl_idx,
                    "source_sheet": sid,
                })
    except Exception:  # noqa: BLE001
        log.debug("bim_builder: plan_models cache read skipped", exc_info=True)

    # Cached doors via door_detect.indexed_doors
    try:
        import door_detect
        for sh in target_sheets:
            sid = str(sh["sheet_id"])
            if page_tools.parse_key(sid) in aux_keys:
                continue
            doors = door_detect.indexed_doors(project_dir, sid)
            if not doors:
                continue
            align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
            fl_idx = int(_num(align.get("floor_index"), 0))
            w_px, h_px = _sheet_size_px(project_id, sid, mechx)
            for di, d_item in enumerate(doors):
                if not isinstance(d_item, Mapping):
                    continue
                at = d_item.get("at_norm")
                if not isinstance(at, (list, tuple)) or len(at) < 2:
                    continue
                wx, wy = _px_to_world_m(align, float(at[0]) * w_px, float(at[1]) * h_px)
                w_in = _num(d_item.get("width_in"), 36.0)
                w_m = round(max(0.6, min(3.0, w_in * 0.0254)), 3)
                candidate_openings.append({
                    "kind": "door",
                    "x_m": wx,
                    "y_m": wy,
                    "width_m": w_m,
                    "height_m": 2.1,
                    "sill_m": 0.0,
                    "tag": str(d_item.get("tag") or d_item.get("mark") or f"D{di + 1}"),
                    "floor_index": fl_idx,
                    "source_sheet": sid,
                })
    except Exception:  # noqa: BLE001
        pass

    # 3. CAD / PDF Vector Wall Lines on architectural plan sheets lacking walls
    def _is_non_plan(sh_row: Mapping[str, Any]) -> bool:
        if _is_auxiliary_sheet(sh_row):
            return True
        ttl = str(sh_row.get("title") or "")
        lay = str(sh_row.get("layout") or "")
        sid_s = str(sh_row.get("sheet_id") or "")
        blob = f"{ttl} {lay} {sid_s}".strip()
        return bool(_NON_PLAN_SHEET_RE.search(blob) and not _FLOOR_PLAN_EXPLICIT_RE.search(f"{ttl} {lay}"))

    sheets_with_walls = {page_tools.parse_key(str(w.get("source_sheet") or "")) for w in walls if w.get("source_sheet")}
    floors_with_primary_arch_walls: set[int] = set()

    def _arch_sheet_priority(sh_row: Mapping[str, Any]) -> tuple[int, str]:
        sno = str(sh_row.get("sheet_no") or "")
        stitle = str(sh_row.get("title") or "")
        slayout = str(sh_row.get("layout") or "")
        blob = f"{sno} {stitle} {slayout}"
        is_primary = bool(_PRIMARY_ARCH_FLOOR_PLAN_RE.search(blob) and not _NON_WALL_ARCH_PLAN_RE.search(blob))
        return (0 if is_primary else 1, sno or str(sh_row.get("sheet_id") or ""))

    for sh in sorted(target_sheets, key=_arch_sheet_priority):
        sid = str(sh["sheet_id"])
        sno = str(sh.get("sheet_no") or "")
        stitle = str(sh.get("title") or "")
        slayout = str(sh.get("layout") or "")
        combined = f"{sno} {stitle} {slayout} {sid}"
        if _is_non_plan(sh):
            continue
        if _NON_WALL_ARCH_PLAN_RE.search(f"{stitle} {slayout}"):
            continue
        if page_tools.parse_key(sid) in sheets_with_walls:
            continue
        # Only run general vector wall scan on architectural sheets (or sheets with CAD wall layers, or when no arch sheets are tagged)
        is_arch = bool(_ARCH_SHEET_RE.search(combined)) or not (_MEP_SHEET_RE.search(combined) or _STRUCT_SHEET_RE.search(combined))
        if not is_arch:
            continue
        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        align_method = str(align.get("method") or "sheet_origin").strip().lower()
        _align_method_cache[sid] = align_method
        fl_idx = int(_num(align.get("floor_index"), 0))
        is_primary_arch = bool(_PRIMARY_ARCH_FLOOR_PLAN_RE.search(f"{sno} {stitle} {slayout}"))
        if not is_primary_arch and fl_idx in floors_with_primary_arch_walls:
            continue
        _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
        vec_walls, vec_ops = _extract_cad_pdf_vector_walls(project_id, sid, align, fl_idx, fl_h, walls)
        # Guard pdf_vector walls against unaligned sheet_origin sheets and structural grid envelope outliers
        if vec_walls and grid_env is not None:
            pdf_vec_walls = [w for w in vec_walls if w.get("source") == "pdf_vector"]
            if pdf_vec_walls:
                if has_strong_grid_alignment and align_method == "sheet_origin":
                    gx_min, gx_max, gy_min, gy_max, pad, _g_area = grid_env
                    vxs = [c for w in pdf_vec_walls for c in (w["x1_m"], w["x2_m"])]
                    vys = [c for w in pdf_vec_walls for c in (w["y1_m"], w["y2_m"])]
                    outside_env = (
                        min(vxs) < gx_min - pad
                        or max(vxs) > gx_max + pad
                        or min(vys) < gy_min - pad
                        or max(vys) > gy_max + pad
                    )
                    if outside_env:
                        vec_walls = [w for w in vec_walls if w.get("source") != "pdf_vector"]
                else:
                    vec_walls = [
                        w for w in vec_walls
                        if w.get("source") != "pdf_vector"
                        or not _seg_outside_envelope(w["x1_m"], w["y1_m"], w["x2_m"], w["y2_m"], grid_env)
                    ]
        if vec_walls or not (has_strong_grid_alignment and align_method == "sheet_origin"):
            if vec_walls and is_primary_arch:
                floors_with_primary_arch_walls.add(fl_idx)
            walls.extend(vec_walls)
            candidate_openings.extend(vec_ops)

    # 4. Snap candidate door & window openings onto nearest wall on the same floor
    # Prioritize explicit INSERT/native openings over generic text-tag guesses
    _snap_openings_to_walls(walls, candidate_openings)

    # 5. Synthesize architectural floor footprint slab on any floor with >=3 walls and no arch slab
    slab_floors = {int(s["floor_index"]) for s in slabs}
    walls_by_floor: dict[int, list[dict[str, Any]]] = {}
    for w in walls:
        walls_by_floor.setdefault(int(w["floor_index"]), []).append(w)
    for fl_idx, fl_walls in walls_by_floor.items():
        if fl_idx in slab_floors or len(fl_walls) < 3:
            continue
        slab_walls = fl_walls
        if has_strong_grid_alignment and grid_env is not None:
            slab_walls = [
                w for w in fl_walls
                if _sheet_align_method(str(w.get("source_sheet") or "")) != "sheet_origin"
                or not _seg_outside_envelope(w["x1_m"], w["y1_m"], w["x2_m"], w["y2_m"], grid_env)
            ]
        if len(slab_walls) < 3:
            continue
        xs = [coord for w in slab_walls for coord in (w["x1_m"], w["x2_m"])]
        ys = [coord for w in slab_walls for coord in (w["y1_m"], w["y2_m"])]
        if (max(xs) - min(xs)) >= 1.0 and (max(ys) - min(ys)) >= 1.0:
            x0, x1 = round(min(xs), 4), round(max(xs), 4)
            y0, y1 = round(min(ys), 4), round(max(ys), 4)
            if grid_env is not None:
                gx_min, gx_max, gy_min, gy_max, _pad, grid_area = grid_env
                if (x1 - x0) * (y1 - y0) > 2.5 * grid_area:
                    x0, x1 = round(gx_min, 4), round(gx_max, 4)
                    y0, y1 = round(gy_min, 4), round(gy_max, 4)
            slabs.append(bim_model.normalize_element({
                "id": f"arch_slab_auto_fl_{fl_idx}",
                "kind": "slab",
                "discipline": "architectural",
                "name": f"Floor Slab L{fl_idx + 1}",
                "code": "",
                "floor_index": fl_idx,
                "polygon_m": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                "thickness_m": 0.15,
                "z_offset_m": -0.15,
                "concrete_grade": "",
                "rebar_code": "",
                "source": "auto_footprint",
                "source_sheet": slab_walls[0].get("source_sheet") or "",
                "manual_edit": False,
                "reviewed": False,
            }))

    return [*walls, *slabs]


# ── Structural Extraction ───────────────────────────────────────────────────


def _grid_coords(bim: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    xs = sorted({round(float(g["coord_m"]), 4) for g in (bim.get("grids") or []) if g.get("axis") == "x"})
    ys = sorted({round(float(g["coord_m"]), 4) for g in (bim.get("grids") or []) if g.get("axis") == "y"})
    return xs, ys


def _grid_envelope(bim: Mapping[str, Any]) -> tuple[float, float, float, float, float, float] | None:
    """Return ``(gx_min, gx_max, gy_min, gy_max, pad_m, grid_area_m2)`` when >=2 X and >=2 Y grids exist."""
    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return None
    gx_min, gx_max = xs_grid[0], xs_grid[-1]
    gy_min, gy_max = ys_grid[0], ys_grid[-1]
    dx = max(0.0, gx_max - gx_min)
    dy = max(0.0, gy_max - gy_min)
    if dx <= 1e-6 or dy <= 1e-6:
        return None
    pad = max(12.0, 0.35 * max(dx, dy))
    return gx_min, gx_max, gy_min, gy_max, pad, dx * dy


def _count_grid_aligned_sheets(bim: Mapping[str, Any]) -> int:
    aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    count = 0
    for entry in aligns.values():
        if isinstance(entry, Mapping):
            method = str(entry.get("method") or "").strip().lower()
            if method and method != "sheet_origin" and _num(entry.get("meters_per_px")) > 0:
                count += 1
    return count


def _seg_outside_envelope(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    envelope: tuple[float, float, float, float, float, float],
) -> bool:
    """Return True if segment ``(x1, y1)-(x2, y2)`` lies completely outside the padded grid bbox."""
    gx_min, gx_max, gy_min, gy_max, pad, _area = envelope
    px_min, px_max = gx_min - pad, gx_max + pad
    py_min, py_max = gy_min - pad, gy_max + pad
    if max(x1, x2) < px_min or min(x1, x2) > px_max:
        return True
    if max(y1, y2) < py_min or min(y1, y2) > py_max:
        return True
    return False


def _snap_to_grid_intersection(
    x_m: float, y_m: float, xs: Sequence[float], ys: Sequence[float], tol_m: float = 1.5
) -> tuple[float, float]:
    if not xs or not ys:
        return x_m, y_m
    near_x = min(xs, key=lambda gx: abs(gx - x_m))
    near_y = min(ys, key=lambda gy: abs(gy - y_m))
    if math.hypot(near_x - x_m, near_y - y_m) <= tol_m:
        return near_x, near_y
    return x_m, y_m


def _nearest_grid_bay_segment(
    x_m: float, y_m: float, xs: Sequence[float], ys: Sequence[float], tol_m: float = 2.0
) -> tuple[float, float, float, float] | None:
    best_seg: tuple[float, float, float, float] | None = None
    best_d = tol_m
    # Horizontal segments along y = gy between consecutive xs
    for gy in ys:
        for i in range(len(xs) - 1):
            d, _along, _ln = _point_to_segment(x_m, y_m, xs[i], gy, xs[i + 1], gy)
            if d < best_d:
                best_d = d
                best_seg = (xs[i], gy, xs[i + 1], gy)
    # Vertical segments along x = gx between consecutive ys
    for gx in xs:
        for j in range(len(ys) - 1):
            d, _along, _ln = _point_to_segment(x_m, y_m, gx, ys[j], gx, ys[j + 1])
            if d < best_d:
                best_d = d
                best_seg = (gx, ys[j], gx, ys[j + 1])
    return best_seg


_PRACTICAL_COL_CODE_RE = re.compile(
    r"^(?:KP|KL|KS|K[-_]?P)(?:[-_.]?\d+[A-Z]?)?(?:[-_][A-Z0-9]+)?$",
    re.I,
)
_PRACTICAL_COL_NAME_RE = re.compile(
    r"\b(?:praktis|practical|lintel|latei|stiffener|sisipan|non[-\s]?structural)\b",
    re.I,
)
_SECONDARY_BEAM_CODE_RE = re.compile(
    r"^(?:BA|BL|BP|BR|RB|BK)(?:\d|$|[-_.])",
    re.I,
)
_SECONDARY_BEAM_NAME_RE = re.compile(
    r"\b(?:balok\s+anak|child\s+beam|secondary\s+beam|lintel|latei|praktis|ring\s*balk)\b",
    re.I,
)
_FLOOR_SUFFIX_RE = re.compile(
    r"[-_\s]+(B\d+|LG|UG|GF|GRD|G|MZ|MEZZ?|RF|ROOF|ATAP|DAK|PH|LT\.?\s*\d+|FL\.?\s*\d+|L\d+|\d+|M|R)$",
    re.I,
)


def _is_practical_column(code: str, name: str = "") -> bool:
    return bool(
        _PRACTICAL_COL_CODE_RE.match(str(code or "").strip())
        or _PRACTICAL_COL_NAME_RE.search(str(name or ""))
    )


def _is_secondary_beam(code: str, name: str = "") -> bool:
    return bool(
        _SECONDARY_BEAM_CODE_RE.match(str(code or "").strip())
        or _SECONDARY_BEAM_NAME_RE.search(str(name or ""))
    )


def _level_matches_floor_token(lv: Mapping[str, Any], token: str) -> bool:
    tok = re.sub(r"[\s.]+", "", str(token or "").strip().upper())
    name = str(lv.get("name") or "").strip().upper()
    lcode = str(lv.get("code") or "").strip().upper()
    combined = f"{lcode} {name}".strip()

    if tok == "LG":
        return bool(re.search(r"\b(?:LG|L\.G\.?|LOWER\s*GROUND)\b", combined))
    if tok == "UG":
        return bool(re.search(r"\b(?:UG|U\.G\.?|UPPER\s*GROUND)\b", combined))
    if re.fullmatch(r"B\d+", tok):
        n = tok[1:]
        return bool(re.search(rf"\b(?:B\s*{n}|BASEMENT\s*{n}|BSMT\s*{n})\b", combined))
    if tok in ("GF", "G", "GRD"):
        if lv.get("is_ground"):
            return True
        return bool(re.search(r"\b(?:GF|G\.F\.?|GROUND(?:\s*FLOOR)?|DASAR|LT\.?\s*DASAR|LANTAI\s*DASAR)\b", combined))
    if tok in ("M", "MZ", "MEZ", "MEZZ"):
        if tok == "M":
            return bool(re.search(r"\b(?:M|MZ|MEZ+|MEZZANINE)\b", combined))
        return bool(re.search(r"\b(?:MZ|MEZ+|MEZZANINE)\b", combined))
    if tok in ("R", "RF", "ROOF", "ATAP", "DAK"):
        if tok == "R":
            return bool(re.search(r"\b(?:R|RF|ROOF|ATAP|DAK|ROOFTOP)\b", combined))
        return bool(re.search(r"\b(?:RF|ROOF|ATAP|DAK|ROOFTOP)\b", combined))
    if tok == "PH":
        return bool(re.search(r"\b(?:PH|PENTHOUSE)\b", combined))
    m_num = re.fullmatch(r"(?:LT|FL|L)?(\d+)", tok)
    if m_num:
        n = m_num.group(1)
        if lcode in (f"L{n}", f"LT{n}", f"FL{n}", n):
            return True
        return bool(
            re.search(rf"\b(?:LANTAI|LT\.?|LEVEL|FLOOR|FL\.?|L)\s*{n}\b", combined)
            or re.search(rf"\b{n}F\b", combined)
        )
    return False


def _target_levels_for_member_code(
    code: str,
    member: Mapping[str, Any],
    levels: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Return the subset of ``levels`` matching a floor-scoped structural member code."""
    if not levels:
        return []
    explicit_fl = member.get("floor_index")
    if explicit_fl is not None and explicit_fl != "":
        try:
            fi = int(explicit_fl)
            matched = [lv for lv in levels if int(lv.get("index") or 0) == fi]
            return matched
        except (TypeError, ValueError):
            pass

    m = _FLOOR_SUFFIX_RE.search(str(code or "").strip())
    if not m:
        return list(levels)

    tok = m.group(1)
    return [lv for lv in levels if _level_matches_floor_token(lv, tok)]


def _beam_edge_key(
    x1: float, y1: float, x2: float, y2: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    p1 = (round(float(x1), 1), round(float(y1), 1))
    p2 = (round(float(x2), 1), round(float(y2), 1))
    return (p1, p2) if p1 <= p2 else (p2, p1)


def _is_point_occupied(
    pts_by_floor: Mapping[int, list[tuple[float, float]]],
    fl_idx: int,
    x_m: float,
    y_m: float,
    tol_m: float = 0.35,
) -> bool:
    return any(math.hypot(x_m - px, y_m - py) <= tol_m for px, py in pts_by_floor.get(fl_idx, ()))


def _build_structural_elements(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    target_sheets: Sequence[Mapping[str, Any]],
    rebar_data: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    """Build 3D structural elements from ``rebar_details`` + Canvas shapes / plan tags / grids.

    Returns ``(elements, rebar_condition_ids, rebar_codes)``.
    """
    elements: list[dict[str, Any]] = []
    members = [m for m in (rebar_data.get("members") or []) if isinstance(m, Mapping) and m.get("code")]
    target_keys = {page_tools.parse_key(str(s["sheet_id"])) for s in target_sheets}
    aux_keys = {
        page_tools.parse_key(str(s["sheet_id"]))
        for s in target_sheets
        if _is_auxiliary_sheet(s)
    }
    grid_env = _grid_envelope(bim)
    has_strong_grid_alignment = grid_env is not None and _count_grid_aligned_sheets(bim) >= 2
    _align_method_cache: dict[str, str] = {}

    def _sheet_align_method(sid_s: str) -> str:
        if not sid_s:
            return "sheet_origin"
        if sid_s not in _align_method_cache:
            al = _resolve_sheet_alignment(project_id, sid_s, bim, ann, mechx)
            _align_method_cache[sid_s] = str(al.get("method") or "sheet_origin").strip().lower()
        return _align_method_cache[sid_s]
    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }

    rebar_by_code: dict[str, Mapping[str, Any]] = {str(m["code"]).strip().upper(): m for m in members}
    cond_to_member: dict[str, Mapping[str, Any]] = {}
    for m in members:
        lcid = str(m.get("linked_condition_id") or "")
        if lcid and lcid in conds:
            cond_to_member[lcid] = m
    for cid, c in conds.items():
        if cid in cond_to_member:
            continue
        for key in ("rebar_code", "finish_tag", "tag"):
            tk = str(c.get(key) or "").strip().upper()
            if tk in rebar_by_code:
                cond_to_member[cid] = rebar_by_code[tk]
                break

    placed_codes: set[str] = set()
    xs_grid, ys_grid = _grid_coords(bim)
    levels = bim.get("levels") or [{"index": 0, "name": "Lantai 1", "elevation_m": 0.0, "height_m": 3.5}]
    ground_idx = int(_num(bim.get("ground_index"), 0))

    # 1. Linked Canvas shapes (exact user / takeoff geometry)
    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected"):
            continue
        cid = str(sh.get("condition_id") or "")
        mem = cond_to_member.get(cid)
        if mem is None:
            continue
        sid = str(sh.get("sheet_id") or "")
        if not sid or (target_keys and page_tools.parse_key(sid) not in target_keys):
            continue
        verts = sh.get("verts_norm") or []
        if not verts:
            continue

        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        fl_idx = int(_num(align.get("floor_index"), 0))
        _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
        w_px, h_px = _sheet_size_px(project_id, sid, mechx)
        pts_m = [_px_to_world_m(align, float(v[0]) * w_px, float(v[1]) * h_px) for v in verts if len(v) >= 2]
        if not pts_m:
            continue

        code = str(mem["code"]).strip().upper()
        mtype = str(mem["type"]).strip().lower()
        grade = str(mem.get("concrete_grade") or "K-300 / fc' 25 MPa")
        width_m = max(0.08, _num(mem.get("width_mm"), 400.0) / 1000.0)
        depth_m = max(0.08, _num(mem.get("depth_mm"), 400.0 if mtype == "column" else 500.0) / 1000.0)
        length_m = max(0.20, _num(mem.get("length_mm") or mem.get("width_mm"), 1500.0) / 1000.0)
        thick_m = max(0.05, _num(mem.get("thickness_mm"), 120.0) / 1000.0)
        col_h_m = _num(mem.get("height_m"), 0.0) or fl_h
        stype = str(sh.get("type") or "").strip().lower()
        shape_id = _safe_id(str(sh.get("id") or f"st_{len(elements) + 1}"))
        is_reviewed = origin.get("reviewed") is not False

        if mtype == "column":
            centres = pts_m if stype == "count" else [(sum(p[0] for p in pts_m) / len(pts_m), sum(p[1] for p in pts_m) / len(pts_m))]
            for pi, (cx, cy) in enumerate(centres):
                elements.append(bim_model.normalize_element({
                    "id": f"str_col_{_safe_id(code)}_{shape_id}_{pi}",
                    "kind": "column",
                    "discipline": "structural",
                    "name": str(mem.get("name") or f"Column {code}"),
                    "code": code,
                    "floor_index": fl_idx,
                    "x_m": cx,
                    "y_m": cy,
                    "width_m": width_m,
                    "depth_m": depth_m,
                    "height_m": col_h_m,
                    "z_offset_m": 0.0,
                    "rotation_deg": 0.0,
                    "concrete_grade": grade,
                    "rebar_code": code,
                    "source": "rebar_canvas",
                    "source_sheet": sid,
                    "manual_edit": False,
                    "reviewed": is_reviewed,
                }))
                placed_codes.add(code)

        elif mtype == "footing":
            centres = pts_m if stype == "count" else [(sum(p[0] for p in pts_m) / len(pts_m), sum(p[1] for p in pts_m) / len(pts_m))]
            for pi, (cx, cy) in enumerate(centres):
                elements.append(bim_model.normalize_element({
                    "id": f"str_ftg_{_safe_id(code)}_{shape_id}_{pi}",
                    "kind": "footing",
                    "discipline": "structural",
                    "name": str(mem.get("name") or f"Footing {code}"),
                    "code": code,
                    "floor_index": fl_idx,
                    "x_m": cx,
                    "y_m": cy,
                    "width_m": width_m,
                    "length_m": length_m,
                    "depth_m": depth_m,
                    "z_offset_m": -depth_m,
                    "concrete_grade": grade,
                    "rebar_code": code,
                    "source": "rebar_canvas",
                    "source_sheet": sid,
                    "manual_edit": False,
                    "reviewed": is_reviewed,
                }))
                placed_codes.add(code)

        elif mtype in ("beam", "tie_beam") and len(pts_m) >= 2:
            z_off = round(fl_h - depth_m, 4) if mtype == "beam" else round(-depth_m, 4)
            for si in range(len(pts_m) - 1):
                p1, p2 = pts_m[si], pts_m[si + 1]
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.15:
                    continue
                elements.append(bim_model.normalize_element({
                    "id": f"str_{mtype}_{_safe_id(code)}_{shape_id}_{si}",
                    "kind": mtype,
                    "discipline": "structural",
                    "name": str(mem.get("name") or f"{'Beam' if mtype == 'beam' else 'Tie Beam'} {code}"),
                    "code": code,
                    "floor_index": fl_idx,
                    "x1_m": p1[0],
                    "y1_m": p1[1],
                    "x2_m": p2[0],
                    "y2_m": p2[1],
                    "width_m": width_m,
                    "depth_m": depth_m,
                    "z_offset_m": z_off,
                    "concrete_grade": grade,
                    "rebar_code": code,
                    "source": "rebar_canvas",
                    "source_sheet": sid,
                    "manual_edit": False,
                    "reviewed": is_reviewed,
                }))
                placed_codes.add(code)

        elif mtype == "slab" and len(pts_m) >= 3:
            elements.append(bim_model.normalize_element({
                "id": f"str_slab_{_safe_id(code)}_{shape_id}",
                "kind": "slab",
                "discipline": "structural",
                "name": str(mem.get("name") or f"Slab {code}"),
                "code": code,
                "floor_index": fl_idx,
                "polygon_m": [[p[0], p[1]] for p in pts_m],
                "thickness_m": thick_m,
                "z_offset_m": -thick_m,
                "concrete_grade": grade,
                "rebar_code": code,
                "source": "rebar_canvas",
                "source_sheet": sid,
                "manual_edit": False,
                "reviewed": is_reviewed,
            }))
            placed_codes.add(code)

    # 2. Plan tag coordinates (PDF vector text search) for rebar members without Canvas shapes
    unplaced_members = [m for m in members if str(m["code"]).strip().upper() not in placed_codes]
    if unplaced_members:
        plan_sheets = [
            sh for sh in target_sheets
            if not _is_auxiliary_sheet(sh)
            and not (
                _NON_PLAN_SHEET_RE.search(f"{sh.get('title') or ''} {sh.get('layout') or ''} {sh.get('sheet_id') or ''}")
                and not _FLOOR_PLAN_EXPLICIT_RE.search(f"{sh.get('title') or ''} {sh.get('layout') or ''}")
            )
        ] or [sh for sh in target_sheets if not _is_auxiliary_sheet(sh)]
        # Prefer structural plan sheets when present
        struct_sheets = [
            sh for sh in plan_sheets
            if _STRUCT_SHEET_RE.search(f"{sh.get('sheet_no', '')} {sh.get('title', '')} {sh.get('sheet_id', '')}")
        ] or plan_sheets

        code_rxs = {
            str(m["code"]).strip().upper(): re.compile(
                r"(?<![A-Za-z0-9])" + re.escape(str(m["code"]).strip().upper()) + r"(?![A-Za-z0-9])", re.I
            )
            for m in unplaced_members
        }

        grid_env = _grid_envelope(bim)
        aligned_count = _count_grid_aligned_sheets(bim)

        for sh in struct_sheets:
            sid = str(sh["sheet_id"])
            align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
            if grid_env is not None and aligned_count >= 2 and str(align.get("method") or "") == "sheet_origin":
                continue
            pdf_path, page_1 = _sheet_pdf_path_and_page(project_id, sid)
            if not pdf_path.is_file():
                continue
            try:
                if pdf_path.suffix.lower() == ".cad":
                    import cad_scene
                    import sheet_image
                    sc = cad_scene.load_cad_scene(pdf_path.parent, sid)
                    words, _l, _b, _w, _h = sheet_image.cad_scene_words_and_lines(sc)
                else:
                    words = pdfdoc.page_words(pdf_path, page=page_1) or []
            except Exception:  # noqa: BLE001
                continue
            if not words:
                continue
            fl_idx = int(_num(align.get("floor_index"), 0))
            _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
            safe_sid = _safe_id(sid)

            for m in unplaced_members:
                code = str(m["code"]).strip().upper()
                rx = code_rxs[code]
                mtype = str(m["type"]).strip().lower()
                grade = str(m.get("concrete_grade") or "K-300 / fc' 25 MPa")
                width_m = max(0.08, _num(m.get("width_mm"), 400.0) / 1000.0)
                depth_m = max(0.08, _num(m.get("depth_mm"), 400.0 if mtype == "column" else 500.0) / 1000.0)
                length_m = max(0.20, _num(m.get("length_mm") or m.get("width_mm"), 1500.0) / 1000.0)
                thick_m = max(0.05, _num(m.get("thickness_mm"), 120.0) / 1000.0)
                col_h_m = _num(m.get("height_m"), 0.0) or fl_h

                hit_idx = 0
                seen_pts: list[tuple[float, float]] = []
                seen_bays: set[tuple[float, float, float, float]] = set()
                for w in words:
                    if len(w) < 5:
                        continue
                    txt = str(w[4] or "").strip()
                    if not txt or not rx.fullmatch(txt):
                        continue
                    cx_px = float(w[0] + w[2])
                    cy_px = float(w[1] + w[3])
                    wx, wy = _px_to_world_m(align, cx_px, cy_px)
                    if grid_env is not None:
                        gx_min, gx_max, gy_min, gy_max, _pad, _grid_area = grid_env
                        if not (gx_min - 5.0 <= wx <= gx_max + 5.0 and gy_min - 5.0 <= wy <= gy_max + 5.0):
                            continue

                    if mtype in ("column", "footing"):
                        sx, sy = _snap_to_grid_intersection(wx, wy, xs_grid, ys_grid)
                        if any(math.hypot(sx - px, sy - py) < 0.4 for px, py in seen_pts):
                            continue
                        seen_pts.append((sx, sy))
                        hit_idx += 1
                        if mtype == "column":
                            elements.append(bim_model.normalize_element({
                                "id": f"str_col_{_safe_id(code)}_{safe_sid}_{hit_idx}",
                                "kind": "column",
                                "discipline": "structural",
                                "name": str(m.get("name") or f"Column {code}"),
                                "code": code,
                                "floor_index": fl_idx,
                                "x_m": sx,
                                "y_m": sy,
                                "width_m": width_m,
                                "depth_m": depth_m,
                                "height_m": col_h_m,
                                "z_offset_m": 0.0,
                                "rotation_deg": 0.0,
                                "concrete_grade": grade,
                                "rebar_code": code,
                                "source": "plan_tags",
                                "source_sheet": sid,
                                "manual_edit": False,
                                "reviewed": False,
                            }))
                        else:
                            elements.append(bim_model.normalize_element({
                                "id": f"str_ftg_{_safe_id(code)}_{safe_sid}_{hit_idx}",
                                "kind": "footing",
                                "discipline": "structural",
                                "name": str(m.get("name") or f"Footing {code}"),
                                "code": code,
                                "floor_index": fl_idx,
                                "x_m": sx,
                                "y_m": sy,
                                "width_m": width_m,
                                "length_m": length_m,
                                "depth_m": depth_m,
                                "z_offset_m": -depth_m,
                                "concrete_grade": grade,
                                "rebar_code": code,
                                "source": "plan_tags",
                                "source_sheet": sid,
                                "manual_edit": False,
                                "reviewed": False,
                            }))
                        placed_codes.add(code)

                    elif mtype in ("beam", "tie_beam"):
                        bay = _nearest_grid_bay_segment(wx, wy, xs_grid, ys_grid, tol_m=2.5)
                        if bay is None:
                            bay = (round(wx - 2.0, 4), wy, round(wx + 2.0, 4), wy)
                        bay_key = (round(bay[0], 2), round(bay[1], 2), round(bay[2], 2), round(bay[3], 2))
                        if bay_key in seen_bays:
                            continue
                        seen_bays.add(bay_key)
                        hit_idx += 1
                        z_off = round(fl_h - depth_m, 4) if mtype == "beam" else round(-depth_m, 4)
                        elements.append(bim_model.normalize_element({
                            "id": f"str_{mtype}_{_safe_id(code)}_{safe_sid}_{hit_idx}",
                            "kind": mtype,
                            "discipline": "structural",
                            "name": str(m.get("name") or f"{'Beam' if mtype == 'beam' else 'Tie Beam'} {code}"),
                            "code": code,
                            "floor_index": fl_idx,
                            "x1_m": bay[0],
                            "y1_m": bay[1],
                            "x2_m": bay[2],
                            "y2_m": bay[3],
                            "width_m": width_m,
                            "depth_m": depth_m,
                            "z_offset_m": z_off,
                            "concrete_grade": grade,
                            "rebar_code": code,
                            "source": "plan_tags",
                            "source_sheet": sid,
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                        placed_codes.add(code)

                    elif mtype == "slab":
                        # Locate enclosing grid bay or grid envelope
                        poly = None
                        if len(xs_grid) >= 2 and len(ys_grid) >= 2:
                            x_lo = max((gx for gx in xs_grid if gx <= wx), default=xs_grid[0])
                            x_hi = min((gx for gx in xs_grid if gx >= wx), default=xs_grid[-1])
                            y_lo = max((gy for gy in ys_grid if gy <= wy), default=ys_grid[0])
                            y_hi = min((gy for gy in ys_grid if gy >= wy), default=ys_grid[-1])
                            if x_hi - x_lo < 0.5:
                                x_lo, x_hi = xs_grid[0], xs_grid[-1]
                            if y_hi - y_lo < 0.5:
                                y_lo, y_hi = ys_grid[0], ys_grid[-1]
                            poly = [[x_lo, y_lo], [x_hi, y_lo], [x_hi, y_hi], [x_lo, y_hi]]
                        else:
                            poly = [[wx - 2.0, wy - 2.0], [wx + 2.0, wy - 2.0], [wx + 2.0, wy + 2.0], [wx - 2.0, wy + 2.0]]
                        hit_idx += 1
                        elements.append(bim_model.normalize_element({
                            "id": f"str_slab_{_safe_id(code)}_{safe_sid}_{hit_idx}",
                            "kind": "slab",
                            "discipline": "structural",
                            "name": str(m.get("name") or f"Slab {code}"),
                            "code": code,
                            "floor_index": fl_idx,
                            "polygon_m": poly,
                            "thickness_m": thick_m,
                            "z_offset_m": -thick_m,
                            "concrete_grade": grade,
                            "rebar_code": code,
                            "source": "plan_tags",
                            "source_sheet": sid,
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                        placed_codes.add(code)
                        break  # one slab tag per bay/sheet envelope

    # 3. Structural grid lattice synthesis fallback for remaining unplaced rebar members
    if len(xs_grid) >= 2 and len(ys_grid) >= 2:
        occupied_col_pts: dict[int, list[tuple[float, float]]] = {}
        occupied_ftg_pts: dict[int, list[tuple[float, float]]] = {}
        occupied_beam_edges: set[tuple[int, tuple[tuple[float, float], tuple[float, float]]]] = set()
        occupied_beam_floors: set[int] = set()
        occupied_slab_floors: set[int] = set()

        for el in elements:
            ekind = str(el.get("kind") or "")
            efl = int(_num(el.get("floor_index"), 0))
            if ekind == "column":
                occupied_col_pts.setdefault(efl, []).append((float(el["x_m"]), float(el["y_m"])))
            elif ekind == "footing":
                occupied_ftg_pts.setdefault(efl, []).append((float(el["x_m"]), float(el["y_m"])))
            elif ekind in ("beam", "tie_beam"):
                occupied_beam_edges.add((efl, _beam_edge_key(el["x1_m"], el["y1_m"], el["x2_m"], el["y2_m"])))
                if ekind == "beam":
                    occupied_beam_floors.add(efl)
            elif ekind == "slab":
                occupied_slab_floors.add(efl)

        has_primary_columns = any(
            str(m.get("type") or "").strip().lower() == "column"
            and not _is_practical_column(str(m.get("code") or ""), str(m.get("name") or ""))
            for m in members
        )
        has_primary_beams = any(
            str(m.get("type") or "").strip().lower() == "beam"
            and not _is_secondary_beam(str(m.get("code") or ""), str(m.get("name") or ""))
            for m in members
        )

        still_unplaced = [m for m in members if str(m["code"]).strip().upper() not in placed_codes]
        for m in still_unplaced:
            code = str(m["code"]).strip().upper()
            mtype = str(m["type"]).strip().lower()
            mname = str(m.get("name") or "")
            grade = str(m.get("concrete_grade") or "K-300 / fc' 25 MPa")
            width_m = max(0.08, _num(m.get("width_mm"), 400.0) / 1000.0)
            depth_m = max(0.08, _num(m.get("depth_mm"), 400.0 if mtype == "column" else 500.0) / 1000.0)
            length_m = max(0.20, _num(m.get("length_mm") or m.get("width_mm"), 1500.0) / 1000.0)
            thick_m = max(0.05, _num(m.get("thickness_mm"), 120.0) / 1000.0)

            if mtype == "footing":
                placed_any = False
                for ix, gx in enumerate(xs_grid):
                    for iy, gy in enumerate(ys_grid):
                        if _is_point_occupied(occupied_ftg_pts, 0, gx, gy):
                            continue
                        occupied_ftg_pts.setdefault(0, []).append((gx, gy))
                        elements.append(bim_model.normalize_element({
                            "id": f"str_ftg_{_safe_id(code)}_g_{ix}_{iy}",
                            "kind": "footing",
                            "discipline": "structural",
                            "name": str(m.get("name") or f"Footing {code}"),
                            "code": code,
                            "floor_index": 0,
                            "x_m": gx,
                            "y_m": gy,
                            "width_m": width_m,
                            "length_m": length_m,
                            "depth_m": depth_m,
                            "z_offset_m": -depth_m,
                            "concrete_grade": grade,
                            "rebar_code": code,
                            "source": "structural_grid",
                            "source_sheet": "",
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                        placed_any = True
                if placed_any:
                    placed_codes.add(code)

            elif mtype == "tie_beam":
                tb_fl = ground_idx if 0 <= ground_idx < len(levels) else 0
                seq = 0
                placed_any = False
                for gy in ys_grid:
                    for ix in range(len(xs_grid) - 1):
                        ek = _beam_edge_key(xs_grid[ix], gy, xs_grid[ix + 1], gy)
                        if (tb_fl, ek) in occupied_beam_edges:
                            continue
                        occupied_beam_edges.add((tb_fl, ek))
                        seq += 1
                        elements.append(bim_model.normalize_element({
                            "id": f"str_tie_beam_{_safe_id(code)}_g_{seq}",
                            "kind": "tie_beam",
                            "discipline": "structural",
                            "name": str(m.get("name") or f"Tie Beam {code}"),
                            "code": code,
                            "floor_index": tb_fl,
                            "x1_m": xs_grid[ix],
                            "y1_m": gy,
                            "x2_m": xs_grid[ix + 1],
                            "y2_m": gy,
                            "width_m": width_m,
                            "depth_m": depth_m,
                            "z_offset_m": -depth_m,
                            "concrete_grade": grade,
                            "rebar_code": code,
                            "source": "structural_grid",
                            "source_sheet": "",
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                        placed_any = True
                for gx in xs_grid:
                    for iy in range(len(ys_grid) - 1):
                        ek = _beam_edge_key(gx, ys_grid[iy], gx, ys_grid[iy + 1])
                        if (tb_fl, ek) in occupied_beam_edges:
                            continue
                        occupied_beam_edges.add((tb_fl, ek))
                        seq += 1
                        elements.append(bim_model.normalize_element({
                            "id": f"str_tie_beam_{_safe_id(code)}_g_{seq}",
                            "kind": "tie_beam",
                            "discipline": "structural",
                            "name": str(m.get("name") or f"Tie Beam {code}"),
                            "code": code,
                            "floor_index": tb_fl,
                            "x1_m": gx,
                            "y1_m": ys_grid[iy],
                            "x2_m": gx,
                            "y2_m": ys_grid[iy + 1],
                            "width_m": width_m,
                            "depth_m": depth_m,
                            "z_offset_m": -depth_m,
                            "concrete_grade": grade,
                            "rebar_code": code,
                            "source": "structural_grid",
                            "source_sheet": "",
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                        placed_any = True
                if placed_any:
                    placed_codes.add(code)

            elif mtype == "column":
                # Do not stamp practical/lintel/stiffener columns across structural grid intersections
                if _is_practical_column(code, mname) and (has_primary_columns or occupied_col_pts):
                    continue
                target_lvs = _target_levels_for_member_code(code, m, levels)
                if not target_lvs:
                    continue
                placed_any = False
                for lv in target_lvs:
                    fl_idx = int(lv.get("index") or 0)
                    fl_h = max(0.5, _num(lv.get("height_m"), 3.5))
                    col_h_m = _num(m.get("height_m"), 0.0) or fl_h
                    for ix, gx in enumerate(xs_grid):
                        for iy, gy in enumerate(ys_grid):
                            if _is_point_occupied(occupied_col_pts, fl_idx, gx, gy):
                                continue
                            occupied_col_pts.setdefault(fl_idx, []).append((gx, gy))
                            elements.append(bim_model.normalize_element({
                                "id": f"str_col_{_safe_id(code)}_f{fl_idx}_g_{ix}_{iy}",
                                "kind": "column",
                                "discipline": "structural",
                                "name": str(m.get("name") or f"Column {code}"),
                                "code": code,
                                "floor_index": fl_idx,
                                "x_m": gx,
                                "y_m": gy,
                                "width_m": width_m,
                                "depth_m": depth_m,
                                "height_m": col_h_m,
                                "z_offset_m": 0.0,
                                "rotation_deg": 0.0,
                                "concrete_grade": grade,
                                "rebar_code": code,
                                "source": "structural_grid",
                                "source_sheet": "",
                                "manual_edit": False,
                                "reviewed": False,
                            }))
                            placed_any = True
                if placed_any:
                    placed_codes.add(code)

            elif mtype == "beam":
                # Do not flood every floor with secondary/child beams when primary beams exist
                if _is_secondary_beam(code, mname) and (has_primary_beams or occupied_beam_floors):
                    continue
                target_lvs = _target_levels_for_member_code(code, m, levels)
                if not target_lvs:
                    continue
                placed_any = False
                for lv in target_lvs:
                    fl_idx = int(lv.get("index") or 0)
                    fl_h = max(0.5, _num(lv.get("height_m"), 3.5))
                    z_off = round(fl_h - depth_m, 4)
                    seq = 0
                    for gy in ys_grid:
                        for ix in range(len(xs_grid) - 1):
                            ek = _beam_edge_key(xs_grid[ix], gy, xs_grid[ix + 1], gy)
                            if (fl_idx, ek) in occupied_beam_edges:
                                continue
                            occupied_beam_edges.add((fl_idx, ek))
                            occupied_beam_floors.add(fl_idx)
                            seq += 1
                            elements.append(bim_model.normalize_element({
                                "id": f"str_beam_{_safe_id(code)}_f{fl_idx}_g_{seq}",
                                "kind": "beam",
                                "discipline": "structural",
                                "name": str(m.get("name") or f"Beam {code}"),
                                "code": code,
                                "floor_index": fl_idx,
                                "x1_m": xs_grid[ix],
                                "y1_m": gy,
                                "x2_m": xs_grid[ix + 1],
                                "y2_m": gy,
                                "width_m": width_m,
                                "depth_m": depth_m,
                                "z_offset_m": z_off,
                                "concrete_grade": grade,
                                "rebar_code": code,
                                "source": "structural_grid",
                                "source_sheet": "",
                                "manual_edit": False,
                                "reviewed": False,
                            }))
                            placed_any = True
                    for gx in xs_grid:
                        for iy in range(len(ys_grid) - 1):
                            ek = _beam_edge_key(gx, ys_grid[iy], gx, ys_grid[iy + 1])
                            if (fl_idx, ek) in occupied_beam_edges:
                                continue
                            occupied_beam_edges.add((fl_idx, ek))
                            occupied_beam_floors.add(fl_idx)
                            seq += 1
                            elements.append(bim_model.normalize_element({
                                "id": f"str_beam_{_safe_id(code)}_f{fl_idx}_g_{seq}",
                                "kind": "beam",
                                "discipline": "structural",
                                "name": str(m.get("name") or f"Beam {code}"),
                                "code": code,
                                "floor_index": fl_idx,
                                "x1_m": gx,
                                "y1_m": ys_grid[iy],
                                "x2_m": gx,
                                "y2_m": ys_grid[iy + 1],
                                "width_m": width_m,
                                "depth_m": depth_m,
                                "z_offset_m": z_off,
                                "concrete_grade": grade,
                                "rebar_code": code,
                                "source": "structural_grid",
                                "source_sheet": "",
                                "manual_edit": False,
                                "reviewed": False,
                            }))
                            placed_any = True
                if placed_any:
                    placed_codes.add(code)

            elif mtype == "slab":
                target_lvs = _target_levels_for_member_code(code, m, levels)
                if not target_lvs:
                    continue
                poly = [[xs_grid[0], ys_grid[0]], [xs_grid[-1], ys_grid[0]], [xs_grid[-1], ys_grid[-1]], [xs_grid[0], ys_grid[-1]]]
                placed_any = False
                for lv in target_lvs:
                    fl_idx = int(lv.get("index") or 0)
                    if fl_idx in occupied_slab_floors:
                        continue
                    occupied_slab_floors.add(fl_idx)
                    elements.append(bim_model.normalize_element({
                        "id": f"str_slab_{_safe_id(code)}_f{fl_idx}_grid",
                        "kind": "slab",
                        "discipline": "structural",
                        "name": str(m.get("name") or f"Slab {code}"),
                        "code": code,
                        "floor_index": fl_idx,
                        "polygon_m": poly,
                        "thickness_m": thick_m,
                        "z_offset_m": -thick_m,
                        "concrete_grade": grade,
                        "rebar_code": code,
                        "source": "structural_grid",
                        "source_sheet": "",
                        "manual_edit": False,
                        "reviewed": False,
                    }))
                    placed_any = True
                if placed_any:
                    placed_codes.add(code)

    return elements, set(cond_to_member.keys()), set(rebar_by_code.keys())


# ── MEP Extraction & Solve ──────────────────────────────────────────────────


def _build_mep_discipline(
    project_id: str,
    target_sheets: Sequence[Mapping[str, Any]],
    ann: Mapping[str, Any],
) -> dict[str, Any]:
    """Run ``mep_plan_bridge`` readers + ``mep_api.seed_model`` + engineering solve across MEP sheets."""
    import mep_plan_bridge as plan_bridge

    mep_sheets = [
        sh for sh in target_sheets
        if _MEP_SHEET_RE.search(f"{sh.get('sheet_no', '')} {sh.get('title', '')} {sh.get('sheet_id', '')}")
    ]
    # Also include any sheet carrying MEP takeoff shapes
    conds = {str(c.get("id")): c for c in (ann.get("conditions") or []) if isinstance(c, Mapping)}
    mep_shape_sheet_keys = {
        page_tools.parse_key(str(s["sheet_id"]))
        for s in (ann.get("shapes") or [])
        if isinstance(s, Mapping)
        and s.get("sheet_id")
        and _MEP_TRADE_RE.search(str((conds.get(str(s.get("condition_id") or "")) or {}).get("trade") or ""))
    }
    seen_k = {page_tools.parse_key(str(sh["sheet_id"])) for sh in mep_sheets}
    for sh in target_sheets:
        k = page_tools.parse_key(str(sh["sheet_id"]))
        if k in mep_shape_sheet_keys and k not in seen_k:
            mep_sheets.append(sh)
            seen_k.add(k)
    if not mep_sheets:
        mep_sheets = [sh for sh in target_sheets if not _NON_PLAN_SHEET_RE.search(str(sh.get("title") or ""))]

    sheets_processed = 0
    for sh in mep_sheets:
        sid = str(sh["sheet_id"])
        pdf_path, _p1 = _sheet_pdf_path_and_page(project_id, sid)
        title = f"{sh.get('sheet_no', '')} {sh.get('title', '')} {sid}"
        ran_any = False

        if pdf_path.is_file() and pdf_path.suffix.lower() != ".cad":
            try:
                plan_bridge.propose_runs_from_linear_networks(project_id, sid, replace=True, persist=True)
                ran_any = True
            except Exception:  # noqa: BLE001
                log.debug("bim_builder: linear networks skipped on %s", sid, exc_info=True)
            try:
                plan_bridge.propose_grids_from_sheet(project_id, sid, replace=True, persist=True)
                ran_any = True
            except Exception:  # noqa: BLE001
                log.debug("bim_builder: grids skipped on %s", sid, exc_info=True)
            if _RISER_SHEET_RE.search(title):
                try:
                    plan_bridge.propose_risers_from_diagram(project_id, sid, replace=True, persist=True)
                    ran_any = True
                except Exception:  # noqa: BLE001
                    log.debug("bim_builder: risers skipped on %s", sid, exc_info=True)
        try:
            plan_bridge.propose_devices_from_annotations_or_schedules(
                project_id,
                sheet_id=sid,
                include_indexed_schedules=False,
                replace=True,
                persist=True,
            )
            ran_any = True
        except Exception:  # noqa: BLE001
            log.debug("bim_builder: devices skipped on %s", sid, exc_info=True)
        if ran_any:
            sheets_processed += 1

    # Seed MEP shapes from Takeoff Canvas (preserves manual MEP nodes/edges)
    try:
        with project_write_lock(project_id):
            rec = mep_api._load_or_init(project_id)
            ann_now = est_bridge.read_project_annotations(project_id)
            seeded_mechx, seed_report = mep_api.seed_model(project_id, rec["mechx"], ann_now, mep_api.SeedBody(replace=True))
            if (seed_report["rooms"] + seed_report["edges"] + seed_report["nodes"]) > 0 or seeded_mechx != rec["mechx"]:
                mep_api._validate_mechx(mep_api.effective_mechx(project_id, seeded_mechx, ann_now))
                rec = mep_api._write_model(project_id, seeded_mechx, rec["rev"] + 1)
    except Exception:  # noqa: BLE001
        log.debug("bim_builder: mep seed_model skipped", exc_info=True)

    # Trigger engineering solver
    solved_ok = False
    solve_res = None
    rec_after = mep_api._load_or_init(project_id)
    try:
        doc = mep_api._document(project_id, rec_after)
        solve_res = mep_api._solve_doc(doc, sync_duties=True)
        solved_ok = True
    except Exception:  # noqa: BLE001
        log.debug("bim_builder: mep solve skipped", exc_info=True)

    mep_summ = mep_api._summary(rec_after["mechx"])
    return {
        "nodes": int(mep_summ.get("nodes") or 0),
        "edges": int(mep_summ.get("edges") or 0),
        "rooms": int(mep_summ.get("rooms") or 0),
        "panels": int(mep_summ.get("panels") or 0),
        "grids": int(mep_summ.get("grids") or 0),
        "sheets_processed": sheets_processed,
        "solved": solved_ok,
        "_solve_res": solve_res,
    }


def _covering_summary_entry(cov: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "covering_id": str(cov.get("id") or ""),
        "material_code": str(cov.get("material_code") or cov.get("code") or ""),
        "material_name": str(cov.get("material_name") or cov.get("name") or ""),
        "category": str(cov.get("category") or ""),
        "subtype": str(cov.get("subtype") or ""),
        "room": str(cov.get("room") or ""),
        "face": str(cov.get("face") or ""),
        "z_from_m": float(cov.get("z_from_m") or 0.0),
        "z_to_m": float(cov.get("z_to_m") or 0.0),
        "area_m2": float(cov.get("area_m2") or 0.0),
        "length_m": float(cov.get("length_m") or 0.0),
        "thickness_mm": float(cov.get("thickness_mm") or 0.0),
        "volume_m3": float(cov.get("volume_m3") or 0.0),
        "color_hex": str(cov.get("color_hex") or ""),
        "source_sheet": str(cov.get("source_sheet") or ""),
    }


def _attach_room_finishes_and_coverings(
    project_id: str,
    bim: dict[str, Any],
    computed: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge computed coverings and attach room finish metadata onto walls, slabs, and rooms."""
    coverings = [dict(c) for c in (computed.get("bim_coverings") or []) if isinstance(c, Mapping)]
    elements = [dict(el) for el in (bim.get("elements") or []) if isinstance(el, Mapping)]

    walls = [el for el in elements if el.get("kind") == "wall"]
    arch_slabs = [
        el for el in elements if el.get("kind") == "slab" and el.get("discipline") == "architectural"
    ]

    wall_finishes_map: dict[str, list[dict[str, Any]]] = {}
    wall_rooms_map: dict[str, list[str]] = {}
    slab_finishes_map: dict[str, list[dict[str, Any]]] = {}

    for cov in coverings:
        fl_idx = int(_num(cov.get("floor_index"), 0))
        sub = str(cov.get("subtype") or "").lower()
        room_name = str(cov.get("room") or "").strip()

        if sub in ("wall_band", "skirting") and cov.get("start_m") and cov.get("end_m"):
            s_pt = cov["start_m"]
            e_pt = cov["end_m"]
            sx, sy = float(s_pt[0]), float(s_pt[1])
            ex, ey = float(e_pt[0]), float(e_pt[1])
            mx, my = 0.5 * (sx + ex), 0.5 * (sy + ey)
            cdx, cdy = ex - sx, ey - sy
            clen = math.hypot(cdx, cdy)
            if clen > 1e-4:
                cux, cuy = cdx / clen, cdy / clen
                best_wall: dict[str, Any] | None = None
                best_dist = 1e9
                for w in walls:
                    if int(_num(w.get("floor_index"), 0)) != fl_idx:
                        continue
                    wx1, wy1 = float(w.get("x1_m") or 0.0), float(w.get("y1_m") or 0.0)
                    wx2, wy2 = float(w.get("x2_m") or 0.0), float(w.get("y2_m") or 0.0)
                    wlen = math.hypot(wx2 - wx1, wy2 - wy1)
                    if wlen < 1e-4:
                        continue
                    wux, wuy = (wx2 - wx1) / wlen, (wy2 - wy1) / wlen
                    if abs(cux * wux + cuy * wuy) < 0.88:
                        continue
                    dist, _along, _wl = _point_to_segment(mx, my, wx1, wy1, wx2, wy2)
                    tol = max(0.35, float(w.get("thickness_m") or 0.15) * 1.8)
                    if dist <= tol and dist < best_dist:
                        best_dist = dist
                        best_wall = w
                if best_wall is not None:
                    wid = str(best_wall["id"])
                    cov["wall_id"] = wid
                    wall_finishes_map.setdefault(wid, []).append(_covering_summary_entry(cov))
                    if room_name:
                        rlist = wall_rooms_map.setdefault(wid, [])
                        if room_name not in rlist:
                            rlist.append(room_name)

        elif cov.get("polygon_m"):
            cpts = cov["polygon_m"]
            if len(cpts) >= 3:
                cx = sum(float(p[0]) for p in cpts) / len(cpts)
                cy = sum(float(p[1]) for p in cpts) / len(cpts)
                for sb in arch_slabs:
                    if int(_num(sb.get("floor_index"), 0)) != fl_idx:
                        continue
                    spoly = sb.get("polygon_m") or []
                    if len(spoly) < 3:
                        continue
                    sxs = [float(p[0]) for p in spoly]
                    sys_ = [float(p[1]) for p in spoly]
                    if min(sxs) - 0.2 <= cx <= max(sxs) + 0.2 and min(sys_) - 0.2 <= cy <= max(sys_) + 0.2:
                        sid_b = str(sb["id"])
                        cov.setdefault("host_id", sid_b)
                        slab_finishes_map.setdefault(sid_b, []).append(_covering_summary_entry(cov))
                        break

    # Build enriched rooms metadata list for bim["rooms"]
    covs_by_room: dict[str, list[dict[str, Any]]] = {}
    for cov in coverings:
        r_key = str(cov.get("room") or "").strip().lower()
        if r_key:
            covs_by_room.setdefault(r_key, []).append(_covering_summary_entry(cov))

    matched_by_rid = {
        str(m.get("room_id") or ""): m
        for m in (computed.get("matched_rooms") or [])
        if isinstance(m, Mapping) and m.get("room_id")
    }
    rooms_out: list[dict[str, Any]] = []
    for rm in computed.get("rooms") or []:
        if not isinstance(rm, Mapping):
            continue
        rname = str(rm.get("name") or "")
        rid = str(rm.get("id") or "")
        poly = rm.get("polygon_m") or []
        cx = sum(float(p[0]) for p in poly) / len(poly) if poly else 0.0
        cy = sum(float(p[1]) for p in poly) / len(poly) if poly else 0.0
        rm_entry: dict[str, Any] = {
            "id": rid,
            "name": rname,
            "floor_index": int(_num(rm.get("floor_index"), 0)),
            "floor_name": str(rm.get("floor_name") or ""),
            "source_sheet": str(rm.get("source_sheet") or ""),
            "area_m2": float(rm.get("area_m2") or 0.0),
            "perimeter_m": float(rm.get("perimeter_m") or 0.0),
            "x_m": round(cx, 4),
            "y_m": round(cy, 4),
            "polygon_m": poly,
            "finishes": list(covs_by_room.get(rname.lower(), [])),
        }
        if rid in matched_by_rid:
            m_info = matched_by_rid[rid]
            for k in ("assignment_id", "room_match", "floor_code", "ceiling_code", "skirting_code", "waterproofing_code"):
                if m_info.get(k):
                    rm_entry[k] = m_info[k]
        rooms_out.append(rm_entry)

    # First merge covering elements (preserving manual_edit / reviewed protections)
    merged_bim = bim_model.merge_elements(
        project_id,
        coverings,
        replace_disciplines=["architectural"],
        replace_sources=["detail_finishes"],
    )

    # Attach room finish metadata onto architectural walls/slabs and persist bim["rooms"]
    updated_elements: list[dict[str, Any]] = []
    changed_meta = bool(rooms_out)
    for el in merged_bim.get("elements") or []:
        el_copy = dict(el)
        eid = str(el_copy.get("id") or "")
        if el_copy.get("kind") == "wall" and eid in wall_finishes_map:
            el_copy["room_finishes"] = wall_finishes_map[eid]
            rlist = wall_rooms_map.get(eid) or []
            if len(rlist) == 1:
                el_copy["room"] = rlist[0]
            changed_meta = True
        elif el_copy.get("kind") == "slab" and eid in slab_finishes_map:
            el_copy["room_finishes"] = slab_finishes_map[eid]
            changed_meta = True
        updated_elements.append(el_copy)

    if changed_meta:
        merged_bim = bim_model.save_bim(
            project_id,
            {"elements": updated_elements, "rooms": rooms_out},
            preserve_alignment_fields=True,
        )
    return merged_bim


# ── Main Entry Point ────────────────────────────────────────────────────────


def build_3d_bim(
    project_id: str,
    *,
    disciplines: Sequence[str] = ("architectural", "structural", "mep"),
    sheet_ids: Sequence[str] | None = None,
    force_levels: bool = False,
    force_align: bool = False,
) -> dict[str, Any]:
    """Build or update the unified 3D BIM model (Architectural + Structural + MEP).

    1. Runs ``bim_levels.extract_project_levels`` and ``bim_levels.align_project_sheets``
       when ``bim_levels`` is installed.
    2. Synthesizes aligned world-meter 3D Architectural and Structural elements
       without ever overwriting ``manual_edit=True`` or ``reviewed=True`` elements.
    3. Attaches detail-finish coverings & room finish metadata when ``detail_finishes.json``
       has materials/assignments.
    4. Runs MEP extraction/seeding and solver when ``"mep"`` is requested.
    5. Syncs ``PROJECTS_DIR/<id>/ifc/obstacles.json`` (preserving external Arch IFC
       obstacles) and runs 3D clash detection.
    """
    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise FileNotFoundError(f"project not found: {project_id}")

    disc_set = {str(d).strip().lower() for d in (disciplines or VALID_DISCIPLINES) if str(d).strip()}
    if not disc_set:
        disc_set = set(VALID_DISCIPLINES)

    # 1. Run level detection & multi-sheet grid alignment (graceful import of bim_levels)
    try:
        import bim_levels
    except ImportError:
        bim_levels = None  # type: ignore[assignment]

    if bim_levels is not None:
        try:
            bim_levels.extract_project_levels(project_id, force=force_levels)
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: extract_project_levels failed for %s", project_id, exc_info=True)
        try:
            bim_levels.align_project_sheets(project_id, force=force_align)
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: align_project_sheets failed for %s", project_id, exc_info=True)

    bim = bim_model.load_bim(project_id)
    ann = est_bridge.read_project_annotations(project_id)
    mep_rec = mep_api._read_model(project_id)
    mechx = mep_rec["mechx"] if isinstance(mep_rec, Mapping) else None
    target_sheets = _discover_project_sheets(project_id, ann, bim, mechx, sheet_ids)

    # Resolve structural rebar data once (also tells architectural builder which conditions are rebar)
    try:
        rebar_data = rebar_details.resolve_project_rebar(project_id, ann=ann)
    except Exception:  # noqa: BLE001
        rebar_data = {"members": []}

    new_elements: list[dict[str, Any]] = []
    replace_bim_disciplines: list[str] = []

    rebar_cids: set[str] = set()
    rebar_codes: set[str] = set()
    if "structural" in disc_set:
        struct_els, rebar_cids, rebar_codes = _build_structural_elements(
            project_id, bim, ann, mechx, target_sheets, rebar_data
        )
        new_elements.extend(struct_els)
        replace_bim_disciplines.append("structural")
    else:
        for m in rebar_data.get("members") or []:
            if isinstance(m, Mapping):
                if m.get("linked_condition_id"):
                    rebar_cids.add(str(m["linked_condition_id"]))
                if m.get("code"):
                    rebar_codes.add(str(m["code"]).strip().upper())

    if "architectural" in disc_set:
        arch_els = _build_architectural_elements(
            project_id, bim, ann, mechx, target_sheets, rebar_cids, rebar_codes
        )
        new_elements.extend(arch_els)
        replace_bim_disciplines.append("architectural")

    # Merge architectural/structural elements while preserving levels, grids, alignments, & manual/reviewed elements
    if replace_bim_disciplines:
        bim = bim_model.merge_elements(
            project_id,
            new_elements,
            replace_disciplines=replace_bim_disciplines,
        )
    else:
        bim = bim_model.load_bim(project_id)

    # Attach detail-finish coverings and room finish metadata onto architectural model
    if "architectural" in disc_set:
        try:
            import detail_finishes

            finishes_doc = detail_finishes.load_detail_finishes(project_id)
            if finishes_doc.get("materials") or finishes_doc.get("assignments"):
                computed = detail_finishes.compute_finish_takeoffs_and_coverings(
                    project_id, finishes_doc, bim_model=bim
                )
                if computed.get("bim_coverings") or computed.get("rooms"):
                    bim = _attach_room_finishes_and_coverings(project_id, bim, computed)
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: detail_finishes integration skipped for %s", project_id, exc_info=True)

    # 3. MEP pipeline
    solve_res = None
    if "mep" in disc_set:
        mep_info = _build_mep_discipline(project_id, target_sheets, ann)
        solve_res = mep_info.pop("_solve_res", None)
    else:
        cur_mep = mep_api._read_model(project_id)
        ms = mep_api._summary(cur_mep["mechx"]) if cur_mep else {}
        mep_info = {
            "nodes": int(ms.get("nodes") or 0),
            "edges": int(ms.get("edges") or 0),
            "rooms": int(ms.get("rooms") or 0),
            "panels": int(ms.get("panels") or 0),
            "grids": int(ms.get("grids") or 0),
            "sheets_processed": 0,
            "solved": False,
        }

    # 4. Sync obstacles.json AFTER MEP model is up-to-date so MEP sheet frames match clash.py
    obstacles_count = bim_model.sync_obstacles_from_bim(project_id, bim)

    # 5. Run 3D clash detection against freshly synced obstacles.json
    clash_summary = {"total": 0, "mep_mep": 0, "mep_structure": 0, "critical": 0, "warning": 0}
    try:
        cur_mep_rec = mep_api._read_model(project_id)
        if cur_mep_rec is not None:
            from mep_engine.geometry.clash import detect_clashes
            from mep_ifc.mesh_cache import load_obstacles

            doc = mep_api._document(project_id, cur_mep_rec)
            obstacles = load_obstacles(store.PROJECTS_DIR / project_id / "ifc" / "obstacles.json")
            report = detect_clashes(doc, solve_res, obstacles, clearance_mm=0.0, include_structure=True)
            clash_summary = report.summary()
    except Exception:  # noqa: BLE001
        log.debug("bim_builder: clash check skipped", exc_info=True)

    # Build clean per-discipline summary counts from persisted bim
    els = bim.get("elements") or []
    arch_walls = [e for e in els if e.get("kind") == "wall"]
    arch_slabs = [e for e in els if e.get("kind") == "slab" and e.get("discipline") == "architectural"]
    arch_coverings = [e for e in els if e.get("type") == "covering" or e.get("kind") == "covering"]
    arch_openings = sum(len(w.get("openings") or []) for w in arch_walls)
    str_cols = [e for e in els if e.get("kind") == "column"]
    str_beams = [e for e in els if e.get("kind") == "beam"]
    str_tie_beams = [e for e in els if e.get("kind") == "tie_beam"]
    str_footings = [e for e in els if e.get("kind") == "footing"]
    str_slabs = [e for e in els if e.get("kind") == "slab" and e.get("discipline") == "structural"]

    return {
        "project_id": project_id,
        "rev": bim["rev"],
        "bim": bim,
        "summary": {
            "levels": len(bim.get("levels") or []),
            "sheets_aligned": len(bim.get("sheet_alignments") or {}),
            "architectural": {
                "walls": len(arch_walls),
                "openings": arch_openings,
                "slabs": len(arch_slabs),
                "coverings": len(arch_coverings),
                "total": len(arch_walls) + len(arch_slabs) + len(arch_coverings),
            },
            "structural": {
                "columns": len(str_cols),
                "beams": len(str_beams),
                "tie_beams": len(str_tie_beams),
                "footings": len(str_footings),
                "slabs": len(str_slabs),
                "total": len(str_cols) + len(str_beams) + len(str_tie_beams) + len(str_footings) + len(str_slabs),
            },
            "mep": mep_info,
            "obstacles": obstacles_count,
            "clashes": clash_summary,
        },
    }
