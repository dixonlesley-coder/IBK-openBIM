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

import gzip
import hashlib
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import bim_model
import bim_site_infra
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
    r"(?:^(?:S|ST|STR)[-._\s]?\d|\b(?:STR|STRUCT\w*|STRUKTUR|FRAMING|FOUNDATION|PONDASI|KOLOM|BALOK|SLOOF|COLUMN|BEAM|SLAB|PELAT)\b)",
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
    r"SITE\s*PLAN|BLOK\s*PLAN|BLOCK\s*PLAN|DENAH\s*SITUASI|"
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
    r"(?:^A[-_.]?[5789][-_.]?\d|\b(?:"
    r"PLAFON[D]?|CEILING|RCP|"
    r"FINISHING\s*LANTAI|POLA\s*LANTAI|FLOOR\s*FINISH(?:ING)?|"
    r"ATAP|ROOF|"
    r"PENEMPATAN\s*KUSEN|KUSEN|"
    r"FURNITUR[E]?|PERABOT|TATA\s*LETAK"
    r")\b)",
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


_RAW_FILENAME_TITLE_RE = re.compile(r"\.(?:pdf|cad|dwg|dxf)(?:#\d+)?$", re.I)
_ELEV_CALLOUT_SHEET_NO_RE = re.compile(r"^(?:ELV|ELEV|FFL|SFL|TOC|TOS|SSL)[+\-]\d+(?:[.,]\d+)?$", re.I)


def _is_generic_sheet_title(title: str, sheet_no: str, sheet_id: str = "") -> bool:
    t = str(title or "").strip()
    if not t:
        return True
    if sheet_no and t.upper() == str(sheet_no).strip().upper():
        return True
    if sheet_id and t.lower() == str(sheet_id).strip().lower():
        return True
    if _RAW_FILENAME_TITLE_RE.search(t):
        return True
    return bool(re.fullmatch(r"(?:[A-Z]{1,3}[-.]?\d{1,3}[A-Z]?|Sheet\s*\d+|Page\s*\d+|p\.?\s*\d+)", t, re.I))


def _clean_sheet_no(raw: Any) -> str:
    sno = str(raw or "").strip()
    if not sno or _ELEV_CALLOUT_SHEET_NO_RE.match(sno):
        return ""
    return sno


def _load_plan_graph_doc(project_id: str) -> dict[str, Any]:
    """Load cached ``index/graph.v1.plan-indexer.json.gz`` (or ``.json``) with zero API cost."""
    idx_dir = store.PROJECTS_DIR / project_id / "index"
    gz_path = idx_dir / "graph.v1.plan-indexer.json.gz"
    if gz_path.is_file():
        try:
            with gzip.open(gz_path, "rt", encoding="utf-8") as fh:
                doc = json.load(fh)
            if isinstance(doc, Mapping):
                inner = doc.get("graph")
                return dict(inner) if isinstance(inner, Mapping) else dict(doc)
        except (OSError, ValueError, EOFError):
            pass
    js_path = idx_dir / "graph.v1.plan-indexer.json"
    if js_path.is_file():
        try:
            doc = json.loads(js_path.read_text(encoding="utf-8"))
            if isinstance(doc, Mapping):
                inner = doc.get("graph")
                return dict(inner) if isinstance(inner, Mapping) else dict(doc)
        except (OSError, ValueError):
            pass
    return {}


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

    def _add(
        sid: str,
        sheet_no: str = "",
        title: str = "",
        layout: str = "",
        sheet_kind: str = "",
        role: str = "",
    ) -> None:
        if not _is_active_sheet_file(sid):
            return
        k = page_tools.parse_key(sid)
        sno_clean = str(sheet_no or "").strip()
        ttl_clean = str(title or "").strip()
        lay_clean = str(layout or "").strip()
        kind_clean = str(sheet_kind or "").strip().lower()
        role_clean = str(role or "").strip().lower()
        cur = by_key.get(k)
        if cur is None:
            by_key[k] = {
                "sheet_id": sid,
                "sheet_no": sno_clean,
                "title": ttl_clean,
                "layout": lay_clean,
                "sheet_kind": kind_clean,
                "role": role_clean,
            }
        else:
            if sno_clean and not cur["sheet_no"]:
                cur["sheet_no"] = sno_clean
            if lay_clean and not cur["layout"]:
                cur["layout"] = lay_clean
            if kind_clean and not cur.get("sheet_kind"):
                cur["sheet_kind"] = kind_clean
            if role_clean and not cur.get("role"):
                cur["role"] = role_clean
            if ttl_clean:
                if not cur["title"]:
                    cur["title"] = ttl_clean
                elif _is_generic_sheet_title(cur["title"], cur["sheet_no"], cur["sheet_id"]) and not _is_generic_sheet_title(ttl_clean, cur["sheet_no"] or sno_clean, sid):
                    cur["title"] = ttl_clean

    sha_by_name: dict[str, str] = {}
    for sf in sf_list:
        if not sf.get("superseded_by") and sf.get("sha256"):
            sha_by_name[Path(str(sf["name"])).name] = str(sf["sha256"]).strip().lower()

    try:
        import plan_index
        summary = plan_index.summary(project_id, sheets=True) or {}
        for f in summary.get("files") or []:
            if isinstance(f, Mapping) and f.get("name") and f.get("sha256") and not f.get("superseded_by"):
                sha_by_name.setdefault(Path(str(f["name"])).name, str(f["sha256"]).strip().lower())
        for sh in summary.get("sheets") or []:
            if isinstance(sh, Mapping) and not sh.get("superseded_by"):
                sid = str(sh.get("sheet_id") or sh.get("key") or "")
                _add(
                    sid,
                    _clean_sheet_no(sh.get("sheet_no") or sh.get("number") or ""),
                    str(sh.get("title") or sh.get("sheet_title") or ""),
                    "",
                    str(sh.get("sheet_kind") or ""),
                    str(sh.get("role") or ""),
                )
    except Exception:  # noqa: BLE001
        pass

    # Supplement sheet numbers/titles/kinds from cached plan-indexer graph (zero API cost).
    graph_doc = _load_plan_graph_doc(project_id)
    for gsh in graph_doc.get("sheets") or []:
        if not isinstance(gsh, Mapping):
            continue
        gsid = str(gsh.get("key") or gsh.get("sheet_id") or "")
        if gsid:
            _add(
                gsid,
                _clean_sheet_no(gsh.get("sheet_no") or gsh.get("number") or ""),
                str(gsh.get("title") or gsh.get("sheet_title") or ""),
                "",
                str(gsh.get("sheet_kind") or gsh.get("kind") or ""),
                str(gsh.get("role") or ""),
            )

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

    # Enrich sheet metadata from per-sheet Vision cache (zero API cost) so cached titles/kinds/numbers are always honored.
    try:
        import local_plan_indexer as lpi
        project_dir = store.PROJECTS_DIR / project_id
        for (fname_k, page_k), row in by_key.items():
            sha = sha_by_name.get(Path(fname_k).name)
            if not sha:
                continue
            vis = lpi.read_vision_cache(project_dir, sha, int(page_k), skey=row["sheet_id"])
            if not isinstance(vis, Mapping):
                continue
            v_sno = _clean_sheet_no(vis.get("sheet_no") or "")
            v_ttl = str(vis.get("sheet_title") or "").strip()
            v_kind = str(vis.get("sheet_kind") or "").strip().lower()
            if v_sno:
                row["sheet_no"] = v_sno
            if v_ttl and (not row["title"] or _is_generic_sheet_title(row["title"], row["sheet_no"], row["sheet_id"])):
                row["title"] = v_ttl
            if v_kind and not row.get("sheet_kind"):
                row["sheet_kind"] = v_kind
    except Exception:  # noqa: BLE001
        pass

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


def _vec_wall_id(safe_sid: str, x1: float, y1: float, x2: float, y2: float) -> str:
    """Deterministic geometry-hash wall ID so rebuilds never collide with sequential reviewed IDs."""
    a = (round(x1 * 20) / 20.0, round(y1 * 20) / 20.0)
    b = (round(x2 * 20) / 20.0, round(y2 * 20) / 20.0)
    if b < a:
        a, b = b, a
    sig = f"{a[0]:.2f},{a[1]:.2f},{b[0]:.2f},{b[1]:.2f}"
    return f"vec_wall_{safe_sid}_{hashlib.sha1(sig.encode('ascii')).hexdigest()[:10]}"


def _pair_centerline_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float, float, float, float, float, float]:
    """Compute exact overlap-interval centerline between two near-parallel segments.

    Returns ``(cx1, cy1, cx2, cy2, wlen, perp_abs, cov_ratio_a)``.
    """
    ax1, ay1, ax2, ay2 = a
    adx, ady = ax2 - ax1, ay2 - ay1
    la = math.hypot(adx, ady)
    if la < 1e-6:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 1e9, 0.0)
    ux, uy = adx / la, ady / la
    nx, ny = -uy, ux
    bx1, by1, bx2, by2 = b
    tb0 = (bx1 - ax1) * ux + (by1 - ay1) * uy
    tb1 = (bx2 - ax1) * ux + (by2 - ay1) * uy
    if tb0 > tb1:
        tb0, tb1 = tb1, tb0
    ov0 = max(0.0, tb0)
    ov1 = min(la, tb1)
    if ov1 <= ov0:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 1e9, 0.0)
    sp1 = (bx1 - ax1) * nx + (by1 - ay1) * ny
    sp2 = (bx2 - ax1) * nx + (by2 - ay1) * ny
    sp = 0.5 * (sp1 + sp2)
    ox, oy = 0.5 * sp * nx, 0.5 * sp * ny
    cx1, cy1 = ax1 + ov0 * ux + ox, ay1 + ov0 * uy + oy
    cx2, cy2 = ax1 + ov1 * ux + ox, ay1 + ov1 * uy + oy
    wlen = ov1 - ov0
    return (cx1, cy1, cx2, cy2, wlen, abs(sp), wlen / la)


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
            elif op == "qu" and len(it) >= 2:
                q = it[1]
                pts_raw = (q.ul, q.ur, q.lr, q.ll) if hasattr(q, "ul") else tuple(q)
                if len(pts_raw) < 4:
                    continue
                if not all(_in_plan_area(float(pt.x), float(pt.y)) for pt in pts_raw[:4]):
                    continue
                qp = [_px_to_world_m(alignment, float(pt.x) * PX_PER_PT, float(pt.y) * PX_PER_PT) for pt in pts_raw[:4]]
                e01x, e01y = qp[1][0] - qp[0][0], qp[1][1] - qp[0][1]
                e12x, e12y = qp[2][0] - qp[1][0], qp[2][1] - qp[1][1]
                e01 = math.hypot(e01x, e01y)
                e12 = math.hypot(e12x, e12y)
                if e01 < 1e-4 or e12 < 1e-4:
                    continue
                if abs(e01x * e12x + e01y * e12y) > 0.15 * e01 * e12:
                    continue
                short_s, long_s = min(e01, e12), max(e01, e12)
                if 0.22 <= short_s <= 0.30 and 0.65 <= long_s <= 0.90:
                    continue  # skip AutoCAD room/text tag boxes (0.25m x 0.77m)
                if 0.07 <= short_s <= 0.42 and long_s >= 0.45:
                    if e01 <= e12:
                        m1 = (0.5 * (qp[0][0] + qp[1][0]), 0.5 * (qp[0][1] + qp[1][1]))
                        m2 = (0.5 * (qp[3][0] + qp[2][0]), 0.5 * (qp[3][1] + qp[2][1]))
                    else:
                        m1 = (0.5 * (qp[1][0] + qp[2][0]), 0.5 * (qp[1][1] + qp[2][1]))
                        m2 = (0.5 * (qp[0][0] + qp[3][0]), 0.5 * (qp[0][1] + qp[3][1]))
                    rect_walls.append((m1[0], m1[1], m2[0], m2[1], short_s))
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
                if math.hypot(wx2 - wx1, wy2 - wy1) < 0.45:
                    continue
                if is_wall_layer:
                    wall_layer_segs.append((wx1, wy1, wx2, wy2))
                else:
                    general_segs.append((wx1, wy1, wx2, wy2))

    # 1. Add rectangular/quad wall solids directly (emit thicker outer plaster quad before inner brick core)
    rect_walls.sort(key=lambda rw: (round(rw[4], 2), math.hypot(rw[2] - rw[0], rw[3] - rw[1])), reverse=True)
    for x1, y1, x2, y2, thick in rect_walls:
        if _is_duplicate_wall((x1, y1, x2, y2), [*existing_walls, *walls], floor_index):
            continue
        walls.append(bim_model.normalize_element({
            "id": _vec_wall_id(safe_sid, x1, y1, x2, y2),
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

    # 2. Pair parallel double-line walls (0.07m .. 0.40m apart) using spatial axis buckets
    #    - Deduplicate AutoCAD overlapping duplicate strokes first
    #    - Never truncate dense AutoCAD sheets to an arbitrary unsorted [:600] slice
    #    - Use contiguous-chain anti-hatch filtering (keeps real walls across corridors)
    #    - Run matched-length twin pass before partial-overlap pass, projecting strictly
    #      onto the overlapping interval so endpoints are never dragged out of place
    def _dedup_segs(raw: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float, float]]:
        seen: set[tuple[int, int, int, int]] = set()
        out: list[tuple[float, float, float, float]] = []
        for x1, y1, x2, y2 in raw:
            ax, ay, bx, by = (x1, y1, x2, y2) if (x1, y1) <= (x2, y2) else (x2, y2, x1, y1)
            k = (round(ax * 100), round(ay * 100), round(bx * 100), round(by * 100))
            if k not in seen:
                seen.add(k)
                out.append((ax, ay, bx, by))
        return out

    if wall_layer_segs:
        pool = _dedup_segs(wall_layer_segs)
    else:
        pool = sorted(
            _dedup_segs(general_segs),
            key=lambda s: math.hypot(s[2] - s[0], s[3] - s[1]),
            reverse=True,
        )[:4000]

    buckets: dict[tuple[str, int], list[int]] = {}
    seg_info: list[tuple[str, int, float]] = []
    for idx, s in enumerate(pool):
        dx = s[2] - s[0]
        dy = s[3] - s[1]
        slen = math.hypot(dx, dy)
        if abs(dy) <= abs(dx) * 0.05:
            axis = "H"
            b = int(math.floor(0.5 * (s[1] + s[3]) / 0.5))
        elif abs(dx) <= abs(dy) * 0.05:
            axis = "V"
            b = int(math.floor(0.5 * (s[0] + s[2]) / 0.5))
        else:
            axis = "A"
            b = 0
        seg_info.append((axis, b, slen))
        buckets.setdefault((axis, b), []).append(idx)

    def _neighbor_indices(idx: int) -> list[int]:
        axis, b, _slen = seg_info[idx]
        if axis == "A":
            return buckets.get(("A", 0), [])
        out: list[int] = []
        for db in (-1, 0, 1):
            out.extend(buckets.get((axis, b + db), ()))
        return out

    # Pre-flag repeating contiguous evenly-spaced parallel arrays (stair treads, louvers, deck hatching)
    array_segs: set[int] = set()
    if not wall_layer_segs:
        for i in range(len(pool)):
            a = pool[i]
            alen = seg_info[i][2]
            if alen < 0.45:
                continue
            adx, ady = a[2] - a[0], a[3] - a[1]
            ux, uy = adx / alen, ady / alen
            nx, ny = -uy, ux
            offsets: list[float] = [0.0]
            for k in _neighbor_indices(i):
                if k == i:
                    continue
                klen = seg_info[k][2]
                if not (0.5 * alen <= klen <= 2.0 * alen):
                    continue
                perp, ov = _seg_distance_and_overlap(a, pool[k])
                if perp <= 1.50 and ov >= 0.45:
                    sk = pool[k]
                    sp = 0.5 * (((sk[0] - a[0]) * nx + (sk[1] - a[1]) * ny) + ((sk[2] - a[0]) * nx + (sk[3] - a[1]) * ny))
                    offsets.append(sp)
            if len(offsets) < 5:
                continue
            offsets.sort()
            uniq_off: list[float] = [offsets[0]]
            for v in offsets[1:]:
                if v - uniq_off[-1] > 0.03:
                    uniq_off.append(v)
            if len(uniq_off) < 5:
                continue
            # Find index of 0.0 in uniq_off and count contiguous chain with 0.04..0.35m spacing
            zero_i = min(range(len(uniq_off)), key=lambda idx_: abs(uniq_off[idx_]))
            chain = 1
            for t in range(zero_i - 1, -1, -1):
                gap = uniq_off[t + 1] - uniq_off[t]
                if 0.04 <= gap <= 0.35:
                    chain += 1
                else:
                    break
            for t in range(zero_i + 1, len(uniq_off)):
                gap = uniq_off[t] - uniq_off[t - 1]
                if 0.04 <= gap <= 0.35:
                    chain += 1
                else:
                    break
            if chain >= 5:
                array_segs.add(i)

    def _emit_paired_wall(i_idx: int, j_idx: int) -> None:
        a = pool[i_idx]
        b = pool[j_idx]
        cx1, cy1, cx2, cy2, wlen, best_perp, _cov = _pair_centerline_overlap(a, b)
        if wlen < 0.45 or best_perp > 0.56:
            return
        if _is_duplicate_wall((cx1, cy1, cx2, cy2), [*existing_walls, *walls], floor_index):
            return
        walls.append(bim_model.normalize_element({
            "id": _vec_wall_id(safe_sid, cx1, cy1, cx2, cy2),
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
        # Detect 3-line vector glazing/window mullion strictly between paired wall lines
        if 0.07 <= best_perp <= 0.30 and 0.60 <= wlen <= 8.0:
            for k in _neighbor_indices(i_idx):
                if k == i_idx or k == j_idx or k in array_segs:
                    continue
                da, oa = _seg_distance_and_overlap(a, pool[k])
                db, ob = _seg_distance_and_overlap(b, pool[k])
                if da > 0.015 and db > 0.015 and abs((da + db) - best_perp) < 0.025 and min(oa, ob) >= 0.50:
                    kx1, ky1, kx2, ky2 = pool[k]
                    openings.append({
                        "kind": "window",
                        "x_m": 0.5 * (kx1 + kx2),
                        "y_m": 0.5 * (ky1 + ky2),
                        "width_m": round(max(0.5, min(4.5, min(oa, ob))), 3),
                        "height_m": 1.4,
                        "sill_m": 0.9,
                        "tag": f"W{len(openings) + 1}",
                        "floor_index": floor_index,
                        "source_sheet": sheet_id,
                    })
                    break

    used: set[int] = set()
    # Pass A: well-matched twin segments (length ratio >= 0.50)
    for i in range(len(pool)):
        if i in used or i in array_segs:
            continue
        a = pool[i]
        la = seg_info[i][2]
        cands = _neighbor_indices(i)
        best_j = -1
        best_score = 1e9
        for j in cands:
            if j <= i or j in used or j in array_segs:
                continue
            lb = seg_info[j][2]
            ratio = min(la, lb) / max(la, lb, 1e-6)
            if ratio < 0.50:
                continue
            perp, ov = _seg_distance_and_overlap(a, pool[j])
            max_t = 0.55 if (ratio >= 0.70 and min(la, lb) >= 2.0) else 0.40
            if 0.07 <= perp <= max_t and ov >= 0.50:
                score = perp + 0.25 * (1.0 - ratio)
                if score < best_score:
                    best_score = score
                    best_j = j
        if best_j >= 0:
            used.add(i)
            used.add(best_j)
            _emit_paired_wall(i, best_j)

    # Pass B: remaining unpaired segments with strong overlap (preserve long line if <40% covered)
    for i in range(len(pool)):
        if i in used or i in array_segs:
            continue
        a = pool[i]
        la = seg_info[i][2]
        cands = _neighbor_indices(i)
        best_j = -1
        best_perp = 1e9
        for j in cands:
            if j <= i or j in used or j in array_segs:
                continue
            lb = seg_info[j][2]
            if max(la, lb) >= 6.0 and min(la, lb) <= 1.4:
                continue
            perp, ov = _seg_distance_and_overlap(a, pool[j])
            if 0.07 <= perp <= 0.40 and ov >= 0.70 and perp < best_perp:
                best_perp = perp
                best_j = j
        if best_j >= 0:
            lb = seg_info[best_j][2]
            _cx1, _cy1, _cx2, _cy2, wlen, _p, _c = _pair_centerline_overlap(a, pool[best_j])
            if wlen >= 0.45:
                if wlen >= 0.40 * la:
                    used.add(i)
                if wlen >= 0.40 * lb:
                    used.add(best_j)
                _emit_paired_wall(i, best_j)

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


def _simplify_poly_m(pts: Sequence[tuple[float, float]], tol_m: float = 0.05) -> list[list[float]]:
    """Ramer-Douglas-Peucker simplification for traced roof polygons (keeps >= 3 vertices)."""
    if len(pts) <= 4:
        return [[round(p[0], 4), round(p[1], 4)] for p in pts]

    def _rdp(seq: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
        if len(seq) <= 2:
            return seq
        ax, ay = seq[0]
        bx, by = seq[-1]
        dx, dy = bx - ax, by - ay
        seg_len = math.hypot(dx, dy)
        max_d = -1.0
        idx = 0
        for i in range(1, len(seq) - 1):
            px, py = seq[i]
            if seg_len < 1e-9:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dx * (ay - py) - (ax - px) * dy) / seg_len
            if d > max_d:
                max_d = d
                idx = i
        if max_d > eps:
            left = _rdp(seq[: idx + 1], eps)
            right = _rdp(seq[idx:], eps)
            return left[:-1] + right
        return [seq[0], seq[-1]]

    out = _rdp(list(pts), tol_m)
    if len(out) < 3:
        out = list(pts[:3])
    return [[round(p[0], 4), round(p[1], 4)] for p in out]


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
    roofs: list[dict[str, Any]] = []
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

    # Map (source_pdf_file, floor_index) -> grid_vision alignment from primary floor plans
    # so A8-* Kusen (door/window placement) sheets reuse the exact grid_vision transform.
    _grid_align_by_file_floor: dict[tuple[str, int], dict[str, Any]] = {}
    for _sh in target_sheets:
        _sid = str(_sh.get("sheet_id") or "")
        if not _sid:
            continue
        _al = _resolve_sheet_alignment(project_id, _sid, bim, ann, mechx)
        _m = str(_al.get("method") or "sheet_origin").strip().lower()
        _align_method_cache[_sid] = _m
        if _m == "grid_vision":
            _fi = int(_num(_al.get("floor_index"), 0))
            _fn = _sid.rsplit("#", 1)[0]
            _wpx, _hpx = _sheet_size_px(project_id, _sid, mechx)
            _grid_align_by_file_floor.setdefault(
                (_fn, _fi),
                {"align": _al, "w_px": _wpx, "h_px": _hpx},
            )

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

        stype = str(sh.get("type") or sh.get("measure_role") or "").strip().lower()
        verts = sh.get("verts_norm") or []
        if not verts:
            continue

        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        fl_idx = int(_num(align.get("floor_index"), 0))
        _elev_m, fl_h = bim_model.level_elevation_and_height(bim, fl_idx)
        w_px, h_px = _sheet_size_px(project_id, sid, mechx)
        if str(align.get("method") or "sheet_origin").strip().lower() == "sheet_origin":
            _fn = sid.rsplit("#", 1)[0]
            _peer = _grid_align_by_file_floor.get((_fn, fl_idx))
            if _peer and abs(_peer["w_px"] - w_px) <= max(2.0, 0.02 * _peer["w_px"]) and abs(_peer["h_px"] - h_px) <= max(2.0, 0.02 * _peer["h_px"]):
                align = _peer["align"]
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

        # Architectural Roofs (from A2-006 / roof plan takeoff shapes)
        if stype in ("polygon", "floor_area") and len(pts_m) >= 3 and (
            _ROOF_COND_RE.search(trade) or _ROOF_COND_RE.search(label)
        ):
            lbl_low = label.lower()
            roof_meta = sh.get("roof") if isinstance(sh.get("roof"), Mapping) else {}
            cond_roof = cond.get("roof") if isinstance(cond.get("roof"), Mapping) else {}
            explicit_slope = (
                _num(roof_meta.get("pitch_deg"), 0.0)
                or _num(roof_meta.get("slope_deg"), 0.0)
                or _num(cond_roof.get("pitch_deg"), 0.0)
                or _num(cond_roof.get("slope_deg"), 0.0)
                or _num(cond.get("pitch_deg"), 0.0)
                or _num(cond.get("slope_deg"), 0.0)
            )
            xs_r = [p[0] for p in pts_m]
            ys_r = [p[1] for p in pts_m]
            short_span = min(max(xs_r) - min(xs_r), max(ys_r) - min(ys_r))
            is_flat_hint = any(k in lbl_low for k in ("panel roof", "flat", "dak", "concrete", "beton")) and not any(
                k in lbl_low for k in ("spandek", "pitched", "gable", "hip")
            )
            if explicit_slope > 0.5:
                slope_deg = round(min(60.0, explicit_slope), 2)
                roof_style = "hip" if short_span >= 6.0 else "shed"
                thick_m = 0.12
                material = "Metal Roof"
            elif is_flat_hint:
                slope_deg = 0.0
                roof_style = "flat"
                thick_m = 0.15
                material = "Roof Panel Deck"
            elif short_span >= 6.0:
                slope_deg = 8.0
                roof_style = "hip"
                thick_m = 0.12
                material = "Spandek Metal Roof"
            else:
                slope_deg = 5.0
                roof_style = "shed"
                thick_m = 0.12
                material = "Metal Roof Canopy"
            simp_poly = _simplify_poly_m(pts_m, 0.05)
            roofs.append(bim_model.normalize_element({
                "id": f"arch_roof_{shape_id}",
                "kind": "roof",
                "discipline": "architectural",
                "name": str(cond.get("name") or cond.get("finish_tag") or f"Roof {len(roofs) + 1}").strip(),
                "tag": str(cond.get("finish_tag") or cond.get("tag") or "RF").strip(),
                "code": str(cond.get("finish_tag") or cond.get("tag") or "RF").strip().upper(),
                "floor_index": fl_idx,
                "polygon_m": simp_poly,
                "thickness_m": thick_m,
                "z_offset_m": round(fl_h, 4),
                "slope_deg": slope_deg,
                "roof_style": roof_style,
                "ridge_axis": "auto",
                "material": material,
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
        skind = str(sh.get("sheet_kind") or "").strip().lower()
        srole = str(sh.get("role") or "").strip().lower()
        combined = f"{sno} {stitle} {slayout} {sid}"
        if skind in ("section", "elevation", "detail", "schedule", "cover"):
            continue
        if srole in ("schedule", "detail", "cover", "section", "elevation"):
            continue
        if _is_non_plan(sh):
            continue
        if _NON_WALL_ARCH_PLAN_RE.search(f"{sno} {stitle} {slayout}"):
            continue
        if page_tools.parse_key(sid) in sheets_with_walls:
            continue
        # Never scan structural or MEP sheets for architectural vector walls (even when Indonesian titles say "DENAH"),
        # except explicit architectural-numbered room plans such as "A2-005 DENAH R. MEP".
        is_explicit_arch_no = bool(re.match(r"^(?:A|AR)[-._\s]?\d", sno, re.I))
        if _STRUCT_SHEET_RE.search(combined) or (_MEP_SHEET_RE.search(combined) and not is_explicit_arch_no):
            continue
        is_arch = bool(_ARCH_SHEET_RE.search(combined)) or True
        if not is_arch:
            continue
        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        align_method = str(align.get("method") or "sheet_origin").strip().lower()
        _align_method_cache[sid] = align_method
        if has_strong_grid_alignment and align_method == "sheet_origin":
            continue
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
    ordered_arch_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    arch_lv_by_idx = {int(_num(lv.get("index"), 0)): lv for lv in ordered_arch_levels}
    walls_by_floor: dict[int, list[dict[str, Any]]] = {}
    for w in walls:
        walls_by_floor.setdefault(int(w["floor_index"]), []).append(w)
    for fl_idx, fl_walls in walls_by_floor.items():
        if fl_idx in slab_floors or len(fl_walls) < 3:
            continue
        if fl_idx in arch_lv_by_idx and _is_partial_split_level(arch_lv_by_idx[fl_idx], ordered_arch_levels):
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
                elif has_strong_grid_alignment:
                    x0 = round(max(x0, gx_min - 2.0), 4)
                    x1 = round(min(x1, gx_max + 2.0), 4)
                    y0 = round(max(y0, gy_min - 2.0), 4)
                    y1 = round(min(y1, gy_max + 2.0), 4)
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
            slab_floors.add(fl_idx)

    # Emit room-scoped architectural footprint slab on partial split-levels (e.g. LOBBY ±0.00)
    for lv in ordered_arch_levels:
        if not _is_partial_split_level(lv, ordered_arch_levels):
            continue
        fl_idx = int(_num(lv.get("index"), 0))
        if fl_idx in slab_floors:
            continue
        matched_rooms = _rooms_for_partial_level(bim, lv)
        rpts = [
            (float(p[0]), float(p[1]))
            for rm in matched_rooms
            for p in (rm.get("polygon_m") or [])
            if isinstance(p, (list, tuple)) and len(p) >= 2
        ]
        if len(rpts) < 3:
            continue
        rx0 = min(p[0] for p in rpts)
        ry0 = min(p[1] for p in rpts)
        rx1 = max(p[0] for p in rpts)
        ry1 = max(p[1] for p in rpts)
        if (rx1 - rx0) < 0.5 or (ry1 - ry0) < 0.5:
            continue
        slabs.append(bim_model.normalize_element({
            "id": f"arch_slab_auto_fl_{fl_idx}",
            "kind": "slab",
            "discipline": "architectural",
            "name": f"{str(lv.get('name') or f'Level {fl_idx + 1}').strip()} Slab",
            "code": "",
            "floor_index": fl_idx,
            "polygon_m": _rect_poly(rx0, ry0, rx1, ry1),
            "thickness_m": 0.15,
            "z_offset_m": -0.15,
            "concrete_grade": "",
            "rebar_code": "",
            "source": "auto_footprint",
            "source_sheet": str(matched_rooms[0].get("source_sheet") or ""),
            "manual_edit": False,
            "reviewed": False,
        }))
        slab_floors.add(fl_idx)

    # Tight stray grid-bubble / exterior callout filter
    if has_strong_grid_alignment and grid_env is not None:
        gx_min, gx_max, gy_min, gy_max, _pad, _grid_area = grid_env
        clean_walls: list[dict[str, Any]] = []
        for w in walls:
            src = str(w.get("source") or "")
            if src in ("pdf_vector", "cad_vector") and not w.get("manual_edit"):
                x1, y1, x2, y2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
                mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                outside_tight = (
                    mx < gx_min - 3.0 or mx > gx_max + 3.0
                    or my < gy_min - 3.0 or my > gy_max + 3.0
                )
                if outside_tight:
                    dx, dy = abs(x2 - x1), abs(y2 - y1)
                    wlen = math.hypot(dx, dy)
                    is_axis = min(dx, dy) <= max(dx, dy) * math.tan(math.radians(5.0))
                    if wlen < 3.0 or not is_axis:
                        continue
            clean_walls.append(w)
        walls = clean_walls

    # Close empty shallow split-level vertical gap (e.g. Semi Basement -> Level 1 across LOBBY)
    levels_sorted = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    lv_by_idx = {int(_num(lv.get("index"), 0)): lv for lv in levels_sorted}
    wall_floors = {int(_num(w.get("floor_index"), 0)) for w in walls}
    for lv in levels_sorted:
        fi = int(_num(lv.get("index"), 0))
        if fi not in wall_floors:
            continue
        mid_lv = lv_by_idx.get(fi + 1)
        next_lv = lv_by_idx.get(fi + 2)
        if mid_lv is None or next_lv is None:
            continue
        if (fi + 1) in wall_floors or (fi + 2) not in wall_floors:
            continue
        mid_h = _num(mid_lv.get("height_m"), 0.0)
        if mid_h <= 1.8:
            span_h = round(_num(next_lv.get("elevation_m"), 0.0) - _num(lv.get("elevation_m"), 0.0), 4)
            if span_h > _num(lv.get("height_m"), 0.0):
                for w in walls:
                    if int(_num(w.get("floor_index"), 0)) == fi and not w.get("manual_edit"):
                        w["height_m"] = span_h

    return [*walls, *slabs, *roofs]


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


def _is_partial_split_level(
    lv: Mapping[str, Any],
    ordered_levels: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True when ``lv`` is a partial/split-level storey (rise to next level < 2.2 m and not highest)."""
    sorted_lvs = sorted(
        (x for x in (ordered_levels or []) if isinstance(x, Mapping)),
        key=lambda x: int(_num(x.get("index"), 0)),
    )
    if len(sorted_lvs) < 2:
        return False
    lv_idx = int(_num(lv.get("index"), 0))
    pos = -1
    for i, item in enumerate(sorted_lvs):
        if int(_num(item.get("index"), 0)) == lv_idx:
            pos = i
            break
    if pos < 0 or pos >= len(sorted_lvs) - 1:
        return False
    elev = float(_num(lv.get("elevation_m"), 0.0))
    next_elev = float(_num(sorted_lvs[pos + 1].get("elevation_m"), elev))
    rise = next_elev - elev
    if rise <= 0.0:
        rise = float(_num(lv.get("height_m"), 0.0))
    return 0.0 < rise < 2.2


def _rooms_for_partial_level(
    bim: Mapping[str, Any],
    lv: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Return non-stair, non-void rooms matching a partial split-level by floor_index or normalized level name."""
    lv_idx = int(_num(lv.get("index"), 0))
    lv_name_norm = re.sub(r"[^a-z0-9]+", " ", str(lv.get("name") or "").lower()).strip()
    matched: list[dict[str, Any]] = []
    for room in bim.get("rooms") or []:
        if not isinstance(room, Mapping):
            continue
        poly = room.get("polygon_m") or []
        if len(poly) < 3:
            continue
        label = " ".join(
            str(room.get(k) or "")
            for k in ("name", "tag", "room", "type", "category")
        ).strip()
        if _STAIR_ROOM_RE.search(label) or _VOID_ROOM_RE.search(label):
            continue
        r_fl = int(_num(room.get("floor_index"), -999))
        r_name_norm = re.sub(r"[^a-z0-9]+", " ", str(room.get("name") or room.get("room") or "").lower()).strip()
        r_tag_norm = re.sub(r"[^a-z0-9]+", " ", str(room.get("tag") or "").lower()).strip()
        name_match = False
        if lv_name_norm and len(lv_name_norm) >= 3:
            pat = rf"\b{re.escape(lv_name_norm)}\b"
            name_match = bool(
                r_name_norm == lv_name_norm
                or r_tag_norm == lv_name_norm
                or re.search(pat, r_name_norm)
                or re.search(pat, r_tag_norm)
            )
        if r_fl == lv_idx or name_match:
            matched.append(dict(room))
    return matched


def _scope_partial_level_slabs(bim: Mapping[str, Any], elements: list[dict[str, Any]]) -> int:
    """Scope auto/grid slabs on partial split-levels to matched rooms, removing phantom full-building slabs."""
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    lv_by_idx = {int(_num(lv.get("index"), 0)): lv for lv in ordered_levels}
    if not lv_by_idx:
        return 0
    changed = 0
    kept: list[dict[str, Any]] = []
    for el in elements:
        if (
            el.get("kind") != "slab"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("structural_grid", "auto_footprint")
        ):
            kept.append(el)
            continue
        fl_idx = int(_num(el.get("floor_index"), 0))
        lv = lv_by_idx.get(fl_idx)
        if lv is None or not _is_partial_split_level(lv, ordered_levels):
            kept.append(el)
            continue
        matched_rooms = _rooms_for_partial_level(bim, lv)
        rpts = [
            (float(p[0]), float(p[1]))
            for rm in matched_rooms
            for p in (rm.get("polygon_m") or [])
            if isinstance(p, (list, tuple)) and len(p) >= 2
        ]
        if len(rpts) < 3:
            # Drop phantom full-building structural_grid / auto_footprint slab on unroomed partial split-level
            changed += 1
            continue
        rx0 = min(p[0] for p in rpts)
        ry0 = min(p[1] for p in rpts)
        rx1 = max(p[0] for p in rpts)
        ry1 = max(p[1] for p in rpts)
        if (rx1 - rx0) < 0.5 or (ry1 - ry0) < 0.5:
            changed += 1
            continue
        poly = el.get("polygon_m") or []
        target_poly = _rect_poly(rx0, ry0, rx1, ry1)
        if len(poly) >= 3:
            sx0, sy0, sx1, sy1 = _poly_bbox(poly)
            if (
                abs(sx0 - rx0) > 0.25
                or abs(sy0 - ry0) > 0.25
                or abs(sx1 - rx1) > 0.25
                or abs(sy1 - ry1) > 0.25
                or len(poly) != 4
            ):
                el["polygon_m"] = target_poly
                gross_a, _ = _polygon_area_and_perimeter(target_poly)
                el["holes_m"] = []
                el["gross_area_m2"] = round(gross_a, 4)
                el["void_area_m2"] = 0.0
                el["net_area_m2"] = round(gross_a, 4)
                changed += 1
        kept.append(el)
    if changed > 0:
        elements[:] = kept
    return changed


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
                if fl_idx > ground_idx and fl_h >= 1.5 and col_h_m > fl_h:
                    col_h_m = fl_h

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
                        if grid_env is not None:
                            gx_min, gx_max, gy_min, gy_max, _pad, _grid_area = grid_env
                            if not (gx_min - 1.0 <= sx <= gx_max + 1.0 and gy_min - 1.0 <= sy <= gy_max + 1.0):
                                continue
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
                    if fl_idx > ground_idx and fl_h >= 1.5 and col_h_m > fl_h:
                        col_h_m = fl_h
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
                full_poly = [[xs_grid[0], ys_grid[0]], [xs_grid[-1], ys_grid[0]], [xs_grid[-1], ys_grid[-1]], [xs_grid[0], ys_grid[-1]]]
                placed_any = False
                for lv in target_lvs:
                    fl_idx = int(lv.get("index") or 0)
                    if fl_idx in occupied_slab_floors:
                        continue
                    poly = full_poly
                    if _is_partial_split_level(lv, levels):
                        matched_rooms = _rooms_for_partial_level(bim, lv)
                        rpts = [
                            (float(p[0]), float(p[1]))
                            for rm in matched_rooms
                            for p in (rm.get("polygon_m") or [])
                            if isinstance(p, (list, tuple)) and len(p) >= 2
                        ]
                        if len(rpts) < 3:
                            continue
                        rx0 = min(p[0] for p in rpts)
                        ry0 = min(p[1] for p in rpts)
                        rx1 = max(p[0] for p in rpts)
                        ry1 = max(p[1] for p in rpts)
                        if (rx1 - rx0) < 0.5 or (ry1 - ry0) < 0.5:
                            continue
                        poly = _rect_poly(rx0, ry0, rx1, ry1)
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

    # Synthesize steel WF roof columns under uncovered roof-frame beams (e.g. STR-01-29 RANGKA ATAP)
    roof_fl_indices = [
        int(_num(lv.get("index"), 0))
        for lv in levels
        if re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
    ]
    if not roof_fl_indices and levels:
        roof_fl_indices = [max(int(_num(lv.get("index"), 0)) for lv in levels)]
    wf_d_mm, wf_w_mm = 300.0, 150.0
    for sh in struct_sheets:
        title_blob = f"{sh.get('sheet_no') or ''} {sh.get('title') or ''} {sh.get('layout') or ''}"
        if not re.search(r"\b(?:rangka\s*atap|roof\s*frame|atap|baja|steel)\b", title_blob, re.I):
            continue
        p_wf, pg_wf = _sheet_pdf_path_and_page(project_id, str(sh["sheet_id"]))
        if not p_wf.is_file() or p_wf.suffix.lower() == ".cad":
            continue
        try:
            wf_words = [str(w[4] or "") for w in (pdfdoc.page_words(p_wf, page=pg_wf) or []) if len(w) >= 5]
            wf_txt = " ".join(wf_words)
            m_wf = re.search(r"\bWF\s*(\d{2,3})\s*[x×]\s*(\d{2,3})\b", wf_txt, re.I)
            if m_wf:
                wf_d_mm = float(m_wf.group(1))
                wf_w_mm = float(m_wf.group(2))
                break
        except Exception:  # noqa: BLE001
            pass
    for rfi in roof_fl_indices:
        r_beams = [e for e in elements if e.get("kind") == "beam" and int(_num(e.get("floor_index"), 0)) == rfi and _num(e.get("z_offset_m"), 0.0) > 0.0]
        if not r_beams:
            continue
        _relev, rfl_h = bim_model.level_elevation_and_height(bim, rfi)
        if rfl_h < 0.8:
            continue
        existing_top_cols = [(float(e["x_m"]), float(e["y_m"])) for e in elements if e.get("kind") == "column" and int(_num(e.get("floor_index"), 0)) == rfi]
        below_cols = [e for e in elements if e.get("kind") == "column" and int(_num(e.get("floor_index"), 0)) == rfi - 1]
        if not below_cols:
            below_cols = [e for e in elements if e.get("kind") == "column" and int(_num(e.get("floor_index"), 0)) < rfi]
        seen_wf: list[tuple[float, float]] = list(existing_top_cols)
        wf_seq = 0
        for bc in below_cols:
            cx, cy = float(bc["x_m"]), float(bc["y_m"])
            if any(math.hypot(cx - px, cy - py) <= 0.65 for px, py in seen_wf):
                continue
            touches_beam = any(
                math.hypot(cx - float(bm["x1_m"]), cy - float(bm["y1_m"])) <= 0.65
                or math.hypot(cx - float(bm["x2_m"]), cy - float(bm["y2_m"])) <= 0.65
                for bm in r_beams
            )
            if not touches_beam:
                continue
            seen_wf.append((cx, cy))
            wf_seq += 1
            elements.append(bim_model.normalize_element({
                "id": f"str_col_wf_{rfi}_{wf_seq}",
                "kind": "column",
                "discipline": "structural",
                "name": f"Steel Column WF {int(wf_d_mm)}x{int(wf_w_mm)}",
                "code": "WF",
                "floor_index": rfi,
                "x_m": cx,
                "y_m": cy,
                "width_m": round(max(0.10, wf_w_mm / 1000.0), 4),
                "depth_m": round(max(0.10, wf_d_mm / 1000.0), 4),
                "height_m": rfl_h,
                "z_offset_m": 0.0,
                "rotation_deg": 0.0,
                "concrete_grade": f"Steel WF {int(wf_d_mm)}x{int(wf_w_mm)}",
                "rebar_code": "WF",
                "source": "steel_roof_frame",
                "source_sheet": "",
                "manual_edit": False,
                "reviewed": False,
            }))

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
            if rlist:
                el_copy["adjacent_rooms"] = list(rlist)
                el_copy["room"] = rlist[0]
            changed_meta = True
        elif el_copy.get("kind") == "slab" and eid in slab_finishes_map:
            el_copy["room_finishes"] = slab_finishes_map[eid]
            changed_meta = True
        updated_elements.append(el_copy)

    if changed_meta:
        payload: dict[str, Any] = {"elements": updated_elements}
        if rooms_out:
            payload["rooms"] = rooms_out
        merged_bim = bim_model.save_bim(
            project_id,
            payload,
            preserve_alignment_fields=True,
        )
    return merged_bim


# ── Sheet Metadata, Room Polygons & Spatial Wall/Slab Enrichment ────────────

_FINISH_CODE_ONLY_RE = re.compile(r"^(?:[A-Z]{1,3}[-._]?\d{1,3}[A-Z]?)$", re.I)
_GENERIC_ROOM_NAME_RE = re.compile(r"^(?:room|ruang|space|zone|area)\s*#?\d+$", re.I)
_JUNK_ROOM_NAME_RE = re.compile(
    r"^(?:notasi|keterangan|catatan|legend|legenda|skala|scale|detail|potongan|tampak|"
    r"sw|sika\s*top|tul\.?\s*miring|jarak\s*penumpu|balok\s*bentang\s*panjang|"
    r"start\s*point|unassigned\s*floor|floor\s*transition|roof\s*field.*|panel\s*roof.*)$",
    re.I,
)
_ROOF_COND_RE = re.compile(r"\b(?:roof|roofing|atap|spandek|genteng|ridge|nok)\b", re.I)
_MATERIAL_NOT_ROOM_RE = re.compile(
    r"\b(?:tile|keramik|ceramic|porcelain|granit|marble|marmer|vinyl|lvt|vct|parquet|parket|"
    r"carpet|karpet|epoxy|hardener|waterproof|membrane|paint|cat\s+|plaster|plester|gypsum|"
    r"concrete|beton|masonry|bata|paving|koral|andesit|habitat|propan|sika|fosroc|"
    r"\d+\s*[x×]\s*\d+\s*(?:cm|mm))\b",
    re.I,
)
_FLOOR_FINISH_CODE_RE = re.compile(r"^(?:F|FL|FLR)[-._]?\d{1,3}[A-Z]?$", re.I)
_WALL_FINISH_CODE_RE = re.compile(r"^(?:W|WL|WT|PT)[-._]?\d{1,3}[A-Z]?$", re.I)
_CEILING_FINISH_CODE_RE = re.compile(r"^(?:C|CLG|PL)[-._]?\d{1,3}[A-Z]?$", re.I)


def _norm_room_name(raw: Any) -> str:
    s = re.sub(r"\s+", " ", str(raw or "").strip())
    return s


def _is_generic_room_name(name: str) -> bool:
    s = _norm_room_name(name)
    return not s or bool(_GENERIC_ROOM_NAME_RE.match(s))


def _is_clean_room_name(name: str) -> bool:
    s = _norm_room_name(name)
    if len(s) < 2:
        return False
    if not re.search(r"[A-Za-z]", s):
        return False
    if _FINISH_CODE_ONLY_RE.match(s):
        return False
    if _JUNK_ROOM_NAME_RE.match(s):
        return False
    if re.search(r"\b\d[\d,.]*\s*(?:sf|m2|m²|sq\.?\s*ft)\b", s, re.I):
        return False
    return True


def _polygon_bbox(poly: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [float(p[0]) for p in poly]
    ys = [float(p[1]) for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _polygon_area_and_perimeter(poly: Sequence[Sequence[float]]) -> tuple[float, float]:
    n = len(poly)
    if n < 3:
        return 0.0, 0.0
    area2 = 0.0
    perim = 0.0
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        area2 += x1 * y2 - x2 * y1
        perim += math.hypot(x2 - x1, y2 - y1)
    return abs(area2) * 0.5, perim


def _polygon_centroid(poly: Sequence[Sequence[float]]) -> tuple[float, float]:
    n = len(poly)
    if n == 0:
        return 0.0, 0.0
    if n < 3:
        return (
            sum(float(p[0]) for p in poly) / n,
            sum(float(p[1]) for p in poly) / n,
        )
    area6 = 0.0
    cx_acc = 0.0
    cy_acc = 0.0
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        cross = x1 * y2 - x2 * y1
        area6 += cross
        cx_acc += (x1 + x2) * cross
        cy_acc += (y1 + y2) * cross
    if abs(area6) < 1e-8:
        return (
            sum(float(p[0]) for p in poly) / n,
            sum(float(p[1]) for p in poly) / n,
        )
    return cx_acc / (3.0 * area6), cy_acc / (3.0 * area6)


def _point_in_polygon(px: float, py: float, poly: Sequence[Sequence[float]], eps: float = 1e-6) -> bool:
    """Pure-Python ray-casting point-in-polygon test (inclusive of boundary within ``eps``)."""
    n = len(poly)
    if n < 3:
        return False
    inside = False
    x1, y1 = float(poly[-1][0]), float(poly[-1][1])
    for pt in poly:
        x2, y2 = float(pt[0]), float(pt[1])
        # Boundary check
        dist, _along, _seg_len = _point_to_segment(px, py, x1, y1, x2, y2)
        if dist <= eps:
            return True
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _point_to_polygon_distance(px: float, py: float, poly: Sequence[Sequence[float]]) -> float:
    """Return 0.0 if ``(px, py)`` is inside ``poly``, else shortest distance to its edges."""
    if len(poly) < 3:
        return 1e9
    if _point_in_polygon(px, py, poly):
        return 0.0
    best = 1e9
    x1, y1 = float(poly[-1][0]), float(poly[-1][1])
    for pt in poly:
        x2, y2 = float(pt[0]), float(pt[1])
        d, _along, _seg_len = _point_to_segment(px, py, x1, y1, x2, y2)
        if d < best:
            best = d
        x1, y1 = x2, y2
    return best


def _bboxes_overlap_ratio(
    b1: tuple[float, float, float, float],
    b2: tuple[float, float, float, float],
) -> float:
    ix0 = max(b1[0], b2[0])
    iy0 = max(b1[1], b2[1])
    ix1 = min(b1[2], b2[2])
    iy1 = min(b1[3], b2[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    a1 = max(1e-9, (b1[2] - b1[0]) * (b1[3] - b1[1]))
    a2 = max(1e-9, (b2[2] - b2[0]) * (b2[3] - b2[1]))
    return inter / min(a1, a2)


def _enrich_sheet_alignment_metadata(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Populate clean ``sheet_no`` and ``sheet_title`` on every ``bim['sheet_alignments']`` entry."""
    raw_aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    if not raw_aligns:
        return {}, False

    meta_by_key: dict[tuple[str, int], dict[str, str]] = {}

    def _merge_meta(sid: str, sno: str, title: str) -> None:
        if not sid:
            return
        k = page_tools.parse_key(sid)
        cur = meta_by_key.setdefault(k, {"sheet_no": "", "sheet_title": ""})
        sno_c = _clean_sheet_no(sno)
        ttl_c = str(title or "").strip()
        if sno_c and not cur["sheet_no"]:
            cur["sheet_no"] = sno_c
        if ttl_c and not _is_generic_sheet_title(ttl_c, sno_c or cur["sheet_no"], sid):
            if not cur["sheet_title"] or _is_generic_sheet_title(cur["sheet_title"], cur["sheet_no"], sid):
                cur["sheet_title"] = ttl_c

    for sh in target_sheets or []:
        if isinstance(sh, Mapping) and sh.get("sheet_id"):
            _merge_meta(
                str(sh["sheet_id"]),
                str(sh.get("sheet_no") or ""),
                str(sh.get("title") or sh.get("sheet_title") or ""),
            )

    # Supplement from cached graph & plan_index & vision cache for any aligned sheets not covered above
    graph_doc = _load_plan_graph_doc(project_id)
    for gsh in graph_doc.get("sheets") or []:
        if isinstance(gsh, Mapping):
            gsid = str(gsh.get("key") or gsh.get("sheet_id") or "")
            if gsid:
                _merge_meta(
                    gsid,
                    str(gsh.get("sheet_no") or gsh.get("number") or ""),
                    str(gsh.get("title") or gsh.get("sheet_title") or ""),
                )

    missing_keys = [
        (sid, page_tools.parse_key(str(sid)))
        for sid in raw_aligns.keys()
        if not (
            meta_by_key.get(page_tools.parse_key(str(sid)), {}).get("sheet_no")
            and meta_by_key.get(page_tools.parse_key(str(sid)), {}).get("sheet_title")
        )
    ]
    if missing_keys:
        sha_by_name: dict[str, str] = {}
        rec = store.get_project(project_id) or {}
        for sf in rec.get("source_files") or []:
            if isinstance(sf, Mapping) and sf.get("name") and sf.get("sha256") and not sf.get("superseded_by"):
                sha_by_name[Path(str(sf["name"])).name] = str(sf["sha256"]).strip().lower()
        try:
            import plan_index
            summary = plan_index.summary(project_id, sheets=True) or {}
            for f in summary.get("files") or []:
                if isinstance(f, Mapping) and f.get("name") and f.get("sha256") and not f.get("superseded_by"):
                    sha_by_name.setdefault(Path(str(f["name"])).name, str(f["sha256"]).strip().lower())
            for sh in summary.get("sheets") or []:
                if isinstance(sh, Mapping) and not sh.get("superseded_by"):
                    sid_p = str(sh.get("sheet_id") or sh.get("key") or "")
                    _merge_meta(
                        sid_p,
                        str(sh.get("sheet_no") or sh.get("number") or ""),
                        str(sh.get("title") or sh.get("sheet_title") or ""),
                    )
        except Exception:  # noqa: BLE001
            pass
        try:
            import local_plan_indexer as lpi
            project_dir = store.PROJECTS_DIR / project_id
            for sid, (fname_k, page_k) in missing_keys:
                sha = sha_by_name.get(Path(fname_k).name)
                if not sha:
                    continue
                vis = lpi.read_vision_cache(project_dir, sha, int(page_k), skey=str(sid))
                if isinstance(vis, Mapping):
                    _merge_meta(
                        str(sid),
                        str(vis.get("sheet_no") or ""),
                        str(vis.get("sheet_title") or ""),
                    )
        except Exception:  # noqa: BLE001
            pass

    out_aligns: dict[str, dict[str, Any]] = {}
    changed = False
    for sid, raw_al in raw_aligns.items():
        if not isinstance(raw_al, Mapping):
            continue
        al = dict(raw_al)
        k = page_tools.parse_key(str(sid))
        meta = meta_by_key.get(k) or {}
        cur_no = str(al.get("sheet_no") or "").strip()
        cur_title = str(al.get("sheet_title") or "").strip()
        m_no = meta.get("sheet_no") or ""
        m_title = meta.get("sheet_title") or ""
        if not cur_no and m_no:
            al["sheet_no"] = m_no
            cur_no = m_no
            changed = True
        if m_title and (not cur_title or _is_generic_sheet_title(cur_title, cur_no, str(sid))):
            if not _is_generic_sheet_title(m_title, cur_no, str(sid)):
                al["sheet_title"] = m_title
                changed = True
        elif cur_title and _is_generic_sheet_title(cur_title, cur_no, str(sid)) and _RAW_FILENAME_TITLE_RE.search(cur_title):
            al["sheet_title"] = ""
            changed = True
        out_aligns[str(sid)] = al

    return out_aligns, changed


def _load_finish_legend_map(project_id: str) -> dict[str, str]:
    """Load cached ``index/legends.json.gz`` code -> material description map (zero API cost)."""
    leg_path = store.PROJECTS_DIR / project_id / "index" / "legends.json.gz"
    if not leg_path.is_file():
        return {}
    try:
        with gzip.open(leg_path, "rt", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError, EOFError):
        return {}
    if not isinstance(doc, Mapping):
        return {}
    out: dict[str, str] = {}
    files = doc.get("files") if isinstance(doc.get("files"), Mapping) else {}
    for fobj in files.values():
        if not isinstance(fobj, Mapping):
            continue
        for entry in fobj.get("entries") or []:
            if not isinstance(entry, Mapping):
                continue
            code = str(entry.get("code") or "").strip().upper()
            desc = re.sub(r"\s+", " ", str(entry.get("description") or "").strip()).rstrip("- ")
            if not code or not desc:
                continue
            if _FLOOR_FINISH_CODE_RE.match(code) or _WALL_FINISH_CODE_RE.match(code) or _CEILING_FINISH_CODE_RE.match(code):
                if code not in out or len(desc) > len(out[code]):
                    out[code] = desc
    return out


def _infer_finish_category(
    code: str,
    name: str,
    trade: str = "",
    flooring_type: str = "",
) -> str:
    ft = str(flooring_type or "").strip().lower()
    tr = str(trade or "").strip().lower()
    cd = str(code or "").strip().upper()
    blob = f"{cd} {name} {tr} {ft}".lower()
    if any(k in blob for k in ("waterproof", "membrane", "anti bocor", "wp-")):
        return "waterproofing"
    if any(k in blob for k in ("skirting", "plint", "baseboard")):
        return "skirting"
    if _CEILING_FINISH_CODE_RE.match(cd) or any(k in blob for k in ("ceiling", "plafon", "gypsum", "soffit")):
        return "ceiling"
    is_wall_finish = bool(
        _WALL_FINISH_CODE_RE.match(cd)
        or any(k in tr for k in ("paint", "wall covering", "wall finish"))
        or any(k in blob for k in ("cat dinding", "dinding", "decorshield", "decorlotus", "kamprot", "wall tile", "wallpaper"))
    )
    if is_wall_finish:
        if any(k in blob for k in ("tile", "keramik", "ceramic", "porcelain", "30x60", "andesit", "batu")):
            return "wall_ceramic"
        if any(k in blob for k in ("panel", "wpc", "hpl", "fluted", "wallpaper", "acoustic")):
            return "wall_panel"
        return "wall_paint"
    if ft == "hardwood" or any(k in blob for k in ("parket", "parquet", "teak", "wood", "vinyl", "lvt", "vct", "spc", "laminate")):
        return "floor_wood_vinyl"
    if ft == "sealed_concrete" or any(k in blob for k in ("hardener", "epoxy", "polyurethane", "nito floor")):
        return "floor_epoxy"
    if ft == "stone" or any(k in blob for k in ("marble", "marmer", "granit", "stone", "paving", "koral", "batu", "rumput", "terrazzo")):
        return "floor_stone"
    if ft in ("ceramic", "porcelain") or any(k in blob for k in ("tile", "keramik", "ceramic", "porcelain", "60x60", "30x30", "15x60", "habitat")):
        return "floor_ceramic"
    if _FLOOR_FINISH_CODE_RE.match(cd) or "floor" in tr or "lantai" in blob:
        return "floor_ceramic"
    return "floor_ceramic"


def _extract_condition_finish_info(
    cond: Mapping[str, Any],
    legend_map: Mapping[str, str],
) -> dict[str, str] | None:
    """Return normalized ``{material_code, material_name, category, color_hex}`` for a finish condition."""
    if not isinstance(cond, Mapping):
        return None
    trade = str(cond.get("trade") or "").strip().lower()
    if _MEP_TRADE_RE.search(trade) or _ROOF_COND_RE.search(trade):
        return None
    ftag = str(cond.get("finish_tag") or cond.get("tag") or "").strip()
    cname = str(cond.get("name") or "").strip()
    cmat = str(cond.get("material") or "").strip()
    cblob = f"{ftag} {cname} {trade}".strip()
    if not cblob:
        return None
    if _DOOR_RE.search(cblob) or _WINDOW_RE.search(cblob) or _ROOF_COND_RE.search(cblob):
        return None
    ftag_low = ftag.lower()
    if "unassigned" in ftag_low or "transition" in ftag_low or str(cond.get("flooring_type") or "").lower() == "transition":
        return None

    buildup_finish = ""
    for item in cond.get("buildup") or []:
        if isinstance(item, Mapping) and str(item.get("role") or "").strip().lower() == "finish":
            cand = re.sub(r"\s+", " ", str(item.get("item") or "").strip()).rstrip("- ")
            if cand and "unassigned" not in cand.lower():
                buildup_finish = cand
                break

    code = ftag.upper() if ftag else ""
    mat_name = cmat or buildup_finish or (legend_map.get(code, "") if code else "") or cname or ftag
    mat_name = re.sub(r"\s+", " ", mat_name).strip().rstrip("- ")
    if not code and not mat_name:
        return None

    is_finish = bool(
        _FLOOR_FINISH_CODE_RE.match(code)
        or _WALL_FINISH_CODE_RE.match(code)
        or _CEILING_FINISH_CODE_RE.match(code)
        or buildup_finish
        or str(cond.get("work_package_id") or "").lower() in ("flooring", "finishes", "paint", "wall_covering", "ceiling")
        or _SLAB_ARCH_RE.search(trade)
        or _SLAB_ARCH_RE.search(cblob)
        or _MATERIAL_NOT_ROOM_RE.search(mat_name)
    )
    if not is_finish:
        return None

    return {
        "material_code": code or mat_name[:24].upper(),
        "material_name": mat_name,
        "category": _infer_finish_category(code, mat_name, trade, str(cond.get("flooring_type") or "")),
        "color_hex": str(cond.get("color") or cond.get("fill") or "").strip(),
    }


def _extract_shape_room_label(sh: Mapping[str, Any], cond: Mapping[str, Any]) -> str:
    """Extract a clean room name from an annotation shape or its condition, if present."""
    origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
    candidates = [
        origin.get("room"),
        origin.get("room_name"),
        sh.get("room"),
        sh.get("room_name"),
        sh.get("name"),
        sh.get("label"),
    ]
    for raw in candidates:
        s = _norm_room_name(raw)
        if not s:
            continue
        # Strip leading finish code prefix such as "F.07 · RUANG BELAJAR" or "F.07 - LOBBY"
        m_pref = re.match(r"^(?:[A-Z]{1,3}[-._]?\d{1,3}[A-Z]?)\s*[·:\-/]\s*(.+)$", s, re.I)
        if m_pref:
            s = _norm_room_name(m_pref.group(1))
        if _is_clean_room_name(s) and not _MATERIAL_NOT_ROOM_RE.search(s):
            return s

    # Condition fallback only when condition itself represents a named room (not a material)
    cond_trade = str(cond.get("trade") or "").strip().lower()
    if cond_trade in ("room", "rooms", "space", "spaces"):
        for raw in (cond.get("name"), cond.get("finish_tag")):
            s = _norm_room_name(raw)
            if _is_clean_room_name(s) and not _MATERIAL_NOT_ROOM_RE.search(s):
                return s
    return ""


_WALL_STRIP_ROOM_RE = re.compile(r"(?:^|\s-\s*)wall\s+\d+\b", re.I)


def _is_wall_strip_pseudo_room(name: str, poly: Sequence[Sequence[float]]) -> bool:
    """Return True for wall-finish strip annotations masquerading as rooms."""
    if _WALL_STRIP_ROOM_RE.search(str(name or "")):
        return True
    if poly and len(poly) >= 3:
        bb = _polygon_bbox(poly)
        if min(bb[2] - bb[0], bb[3] - bb[1]) < 0.55:
            return True
    return False


def _extract_rooms_and_finish_zones(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    target_sheets: Sequence[Mapping[str, Any]],
    rebar_condition_ids: set[str],
    rebar_codes: set[str],
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """Extract clean deduplicated rooms and floor/wall finish polygons in world SI meters."""
    legend_map = _load_finish_legend_map(project_id)
    has_strong_grid_alignment = _grid_envelope(bim) is not None and _count_grid_aligned_sheets(bim) >= 2
    aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    levels_by_idx = {
        int(lv.get("index", i)): str(lv.get("name") or f"Level {i + 1}")
        for i, lv in enumerate(bim.get("levels") or [])
        if isinstance(lv, Mapping)
    }

    sheet_meta_by_key: dict[tuple[str, int], Mapping[str, Any]] = {}
    for sh in target_sheets or []:
        if isinstance(sh, Mapping) and sh.get("sheet_id"):
            sheet_meta_by_key[page_tools.parse_key(str(sh["sheet_id"]))] = sh

    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }

    ann_rooms: list[dict[str, Any]] = []
    finish_zones_by_floor: dict[int, list[dict[str, Any]]] = {}

    # 1. Extract room polygons & finish zones from annotations.json shapes
    for idx, sh in enumerate(ann.get("shapes") or []):
        if not isinstance(sh, Mapping):
            continue
        origin = sh.get("origin") if isinstance(sh.get("origin"), Mapping) else {}
        if origin.get("rejected"):
            continue
        sid = str(sh.get("sheet_id") or "")
        if not sid:
            continue
        cid = str(sh.get("condition_id") or "")
        if cid in rebar_condition_ids:
            continue
        cond = conds.get(cid) or {}
        cond_tag = str(cond.get("rebar_code") or cond.get("finish_tag") or cond.get("tag") or "").strip().upper()
        if cond_tag and cond_tag in rebar_codes:
            continue
        trade = str(cond.get("trade") or "").strip().lower()
        if _MEP_TRADE_RE.search(trade) or _ROOF_COND_RE.search(trade):
            continue

        stype = str(sh.get("type") or "").strip().lower()
        mrole = str(sh.get("measure_role") or "").strip().lower()
        if stype in ("polyline", "line", "count") or mrole in ("count", "linear", "perimeter"):
            continue
        verts = sh.get("verts_norm") or []
        if not isinstance(verts, Sequence) or len(verts) < 3:
            continue

        align = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        align_method = str(align.get("method") or "sheet_origin").strip().lower()
        if has_strong_grid_alignment and align_method == "sheet_origin":
            continue

        fl_idx = int(_num(align.get("floor_index"), 0))
        fl_name = str(align.get("floor_name") or levels_by_idx.get(fl_idx) or f"Level {fl_idx + 1}")
        w_px, h_px = _sheet_size_px(project_id, sid, mechx)
        pts_m = [_px_to_world_m(align, float(v[0]) * w_px, float(v[1]) * h_px) for v in verts if len(v) >= 2]
        if len(pts_m) < 3:
            continue
        area_m2, perim_m = _polygon_area_and_perimeter(pts_m)
        if area_m2 < 0.25:
            continue
        cx, cy = _polygon_centroid(pts_m)
        poly_list = [[p[0], p[1]] for p in pts_m]

        room_lbl = _extract_shape_room_label(sh, cond)
        fin_info = _extract_condition_finish_info(cond, legend_map)
        shape_id = _safe_id(str(sh.get("id") or f"ann_{idx + 1}"))

        if fin_info is not None:
            fz_entry = {
                "material_code": fin_info["material_code"],
                "material_name": fin_info["material_name"],
                "category": fin_info["category"],
                "color_hex": fin_info["color_hex"],
                "room": room_lbl,
                "source_sheet": sid,
                "floor_index": fl_idx,
                "area_m2": round(area_m2, 4),
                "x_m": round(cx, 4),
                "y_m": round(cy, 4),
                "polygon_m": poly_list,
                "_bbox": _polygon_bbox(poly_list),
            }
            finish_zones_by_floor.setdefault(fl_idx, []).append(fz_entry)

        is_wall_finish_cat = (
            fin_info is not None
            and str(fin_info.get("category") or "").strip().lower().startswith(("wall", "skirting", "base"))
        )
        if room_lbl and not is_wall_finish_cat and not _is_wall_strip_pseudo_room(room_lbl, poly_list):
            rm_finishes = []
            if fin_info is not None:
                rm_finishes.append({
                    "material_code": fin_info["material_code"],
                    "material_name": fin_info["material_name"],
                    "category": fin_info["category"],
                    "room": room_lbl,
                    "source_sheet": sid,
                    **({"color_hex": fin_info["color_hex"]} if fin_info.get("color_hex") else {}),
                })
            ann_rooms.append({
                "id": f"ann_room_f{fl_idx}_{shape_id}",
                "name": room_lbl,
                "floor_index": fl_idx,
                "floor_name": fl_name,
                "source_sheet": sid,
                "area_m2": round(area_m2, 4),
                "perimeter_m": round(perim_m, 4),
                "x_m": round(cx, 4),
                "y_m": round(cy, 4),
                "polygon_m": poly_list,
                "finishes": rm_finishes,
                "_priority": 0,
            })

    # 2. Extract named rooms from cached plan-indexer graph (graph.v1.plan-indexer.json.gz)
    graph_rooms: list[dict[str, Any]] = []
    graph_doc = _load_plan_graph_doc(project_id)
    graph_sheets_by_key = {
        page_tools.parse_key(str(s.get("key") or s.get("sheet_id") or "")): s
        for s in (graph_doc.get("sheets") or [])
        if isinstance(s, Mapping) and (s.get("key") or s.get("sheet_id"))
    }
    align_by_key = {
        page_tools.parse_key(str(sid)): (str(sid), al)
        for sid, al in aligns.items()
        if isinstance(al, Mapping)
    }

    def _sheet_room_priority(sid: str) -> int:
        k = page_tools.parse_key(sid)
        meta = sheet_meta_by_key.get(k) or {}
        gmeta = graph_sheets_by_key.get(k) or {}
        sno = str(meta.get("sheet_no") or gmeta.get("sheet_no") or gmeta.get("number") or "")
        ttl = str(meta.get("title") or meta.get("sheet_title") or gmeta.get("title") or "")
        blob = f"{sno} {ttl}"
        if _PRIMARY_ARCH_FLOOR_PLAN_RE.search(blob) and not _NON_WALL_ARCH_PLAN_RE.search(blob):
            return 1
        if re.match(r"^A[-._]?5[-._]?\d", sno, re.I) or "FINISHING LANTAI" in ttl.upper():
            return 2
        return 3

    for r_idx, grm in enumerate(graph_doc.get("rooms") or []):
        if not isinstance(grm, Mapping):
            continue
        sid = str(grm.get("sheet") or grm.get("sheet_id") or "")
        if not sid:
            continue
        k = page_tools.parse_key(sid)
        if k not in align_by_key:
            continue
        aligned_sid, al = align_by_key[k]
        align_method = str(al.get("method") or "sheet_origin").strip().lower()
        if has_strong_grid_alignment and align_method == "sheet_origin":
            continue

        # Filter out non-plan, structural, MEP, and auxiliary/outbuilding sheets
        meta = sheet_meta_by_key.get(k) or {}
        gmeta = graph_sheets_by_key.get(k) or {}
        sno = str(al.get("sheet_no") or meta.get("sheet_no") or gmeta.get("sheet_no") or gmeta.get("number") or "")
        ttl = str(al.get("sheet_title") or meta.get("title") or gmeta.get("title") or "")
        skind = str(meta.get("sheet_kind") or gmeta.get("sheet_kind") or gmeta.get("kind") or "").strip().lower()
        if skind in ("section", "elevation", "detail", "schedule", "cover"):
            continue
        sh_row_chk = {"sheet_id": aligned_sid, "sheet_no": sno, "title": ttl, "layout": str(meta.get("layout") or "")}
        if _is_auxiliary_sheet(sh_row_chk):
            continue
        combined = f"{sno} {ttl} {aligned_sid}"
        is_explicit_arch_no = bool(re.match(r"^(?:A|AR)[-._\s]?\d", sno, re.I))
        if _STRUCT_SHEET_RE.search(combined) or (_MEP_SHEET_RE.search(combined) and not is_explicit_arch_no):
            continue
        if _NON_PLAN_SHEET_RE.search(combined) and not _FLOOR_PLAN_EXPLICIT_RE.search(f"{sno} {ttl}"):
            continue
        if re.match(r"^A[-._]?[49][-._]?\d", sno, re.I):
            continue

        rname = _norm_room_name(grm.get("name") or grm.get("tag") or "")
        if not _is_clean_room_name(rname):
            continue
        bbox = grm.get("bbox")
        if not isinstance(bbox, Sequence) or len(bbox) < 4:
            continue
        bx0, by0, bx1, by1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
        if bx1 <= bx0 or by1 <= by0:
            continue
        w_px, h_px = _sheet_size_px(project_id, aligned_sid, mechx)
        p00 = _px_to_world_m(al, bx0 * w_px, by0 * h_px)
        p10 = _px_to_world_m(al, bx1 * w_px, by0 * h_px)
        p11 = _px_to_world_m(al, bx1 * w_px, by1 * h_px)
        p01 = _px_to_world_m(al, bx0 * w_px, by1 * h_px)
        poly_list = [[p00[0], p00[1]], [p10[0], p10[1]], [p11[0], p11[1]], [p01[0], p01[1]]]
        area_m2, perim_m = _polygon_area_and_perimeter(poly_list)
        bb = _polygon_bbox(poly_list)
        if area_m2 < 0.5 or (bb[2] - bb[0]) < 0.5 or (bb[3] - bb[1]) < 0.5:
            continue
        cx, cy = _polygon_centroid(poly_list)
        fl_idx = int(_num(al.get("floor_index"), 0))
        fl_name = str(al.get("floor_name") or levels_by_idx.get(fl_idx) or f"Level {fl_idx + 1}")
        graph_rooms.append({
            "id": f"graph_room_f{fl_idx}_{_safe_id(rname)[:28]}_{r_idx + 1}",
            "name": rname,
            "floor_index": fl_idx,
            "floor_name": fl_name,
            "source_sheet": aligned_sid,
            "area_m2": round(area_m2, 4),
            "perimeter_m": round(perim_m, 4),
            "x_m": round(cx, 4),
            "y_m": round(cy, 4),
            "polygon_m": poly_list,
            "finishes": [],
            "_priority": _sheet_room_priority(aligned_sid),
        })

    # 3. Existing bim["rooms"] (preserve named rooms and detail_finishes fields; keep generic rooms only as fallback)
    existing_named: list[dict[str, Any]] = []
    existing_generic: list[dict[str, Any]] = []
    for rm in bim.get("rooms") or []:
        if not isinstance(rm, Mapping):
            continue
        rname = _norm_room_name(rm.get("name") or "")
        poly = rm.get("polygon_m") or []
        if not rname or _is_wall_strip_pseudo_room(rname, poly):
            continue
        rm_copy = dict(rm)
        rm_copy["name"] = rname
        rm_copy["floor_index"] = int(_num(rm_copy.get("floor_index"), 0))
        if poly and len(poly) >= 3:
            area_m2, perim_m = _polygon_area_and_perimeter(poly)
            cx, cy = _polygon_centroid(poly)
            rm_copy.setdefault("area_m2", round(area_m2, 4))
            rm_copy.setdefault("perimeter_m", round(perim_m, 4))
            rm_copy["x_m"] = round(cx, 4)
            rm_copy["y_m"] = round(cy, 4)
        rm_copy.setdefault("finishes", [])
        if _is_generic_room_name(rname):
            rm_copy["_priority"] = 9
            existing_generic.append(rm_copy)
        else:
            rm_copy["_priority"] = 4
            existing_named.append(rm_copy)

    # 4. Merge & deduplicate same-floor rooms (annotations > primary A2 graph > A5 graph > other graph > existing named)
    all_named = sorted([*ann_rooms, *graph_rooms, *existing_named], key=lambda r: (int(r["floor_index"]), int(r.get("_priority", 5)), -float(r.get("area_m2") or 0.0)))
    dedup_rooms: list[dict[str, Any]] = []
    floors_with_named: set[int] = set()

    for rm in all_named:
        fl = int(rm["floor_index"])
        rlow = rm["name"].lower()
        poly = rm.get("polygon_m") or []
        rm_bb = _polygon_bbox(poly) if len(poly) >= 3 else None
        rx, ry = float(rm.get("x_m") or 0.0), float(rm.get("y_m") or 0.0)
        dup_of: dict[str, Any] | None = None
        for ex in dedup_rooms:
            if int(ex["floor_index"]) != fl:
                continue
            ex_poly = ex.get("polygon_m") or []
            ex_bb = _polygon_bbox(ex_poly) if len(ex_poly) >= 3 else None
            ex_x, ex_y = float(ex.get("x_m") or 0.0), float(ex.get("y_m") or 0.0)
            dist = math.hypot(rx - ex_x, ry - ex_y)
            if ex["name"].lower() == rlow:
                if dist <= 3.5 or (rm_bb and ex_bb and _bboxes_overlap_ratio(rm_bb, ex_bb) >= 0.4):
                    dup_of = ex
                    break
            elif rm_bb and ex_bb and _bboxes_overlap_ratio(rm_bb, ex_bb) >= 0.78 and dist <= 1.2:
                # Same physical box on two sheets with slightly different wording (e.g. "ART STUDIO" vs "RUANG ART STUDIO")
                if rlow in ex["name"].lower() or ex["name"].lower() in rlow:
                    dup_of = ex
                    break
        if dup_of is not None:
            # Merge any finishes or detail_finishes attributes from duplicate into kept room
            for k in ("assignment_id", "room_match", "floor_code", "ceiling_code", "skirting_code", "waterproofing_code"):
                if rm.get(k) and not dup_of.get(k):
                    dup_of[k] = rm[k]
            if rm.get("finishes"):
                seen_f = {(str(f.get("material_code") or "").upper(), str(f.get("category") or "").lower()) for f in dup_of.get("finishes") or []}
                for f in rm["finishes"]:
                    fk = (str(f.get("material_code") or "").upper(), str(f.get("category") or "").lower())
                    if fk not in seen_f:
                        dup_of.setdefault("finishes", []).append(dict(f))
                        seen_f.add(fk)
            continue
        dedup_rooms.append(rm)
        floors_with_named.add(fl)

    # Fallback: preserve existing generic rooms ONLY on floors lacking any named rooms
    for grm in existing_generic:
        if int(grm["floor_index"]) not in floors_with_named:
            dedup_rooms.append(grm)

    # 5. Cross-link rooms <-> finish zones on the same floor
    rooms_by_floor: dict[int, list[dict[str, Any]]] = {}
    for rm in dedup_rooms:
        poly = rm.get("polygon_m") or []
        if len(poly) >= 3:
            rm["_bbox"] = _polygon_bbox(poly)
        rooms_by_floor.setdefault(int(rm["floor_index"]), []).append(rm)

    for fl, fl_rooms in rooms_by_floor.items():
        fl_rooms.sort(key=lambda r: float(r.get("area_m2") or 1e9))
        fl_fzs = finish_zones_by_floor.get(fl) or []
        for fz in fl_fzs:
            fx, fy = float(fz["x_m"]), float(fz["y_m"])
            if not fz.get("room"):
                # Find smallest-area room containing finish zone centroid
                matched_rm: dict[str, Any] | None = None
                for rm in fl_rooms:
                    poly = rm.get("polygon_m") or []
                    bb = rm.get("_bbox")
                    if len(poly) >= 3 and bb and bb[0] <= fx <= bb[2] and bb[1] <= fy <= bb[3]:
                        if _point_in_polygon(fx, fy, poly):
                            matched_rm = rm
                            break
                if matched_rm is None:
                    best_d = 2.5
                    for rm in fl_rooms:
                        poly = rm.get("polygon_m") or []
                        d = _point_to_polygon_distance(fx, fy, poly) if len(poly) >= 3 else math.hypot(fx - float(rm.get("x_m") or 0.0), fy - float(rm.get("y_m") or 0.0))
                        if d < best_d:
                            best_d = d
                            matched_rm = rm
                if matched_rm is not None:
                    fz["room"] = matched_rm["name"]

        # Attach overlapping finish zones onto each room's finishes list
        for rm in fl_rooms:
            rx, ry = float(rm.get("x_m") or 0.0), float(rm.get("y_m") or 0.0)
            rpoly = rm.get("polygon_m") or []
            rbb = rm.get("_bbox")
            seen_f = {(str(f.get("material_code") or "").upper(), str(f.get("category") or "").lower()) for f in rm.get("finishes") or []}
            for fz in fl_fzs:
                fpoly = fz["polygon_m"]
                fbb = fz["_bbox"]
                fx, fy = float(fz["x_m"]), float(fz["y_m"])
                overlaps = False
                if fbb[0] <= rx <= fbb[2] and fbb[1] <= ry <= fbb[3] and _point_in_polygon(rx, ry, fpoly):
                    overlaps = True
                elif len(rpoly) >= 3 and rbb and rbb[0] <= fx <= rbb[2] and rbb[1] <= fy <= rbb[3] and _point_in_polygon(fx, fy, rpoly):
                    overlaps = True
                elif rbb and _bboxes_overlap_ratio(rbb, fbb) >= 0.35:
                    overlaps = True
                if overlaps:
                    fk = (str(fz["material_code"]).upper(), str(fz["category"]).lower())
                    if fk not in seen_f:
                        rm.setdefault("finishes", []).append({
                            "material_code": fz["material_code"],
                            "material_name": fz["material_name"],
                            "category": fz["category"],
                            "room": rm["name"],
                            "source_sheet": fz["source_sheet"],
                            **({"color_hex": fz["color_hex"]} if fz.get("color_hex") else {}),
                        })
                        seen_f.add(fk)

    # Strip internal scratch keys from persisted rooms
    clean_rooms: list[dict[str, Any]] = []
    for rm in dedup_rooms:
        clean_rooms.append({k: v for k, v in rm.items() if not str(k).startswith("_")})

    return clean_rooms, finish_zones_by_floor


def _enrich_walls_and_slabs_with_rooms_and_finishes(
    bim: Mapping[str, Any],
    rooms: Sequence[Mapping[str, Any]],
    finish_zones_by_floor: Mapping[int, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], bool]:
    """Spatially match every architectural wall (and slab) to same-floor rooms & finish zones.

    Preserves ``manual_edit=True`` user room/finish values and never alters element geometry
    or ``reviewed``/``manual_edit`` flags.
    """
    rooms_by_floor: dict[int, list[dict[str, Any]]] = {}
    for rm in rooms or []:
        if not isinstance(rm, Mapping):
            continue
        fl = int(_num(rm.get("floor_index"), 0))
        poly = rm.get("polygon_m") or []
        entry = {
            "name": _norm_room_name(rm.get("name") or ""),
            "polygon_m": poly,
            "bbox": _polygon_bbox(poly) if len(poly) >= 3 else None,
            "area_m2": float(rm.get("area_m2") or (1e6 if len(poly) < 3 else _polygon_area_and_perimeter(poly)[0])),
            "x_m": float(rm.get("x_m") or 0.0),
            "y_m": float(rm.get("y_m") or 0.0),
            "finishes": list(rm.get("finishes") or []),
            "is_generic": _is_generic_room_name(str(rm.get("name") or "")),
        }
        if entry["name"]:
            rooms_by_floor.setdefault(fl, []).append(entry)

    # Sort each floor's rooms: non-generic first, then smallest-area first (nested inner rooms win!)
    for fl_rooms in rooms_by_floor.values():
        fl_rooms.sort(key=lambda r: (1 if r["is_generic"] else 0, r["area_m2"]))

    fzs_by_floor: dict[int, list[dict[str, Any]]] = {}
    for fl, fz_list in (finish_zones_by_floor or {}).items():
        entries: list[dict[str, Any]] = []
        for fz in fz_list:
            if not isinstance(fz, Mapping):
                continue
            poly = fz.get("polygon_m") or []
            if len(poly) < 3:
                continue
            entries.append({
                "material_code": str(fz.get("material_code") or ""),
                "material_name": str(fz.get("material_name") or ""),
                "category": str(fz.get("category") or ""),
                "color_hex": str(fz.get("color_hex") or ""),
                "room": str(fz.get("room") or ""),
                "source_sheet": str(fz.get("source_sheet") or ""),
                "polygon_m": poly,
                "bbox": fz.get("_bbox") or _polygon_bbox(poly),
                "area_m2": float(fz.get("area_m2") or _polygon_area_and_perimeter(poly)[0]),
                "x_m": float(fz.get("x_m") or 0.0),
                "y_m": float(fz.get("y_m") or 0.0),
            })
        entries.sort(key=lambda z: z["area_m2"])
        fzs_by_floor[int(fl)] = entries

    def _find_room_at(px: float, py: float, fl_rooms: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        for rm in fl_rooms:
            bb = rm["bbox"]
            poly = rm["polygon_m"]
            if bb and len(poly) >= 3 and bb[0] <= px <= bb[2] and bb[1] <= py <= bb[3]:
                if _point_in_polygon(px, py, poly):
                    return rm
        return None

    def _find_nearest_room(px: float, py: float, fl_rooms: Sequence[Mapping[str, Any]], max_dist_m: float = 2.5) -> Mapping[str, Any] | None:
        best_rm: Mapping[str, Any] | None = None
        best_d = max_dist_m
        for rm in fl_rooms:
            poly = rm["polygon_m"]
            if len(poly) >= 3:
                bb = rm["bbox"]
                # Fast lower bound on distance to bbox
                dx_bb = max(bb[0] - px, 0.0, px - bb[2])
                dy_bb = max(bb[1] - py, 0.0, py - bb[3])
                if math.hypot(dx_bb, dy_bb) > best_d:
                    continue
                d = _point_to_polygon_distance(px, py, poly)
            else:
                d = math.hypot(px - rm["x_m"], py - rm["y_m"])
            if d <= best_d:
                best_d = d
                best_rm = rm
        return best_rm

    def _find_finish_at(px: float, py: float, fl_fzs: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        for fz in fl_fzs:
            bb = fz["bbox"]
            if bb[0] <= px <= bb[2] and bb[1] <= py <= bb[3]:
                if _point_in_polygon(px, py, fz["polygon_m"]):
                    return fz
        return None

    def _find_nearest_finish(px: float, py: float, fl_fzs: Sequence[Mapping[str, Any]], max_dist_m: float = 1.5) -> Mapping[str, Any] | None:
        best_fz: Mapping[str, Any] | None = None
        best_d = max_dist_m
        for fz in fl_fzs:
            bb = fz["bbox"]
            dx_bb = max(bb[0] - px, 0.0, px - bb[2])
            dy_bb = max(bb[1] - py, 0.0, py - bb[3])
            if math.hypot(dx_bb, dy_bb) > best_d:
                continue
            d = _point_to_polygon_distance(px, py, fz["polygon_m"])
            if d <= best_d:
                best_d = d
                best_fz = fz
        return best_fz

    def _make_finish_item(fz: Mapping[str, Any], room_override: str = "") -> dict[str, Any]:
        item: dict[str, Any] = {
            "material_code": str(fz.get("material_code") or ""),
            "material_name": str(fz.get("material_name") or ""),
            "category": str(fz.get("category") or ""),
            "room": str(room_override or fz.get("room") or ""),
            "source_sheet": str(fz.get("source_sheet") or ""),
        }
        if fz.get("color_hex"):
            item["color_hex"] = str(fz["color_hex"])
        return item

    def _dedup_finishes(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for it in items:
            if not isinstance(it, Mapping):
                continue
            key = (
                str(it.get("material_code") or "").strip().upper(),
                str(it.get("room") or "").strip().lower(),
                str(it.get("category") or "").strip().lower(),
            )
            if not key[0] and not str(it.get("material_name") or "").strip():
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(it))
        return out

    updated_elements: list[dict[str, Any]] = []
    changed = False

    for raw_el in bim.get("elements") or []:
        if not isinstance(raw_el, Mapping):
            continue
        el = dict(raw_el)
        kind = str(el.get("kind") or "")
        disc = str(el.get("discipline") or "")
        fl_idx = int(_num(el.get("floor_index"), 0))
        fl_rooms = rooms_by_floor.get(fl_idx) or []
        fl_fzs = fzs_by_floor.get(fl_idx) or []
        is_manual = bool(el.get("manual_edit"))

        if kind == "wall" and (fl_rooms or fl_fzs):
            x1, y1 = float(el.get("x1_m") or 0.0), float(el.get("y1_m") or 0.0)
            x2, y2 = float(el.get("x2_m") or 0.0), float(el.get("y2_m") or 0.0)
            mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
            dx, dy = x2 - x1, y2 - y1
            wlen = math.hypot(dx, dy)
            nx, ny = (-dy / wlen, dx / wlen) if wlen > 1e-4 else (0.0, 1.0)

            matched_rooms: list[str] = []
            matched_room_objs: list[Mapping[str, Any]] = []
            matched_finishes: list[dict[str, Any]] = list(el.get("room_finishes") or [])

            for sign in (1.0, -1.0):
                side_rm: Mapping[str, Any] | None = None
                for off in (0.45, 1.0):
                    sx = mx + sign * off * nx
                    sy = my + sign * off * ny
                    side_rm = _find_room_at(sx, sy, fl_rooms)
                    if side_rm is not None:
                        break
                if side_rm is not None:
                    rname = str(side_rm["name"])
                    if rname not in matched_rooms:
                        matched_rooms.append(rname)
                        matched_room_objs.append(side_rm)

                side_fz: Mapping[str, Any] | None = None
                for off in (0.45, 1.0):
                    sx = mx + sign * off * nx
                    sy = my + sign * off * ny
                    side_fz = _find_finish_at(sx, sy, fl_fzs)
                    if side_fz is not None:
                        break
                if side_fz is not None:
                    matched_finishes.append(
                        _make_finish_item(side_fz, str(side_rm["name"]) if side_rm is not None else "")
                    )

            # Midpoint & nearest-room fallback (<= 2.5m) when neither perpendicular sample landed inside a room
            if not matched_rooms and fl_rooms:
                mid_rm = _find_room_at(mx, my, fl_rooms) or _find_nearest_room(mx, my, fl_rooms, max_dist_m=2.5)
                if mid_rm is not None:
                    matched_rooms.append(str(mid_rm["name"]))
                    matched_room_objs.append(mid_rm)

            # Finish fallback: nearest finish zone within 1.5m or finishes linked to matched rooms
            if not matched_finishes:
                near_fz = _find_finish_at(mx, my, fl_fzs) or _find_nearest_finish(mx, my, fl_fzs, max_dist_m=1.5)
                if near_fz is not None:
                    matched_finishes.append(
                        _make_finish_item(near_fz, matched_rooms[0] if matched_rooms else "")
                    )
                else:
                    for rm_obj in matched_room_objs:
                        for rf in rm_obj.get("finishes") or []:
                            matched_finishes.append(_make_finish_item(rf, str(rm_obj["name"])))

            dedup_fin = _dedup_finishes(matched_finishes)

            # Merge existing room(s) when manually edited, or replace derived metadata on non-manual walls
            if is_manual:
                if matched_rooms and not el.get("adjacent_rooms"):
                    existing_r = _norm_room_name(el.get("room") or "")
                    el["adjacent_rooms"] = [existing_r, *[r for r in matched_rooms if r != existing_r]] if existing_r else matched_rooms
                    changed = True
                if matched_rooms and not el.get("room"):
                    el["room"] = matched_rooms[0]
                    changed = True
                if dedup_fin and not el.get("room_finishes"):
                    el["room_finishes"] = dedup_fin
                    changed = True
            else:
                if matched_rooms:
                    if el.get("adjacent_rooms") != matched_rooms:
                        el["adjacent_rooms"] = matched_rooms
                        changed = True
                    if el.get("room") != matched_rooms[0]:
                        el["room"] = matched_rooms[0]
                        changed = True
                if dedup_fin and el.get("room_finishes") != dedup_fin:
                    el["room_finishes"] = dedup_fin
                    changed = True

        elif kind == "slab" and disc == "architectural" and (fl_rooms or fl_fzs):
            spoly = el.get("polygon_m") or []
            if len(spoly) >= 3:
                sbb = _polygon_bbox(spoly)
                scx, scy = _polygon_centroid(spoly)
                sarea, _ = _polygon_area_and_perimeter(spoly)
                slab_finishes: list[dict[str, Any]] = list(el.get("room_finishes") or [])
                slab_rooms: list[str] = []

                for fz in fl_fzs:
                    fx, fy = float(fz["x_m"]), float(fz["y_m"])
                    if sbb[0] - 0.25 <= fx <= sbb[2] + 0.25 and sbb[1] - 0.25 <= fy <= sbb[3] + 0.25:
                        if _point_in_polygon(fx, fy, spoly, eps=0.25) or _bboxes_overlap_ratio(sbb, fz["bbox"]) >= 0.35:
                            slab_finishes.append(_make_finish_item(fz))

                # If this is a room-sized slab (e.g. canvas polygon), match its room; else attach floor's rooms if <= 1
                cen_rm = _find_room_at(scx, scy, fl_rooms)
                if cen_rm is not None and (el.get("source") == "canvas" or sarea <= max(25.0, cen_rm["area_m2"] * 1.5)):
                    slab_rooms.append(str(cen_rm["name"]))
                elif el.get("source") == "canvas":
                    near_rm = _find_nearest_room(scx, scy, fl_rooms, max_dist_m=2.5)
                    if near_rm is not None:
                        slab_rooms.append(str(near_rm["name"]))
                elif len(fl_rooms) == 1:
                    slab_rooms.append(str(fl_rooms[0]["name"]))

                dedup_slab_fin = _dedup_finishes(slab_finishes)
                if is_manual:
                    if slab_rooms and not el.get("room"):
                        el["room"] = slab_rooms[0]
                        changed = True
                    if slab_rooms and not el.get("adjacent_rooms"):
                        el["adjacent_rooms"] = slab_rooms
                        changed = True
                    if dedup_slab_fin and not el.get("room_finishes"):
                        el["room_finishes"] = dedup_slab_fin
                        changed = True
                else:
                    if slab_rooms:
                        if el.get("adjacent_rooms") != slab_rooms:
                            el["adjacent_rooms"] = slab_rooms
                            changed = True
                        if el.get("room") != slab_rooms[0]:
                            el["room"] = slab_rooms[0]
                            changed = True
                    if dedup_slab_fin and el.get("room_finishes") != dedup_slab_fin:
                        el["room_finishes"] = dedup_slab_fin
                        changed = True

        updated_elements.append(el)

    return updated_elements, changed


def _build_landscape_elements(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
    *,
    site_layout: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Synthesize architectural ground apron, lawns, roads, ramps, parking, curbs, drainage, court & trees."""
    return bim_site_infra.build_landscape_and_infra_elements(
        project_id,
        bim,
        target_sheets,
        layout=site_layout,
    )


def _enrich_bim_rooms_and_wall_metadata(
    project_id: str,
    bim: dict[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    target_sheets: Sequence[Mapping[str, Any]],
    rebar_condition_ids: set[str],
    rebar_codes: set[str],
) -> dict[str, Any]:
    """Extract clean rooms/finishes, enrich architectural walls & slabs, and persist to ``bim_model.json``."""
    clean_rooms, finish_zones_by_floor = _extract_rooms_and_finish_zones(
        project_id, bim, ann, mechx, target_sheets, rebar_condition_ids, rebar_codes
    )
    updated_elements, changed_els = _enrich_walls_and_slabs_with_rooms_and_finishes(
        bim, clean_rooms, finish_zones_by_floor
    )
    existing_rooms = bim.get("rooms") or []
    changed_rooms = bool(clean_rooms) and clean_rooms != existing_rooms
    if changed_els or changed_rooms:
        payload: dict[str, Any] = {}
        if changed_els:
            payload["elements"] = updated_elements
        if changed_rooms:
            payload["rooms"] = clean_rooms
        return bim_model.save_bim(
            project_id,
            payload,
            preserve_alignment_fields=True,
        )
    return bim


def _poly_bbox(poly: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [float(p[0]) for p in poly]
    ys = [float(p[1]) for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _rect_poly(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [
        [round(x0, 4), round(y0, 4)],
        [round(x1, 4), round(y0, 4)],
        [round(x1, 4), round(y1, 4)],
        [round(x0, 4), round(y1, 4)],
    ]


_VOID_ROOM_RE = re.compile(
    r"\b(void|atrium|double[\s_-]?height|basketball|sports?\s*court|court\s*void|lapangan\s*basket|open\s*to\s*below|skylight\s*opening|shaft)\b",
    re.IGNORECASE,
)
_STAIR_ROOM_RE = re.compile(
    r"\b(stair|stairwell|staircase|tangga|fire\s*stair|emergency\s*stair|main\s*stair)\b",
    re.IGNORECASE,
)
_EMERGENCY_STAIR_RE = re.compile(
    r"\b(?:tangga\s*darurat|emergency\s*stair|fire\s*stair|exit\s*stair)\b",
    re.IGNORECASE,
)
_OPENING_SHEET_TITLE_RE = re.compile(
    r"\b(kusen|pintu|jendela|door|window|opening|schedule)\b",
    re.IGNORECASE,
)
_SITE_CANTEEN_RE = re.compile(r"\b(kantin|canteen|cafeteria)\b", re.IGNORECASE)
_SITE_GUARDHOUSE_RE = re.compile(r"\b(pos\s*jaga|guard\s*house|guardhouse|security\s*post)\b", re.IGNORECASE)
_SITE_UTILITY_RE = re.compile(r"\b(utilitas|utility|pump\s*house|genset|substation)\b", re.IGNORECASE)
_SITE_FENCE_RE = re.compile(r"\b(pagar|fence|portal|gate\s*house)\b", re.IGNORECASE)


def _sheet_match_entries(
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Collect deduplicated `{sheet_no, sheet_title}` metadata from target sheets and alignments."""
    seen: set[tuple[str, str]] = set()
    entries: list[dict[str, str]] = []
    for src in (target_sheets or [], (bim.get("sheet_alignments") or {}).values() if isinstance(bim.get("sheet_alignments"), Mapping) else []):
        for item in src:
            if not isinstance(item, Mapping):
                continue
            sno = str(item.get("sheet_no") or "").strip().upper()
            stitle = str(item.get("sheet_title") or "").strip()
            key = (sno, stitle.lower())
            if (sno or stitle) and key not in seen:
                seen.add(key)
                entries.append({"sheet_no": sno, "sheet_title": stitle})
    return entries


def _subtract_rect_from_rect_polygon(
    slab_poly: Sequence[Sequence[float]],
    cut_box: tuple[float, float, float, float],
    edge_tol: float = 0.35,
) -> list[list[float]] | None:
    """Subtract a boundary-touching rectangular ``cut_box`` from a 4-vertex axis-aligned rectangle.

    Returns a clean CCW 6-vertex L-shaped polygon for a corner cutout, or an 8-vertex
    U-shaped polygon for a single-edge notch. Returns ``None`` if ``slab_poly`` is not a
    4-vertex axis-aligned rectangle (ensuring idempotency once notched) or if ``cut_box``
    does not overlap cleanly at 1 or 2 adjacent edges.
    """
    if len(slab_poly) != 4:
        return None
    sx0, sy0, sx1, sy1 = _poly_bbox(slab_poly)
    if (sx1 - sx0) < 0.5 or (sy1 - sy0) < 0.5:
        return None
    # Verify all 4 vertices are axis-aligned corners of the bounding rectangle
    for pt in slab_poly:
        px, py = float(pt[0]), float(pt[1])
        if min(abs(px - sx0), abs(px - sx1)) > 0.05 or min(abs(py - sy0), abs(py - sy1)) > 0.05:
            return None

    cx0, cy0, cx1, cy1 = (float(cut_box[0]), float(cut_box[1]), float(cut_box[2]), float(cut_box[3]))
    ox0, oy0 = max(sx0, cx0), max(sy0, cy0)
    ox1, oy1 = min(sx1, cx1), min(sy1, cy1)
    if (ox1 - ox0) < 0.3 or (oy1 - oy0) < 0.3:
        return None
    if (ox1 - ox0) >= (sx1 - sx0) - 0.3 and (oy1 - oy0) >= (sy1 - sy0) - 0.3:
        return None

    touch_x0 = cx0 <= sx0 + edge_tol
    touch_x1 = cx1 >= sx1 - edge_tol
    touch_y0 = cy0 <= sy0 + edge_tol
    touch_y1 = cy1 >= sy1 - edge_tol
    n_touch = int(touch_x0) + int(touch_x1) + int(touch_y0) + int(touch_y1)

    pts: list[list[float]] | None = None
    if n_touch == 2:
        if touch_x0 and touch_y0 and ox1 < sx1 - 0.2 and oy1 < sy1 - 0.2:
            # Corner (sx0, sy0): remove [sx0..ox1] x [sy0..oy1]
            pts = [[ox1, sy0], [sx1, sy0], [sx1, sy1], [sx0, sy1], [sx0, oy1], [ox1, oy1]]
        elif touch_x1 and touch_y0 and ox0 > sx0 + 0.2 and oy1 < sy1 - 0.2:
            # Corner (sx1, sy0): remove [ox0..sx1] x [sy0..oy1]
            pts = [[sx0, sy0], [ox0, sy0], [ox0, oy1], [sx1, oy1], [sx1, sy1], [sx0, sy1]]
        elif touch_x1 and touch_y1 and ox0 > sx0 + 0.2 and oy0 > sy0 + 0.2:
            # Corner (sx1, sy1): remove [ox0..sx1] x [oy0..sy1]
            pts = [[sx0, sy0], [sx1, sy0], [sx1, oy0], [ox0, oy0], [ox0, sy1], [sx0, sy1]]
        elif touch_x0 and touch_y1 and ox1 < sx1 - 0.2 and oy0 > sy0 + 0.2:
            # Corner (sx0, sy1): remove [sx0..ox1] x [oy0..sy1]
            pts = [[sx0, sy0], [sx1, sy0], [sx1, sy1], [ox1, sy1], [ox1, oy0], [sx0, oy0]]
    elif n_touch == 1:
        if touch_y0 and ox0 > sx0 + 0.2 and ox1 < sx1 - 0.2 and oy1 < sy1 - 0.2:
            pts = [[sx0, sy0], [ox0, sy0], [ox0, oy1], [ox1, oy1], [ox1, sy0], [sx1, sy0], [sx1, sy1], [sx0, sy1]]
        elif touch_x1 and oy0 > sy0 + 0.2 and oy1 < sy1 - 0.2 and ox0 > sx0 + 0.2:
            pts = [[sx0, sy0], [sx1, sy0], [sx1, oy0], [ox0, oy0], [ox0, oy1], [sx1, oy1], [sx1, sy1], [sx0, sy1]]
        elif touch_y1 and ox0 > sx0 + 0.2 and ox1 < sx1 - 0.2 and oy0 > sy0 + 0.2:
            pts = [[sx0, sy0], [sx1, sy0], [sx1, sy1], [ox1, sy1], [ox1, oy0], [ox0, oy0], [ox0, sy1], [sx0, sy1]]
        elif touch_x0 and oy0 > sy0 + 0.2 and oy1 < sy1 - 0.2 and ox1 < sx1 - 0.2:
            pts = [[sx0, sy0], [sx1, sy0], [sx1, sy1], [sx0, sy1], [sx0, oy1], [ox1, oy1], [ox1, oy0], [sx0, oy0]]

    if not pts:
        return None
    rounded = [[round(p[0], 4), round(p[1], 4)] for p in pts]
    area, _ = _polygon_area_and_perimeter(rounded)
    if area < 0.5:
        return None
    return rounded


def _apply_slab_void_cutouts(bim: Mapping[str, Any], elements: list[dict[str, Any]]) -> int:
    """Punch detected void/atrium/stairwell cutouts (`holes_m`) and corner/edge notches into upper slabs.

    Cutouts are driven strictly by explicit `bim["slab_voids"]`, detected rooms
    whose name/tag indicates a void, atrium, court, or stairwell, split-level lobby/stair
    zones, and (only when corroborated by a void/atrium/court room tag) genuine
    column-absence bays between consecutive floors. Never punches hardcoded bays on
    arbitrary buildings.
    """
    holes_by_floor: dict[int, list[list[list[float]]]] = {}
    split_cutouts_by_floor: dict[int, list[tuple[float, float, float, float]]] = {}

    def _add_candidate(fl_idx: int, poly: Sequence[Sequence[float]]) -> None:
        if len(poly) < 3:
            return
        pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in poly if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(pts) < 3:
            return
        area, _ = _polygon_area_and_perimeter(pts)
        if area < 0.5:
            return
        holes_by_floor.setdefault(int(fl_idx), []).append(pts)

    # 1. Explicit slab_voids declarations
    for sv in bim.get("slab_voids") or []:
        if not isinstance(sv, Mapping):
            continue
        poly = sv.get("polygon_m") or []
        if len(poly) >= 3:
            _add_candidate(int(_num(sv.get("floor_index"), 0)), poly)

    # 2. Detected void / atrium / court / stairwell rooms
    void_floors: set[int] = set()
    stair_room_entries: list[tuple[int, str, list[list[float]], tuple[float, float, float, float]]] = []
    for room in bim.get("rooms") or []:
        if not isinstance(room, Mapping):
            continue
        label = " ".join(
            str(room.get(k) or "")
            for k in ("name", "tag", "room", "type", "category")
        ).strip()
        is_void = bool(_VOID_ROOM_RE.search(label))
        is_stair = bool(_STAIR_ROOM_RE.search(label))
        if not is_void and not is_stair:
            continue
        r_fl = int(_num(room.get("floor_index"), 0))
        if is_void:
            void_floors.add(r_fl)
        poly = room.get("polygon_m") or []
        if len(poly) >= 3:
            pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in poly if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 3:
                _add_candidate(r_fl, pts)
                if is_stair:
                    stair_room_entries.append((r_fl, label, pts, _poly_bbox(pts)))

    # 2b. Split-level lobby + amphitheater/entry stair cutouts on upper floor (fl_upper)
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    lv_by_idx = {int(_num(lv.get("index"), 0)): lv for lv in ordered_levels}
    for pos in range(len(ordered_levels) - 1):
        lv_below = ordered_levels[pos]
        if not _is_partial_split_level(lv_below, ordered_levels):
            continue
        fl_below = int(_num(lv_below.get("index"), 0))
        fl_upper = int(_num(ordered_levels[pos + 1].get("index"), 0))
        matched_rooms = _rooms_for_partial_level(bim, lv_below)
        if not matched_rooms:
            continue
        r_boxes = [_poly_bbox(rm["polygon_m"]) for rm in matched_rooms if len(rm.get("polygon_m") or []) >= 3]
        if not r_boxes:
            continue
        rx0 = min(b[0] for b in r_boxes)
        ry0 = min(b[1] for b in r_boxes)
        rx1 = max(b[2] for b in r_boxes)
        ry1 = max(b[3] for b in r_boxes)
        adj_stairs: list[tuple[float, float, float, float]] = []
        for s_fl, s_lbl, _s_pts, sb in stair_room_entries:
            if s_fl not in (fl_below, fl_upper):
                continue
            sx0, sy0, sx1, sy1 = sb
            near_x = (sx0 <= rx1 + 1.0) and (sx1 >= rx0 - 1.0)
            near_y = (sy0 <= ry1 + 1.0) and (sy1 >= ry0 - 1.0)
            if (near_x and near_y) or ("amphi" in s_lbl.lower()) or ("lobby" in s_lbl.lower()):
                adj_stairs.append(sb)
        if adj_stairs:
            ux0 = min([rx0] + [b[0] for b in adj_stairs])
            uy0 = min([ry0] + [b[1] for b in adj_stairs])
            ux1 = max([rx1] + [b[2] for b in adj_stairs])
            uy1 = max([ry1] + [b[3] for b in adj_stairs])
            split_cutouts_by_floor.setdefault(fl_upper, []).append(
                (round(ux0, 4), round(uy0, 4), round(ux1, 4), round(uy1, 4))
            )

    # 2c. Ensure vertical core stairs also punch stairwell holes on arrival floors (fl_to)
    elev_by_idx = {int(_num(lv.get("index"), 0)): float(_num(lv.get("elevation_m"), 0.0)) for lv in ordered_levels}
    for el in elements:
        if el.get("kind") != "stair":
            continue
        fl_from = int(_num(el.get("floor_index"), 0))
        rise_m = float(_num(el.get("rise_m"), 0.0))
        if rise_m < 2.2:
            continue
        fl_to = el.get("to_floor_index")
        if fl_to is None:
            m_span = re.search(r"\(L(\d+)\s*[→\->]+\s*L(\d+)\)", str(el.get("name") or ""))
            if m_span:
                fl_to = int(m_span.group(2))
            elif fl_from in elev_by_idx:
                target_z = elev_by_idx[fl_from] + rise_m
                for lidx, lz in elev_by_idx.items():
                    if abs(lz - target_z) <= 0.25:
                        fl_to = lidx
                        break
        if fl_to is None:
            continue
        fl_to = int(fl_to)
        if fl_to in lv_by_idx and _is_partial_split_level(lv_by_idx[fl_to], ordered_levels):
            continue
        st_cx, st_cy = float(_num(el.get("x_m"), 0.0)), float(_num(el.get("y_m"), 0.0))
        best_poly = None
        best_d = 2.5
        for _s_fl, _s_lbl, s_pts, sb in stair_room_entries:
            d = math.hypot(0.5 * (sb[0] + sb[2]) - st_cx, 0.5 * (sb[1] + sb[3]) - st_cy)
            if d <= best_d:
                best_d = d
                best_poly = s_pts
        if best_poly is not None:
            _add_candidate(fl_to, best_poly)

    # 3. Column-absence bay detection only when corroborated by a detected void/atrium/court room
    if void_floors:
        cols_by_fl: dict[int, set[tuple[float, float]]] = {}
        for el in elements:
            if el.get("kind") == "column" and not el.get("site_structure"):
                fl = int(_num(el.get("floor_index"), 0))
                cols_by_fl.setdefault(fl, set()).add(
                    (round(float(el.get("x_m") or 0.0), 1), round(float(el.get("y_m") or 0.0), 1))
                )
        sorted_col_floors = sorted(cols_by_fl)
        for idx in range(len(sorted_col_floors) - 1):
            fl_below = sorted_col_floors[idx]
            fl_above = sorted_col_floors[idx + 1]
            if fl_above not in void_floors:
                continue
            missing_cols = cols_by_fl[fl_below] - cols_by_fl[fl_above]
            if len(missing_cols) >= 2:
                mxs = [pt[0] for pt in missing_cols]
                mys = [pt[1] for pt in missing_cols]
                if (max(mxs) - min(mxs)) >= 2.0 and (max(mys) - min(mys)) >= 2.0:
                    _add_candidate(
                        fl_above,
                        _rect_poly(min(mxs) + 0.35, min(mys) + 0.35, max(mxs) - 0.35, max(mys) - 0.35),
                    )

    if not holes_by_floor and not split_cutouts_by_floor:
        return 0

    xs_grid, ys_grid = _grid_coords(bim)
    grid_bounds = (xs_grid[0], ys_grid[0], xs_grid[-1], ys_grid[-1]) if (len(xs_grid) >= 2 and len(ys_grid) >= 2) else None

    def _hole_fits_inside(hole: list[list[float]], slab_poly: Sequence[Sequence[float]]) -> bool:
        sx0, sy0, sx1, sy1 = _poly_bbox(slab_poly)
        hx0, hy0, hx1, hy1 = _poly_bbox(hole)
        if not ((hx0 > sx0 + 0.05) and (hx1 < sx1 - 0.05) and (hy0 > sy0 + 0.05) and (hy1 < sy1 - 0.05)):
            return False
        if len(slab_poly) > 4:
            hcx, hcy = 0.5 * (hx0 + hx1), 0.5 * (hy0 + hy1)
            test_pts = [
                (hcx, hcy),
                (hx0 + 0.05, hy0 + 0.05),
                (hx1 - 0.05, hy0 + 0.05),
                (hx1 - 0.05, hy1 - 0.05),
                (hx0 + 0.05, hy1 - 0.05),
            ]
            if not all(_point_in_polygon(px, py, slab_poly) for px, py in test_pts):
                return False
        return True

    holes_added = 0
    for el in elements:
        if el.get("kind") != "slab" or el.get("manual_edit") or el.get("site_structure"):
            continue
        poly = list(el.get("polygon_m") or [])
        if len(poly) < 3:
            continue
        fl = int(_num(el.get("floor_index"), 0))
        split_cuts = split_cutouts_by_floor.get(fl) or []
        cand_holes = holes_by_floor.get(fl) or []
        if not split_cuts and not cand_holes:
            continue
        existing_holes = list(el.get("holes_m") or [])
        added_here = 0
        poly_changed = False

        # Apply split-level corner/edge cutouts first (notching rectangular slabs into L/U shapes)
        for cut_box in split_cuts:
            ux0, uy0, ux1, uy1 = cut_box
            sx0, sy0, sx1, sy1 = _poly_bbox(poly)
            # Extend exterior grid-aligned edges across architectural footprint overhangs (<=2.5 m)
            if grid_bounds is not None:
                gx0, gy0, gx1, gy1 = grid_bounds
                if abs(ux0 - gx0) <= 0.5 and sx0 < ux0 <= sx0 + 2.5:
                    ux0 = sx0
                if abs(ux1 - gx1) <= 0.5 and sx1 - 2.5 <= ux1 < sx1:
                    ux1 = sx1
                if abs(uy0 - gy0) <= 0.5 and sy0 < uy0 <= sy0 + 2.5:
                    uy0 = sy0
                if abs(uy1 - gy1) <= 0.5 and sy1 - 2.5 <= uy1 < sy1:
                    uy1 = sy1
            notched = _subtract_rect_from_rect_polygon(poly, (ux0, uy0, ux1, uy1))
            if notched is not None:
                poly = notched
                el["polygon_m"] = poly
                poly_changed = True
                added_here += 1
                # Drop any existing interior holes that now lie outside the notched polygon
                existing_holes = [eh for eh in existing_holes if _hole_fits_inside(eh, poly)]

        for h in cand_holes:
            if not _hole_fits_inside(h, poly):
                # Try boundary-touching corner/edge subtraction on 4-vertex rectangular slabs
                notched = _subtract_rect_from_rect_polygon(poly, _poly_bbox(h))
                if notched is not None:
                    poly = notched
                    el["polygon_m"] = poly
                    poly_changed = True
                    added_here += 1
                    existing_holes = [eh for eh in existing_holes if _hole_fits_inside(eh, poly)]
                continue
            hb = _poly_bbox(h)
            dup = False
            for eh in existing_holes:
                eb = _poly_bbox(eh)
                if all(abs(hb[i] - eb[i]) < 0.35 for i in range(4)):
                    dup = True
                    break
            if not dup:
                existing_holes.append(h)
                added_here += 1
        if added_here > 0 or poly_changed:
            gross_a, _ = _polygon_area_and_perimeter(poly)
            void_a = sum(_polygon_area_and_perimeter(h)[0] for h in existing_holes)
            el["holes_m"] = existing_holes
            el["gross_area_m2"] = round(gross_a, 4)
            el["void_area_m2"] = round(void_a, 4)
            el["net_area_m2"] = round(max(0.0, gross_a - void_a), 4)
            holes_added += added_here
    return holes_added


def _snap_annotations_and_a8_openings(
    project_id: str,
    bim: Mapping[str, Any],
    ann: Mapping[str, Any],
    mechx: Mapping[str, Any] | None,
    target_sheets: Sequence[Mapping[str, Any]],
    walls: list[dict[str, Any]],
    *,
    glazed_ledge_spans: Mapping[int, Sequence[tuple[str, float, float]]] | None = None,
) -> int:
    """Attach door/window openings from aligned plan/kusen sheets & `annotations.json` onto walls."""
    all_walls = [w for w in walls if not w.get("site_structure")]
    walls = [
        w for w in all_walls
        if not w.get("manual_edit")
        and float(_num(w.get("height_m"), 0.0)) >= 2.2
        and str(w.get("source") or "") != "auto_stair_screen"
    ]
    if not walls:
        return 0
    # Build aligned A2 reference maps dynamically (by floor_index and by numeric suffix, e.g. 001 -> A2-001)
    aligns = bim.get("sheet_alignments") if isinstance(bim.get("sheet_alignments"), Mapping) else {}
    a2_align_by_fl: dict[int, Mapping[str, Any]] = {}
    a2_align_by_seq: dict[str, tuple[Mapping[str, Any], int]] = {}
    opening_floors: set[int] = set()
    for _sid, al in aligns.items():
        if not isinstance(al, Mapping):
            continue
        sno = str(al.get("sheet_no") or "").strip().upper()
        stitle = str(al.get("sheet_title") or "").strip()
        fl = int(_num(al.get("floor_index"), 0))
        if sno.startswith("A2-") and str(al.get("method") or "").lower() != "sheet_origin":
            a2_align_by_fl[fl] = al
            m_seq = re.search(r"-(\d+)$", sno)
            if m_seq:
                a2_align_by_seq[m_seq.group(1)] = (al, fl)
        if sno.startswith("A8-") or _OPENING_SHEET_TITLE_RE.search(stitle):
            opening_floors.add(fl)

    sheet_no_by_key: dict[tuple[str, int], str] = {}
    for sh in target_sheets:
        sid = str(sh.get("sheet_id") or "")
        sno = str(sh.get("sheet_no") or "").strip().upper()
        stitle = str(sh.get("sheet_title") or "").strip()
        if sid and sno:
            sheet_no_by_key[page_tools.parse_key(sid)] = sno
        if sno.startswith("A8-") or _OPENING_SHEET_TITLE_RE.search(stitle):
            m_seq = re.search(r"-(\d+)$", sno)
            if m_seq and m_seq.group(1) in a2_align_by_seq:
                opening_floors.add(a2_align_by_seq[m_seq.group(1)][1])
            elif sh.get("floor_index") is not None:
                opening_floors.add(int(_num(sh.get("floor_index"), 0)))

    def _effective_align(sid: str) -> tuple[dict[str, Any], int]:
        al = _resolve_sheet_alignment(project_id, sid, bim, ann, mechx)
        sno = sheet_no_by_key.get(page_tools.parse_key(sid), str(al.get("sheet_no") or "").upper())
        fl_idx = int(_num(al.get("floor_index"), 0))
        if str(al.get("method") or "").lower() == "sheet_origin":
            m_seq = re.search(r"-(\d+)$", sno)
            if m_seq and (sno.startswith("A8-") or sno.startswith("A5-")) and m_seq.group(1) in a2_align_by_seq:
                ref_al, ref_fl = a2_align_by_seq[m_seq.group(1)]
                inherited = dict(ref_al)
                inherited["sheet_id"] = sid
                inherited["sheet_no"] = sno
                return inherited, ref_fl
            if fl_idx in a2_align_by_fl:
                inherited = dict(a2_align_by_fl[fl_idx])
                inherited["sheet_id"] = sid
                inherited["sheet_no"] = sno
                return inherited, fl_idx
        return al, fl_idx

    conds = {
        str(c.get("id")): c
        for c in (ann.get("conditions") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    cand_ops: list[dict[str, Any]] = []
    for sh in ann.get("shapes") or []:
        if not isinstance(sh, Mapping):
            continue
        sid = str(sh.get("sheet_id") or "")
        if not sid:
            continue
        cid = str(sh.get("condition_id") or "")
        cond = conds.get(cid, {})
        trade = str(cond.get("trade") or "").lower()
        name = str(cond.get("name") or "").lower()
        label = str(sh.get("label") or "").lower()
        blob = f"{trade} {name} {label}"
        is_door = bool(_DOOR_RE.search(blob))
        is_win = bool(_WINDOW_RE.search(blob))
        if not is_door and not is_win:
            continue
        pts = sh.get("verts_norm") or sh.get("points") or []
        if not isinstance(pts, list) or not pts:
            at = sh.get("at_norm")
            if isinstance(at, (list, tuple)) and len(at) >= 2:
                pts = [at]
        if not pts:
            continue
        al, fl_idx = _effective_align(sid)
        w_px, h_px = _sheet_size_px(project_id, sid, mechx)
        cx_n = sum(float(p[0]) for p in pts if len(p) >= 2) / len(pts)
        cy_n = sum(float(p[1]) for p in pts if len(p) >= 2) / len(pts)
        is_norm = 0.0 <= cx_n <= 1.05 and 0.0 <= cy_n <= 1.05
        wx, wy = _px_to_world_m(al, cx_n * w_px if is_norm else cx_n, cy_n * h_px if is_norm else cy_n)
        kind = "window" if (is_win and not is_door) else "door"
        cand_ops.append({
            "kind": kind,
            "x_m": wx,
            "y_m": wy,
            "width_m": 1.2 if kind == "window" else 0.9,
            "height_m": 1.2 if kind == "window" else 2.1,
            "sill_m": 0.9 if kind == "window" else 0.0,
            "tag": str(sh.get("label") or cond.get("tag") or ("W" if kind == "window" else "D")).strip().upper()[:8] or ("W" if kind == "window" else "D"),
            "floor_index": fl_idx,
            "source_sheet": sid,
        })

    xs_grid, ys_grid = _grid_coords(bim)
    before_total = sum(len(w.get("openings") or []) for w in walls)
    if cand_ops:
        _snap_openings_to_walls(walls, cand_ops)

    # Fallback & bay-aware exterior classroom openings for floors with an aligned/discovered opening (A8-*) sheet
    if opening_floors and len(xs_grid) >= 2 and len(ys_grid) >= 2:
        gx_min, gx_max = xs_grid[0], xs_grid[-1]
        gy_min, gy_max = ys_grid[0], ys_grid[-1]

        # Resolve level bounds for upper habitable floors (strictly above lowest full story, below top MEP/roof)
        ordered_levels = sorted(
            (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
            key=lambda lv: int(_num(lv.get("index"), 0)),
        )
        full_story_indices = [
            int(_num(lv.get("index"), 0))
            for lv in ordered_levels
            if not _is_partial_split_level(lv, ordered_levels)
            and not re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
        ]
        min_full_fl = min(full_story_indices) if full_story_indices else -1
        roof_indices = [
            int(_num(lv.get("index"), 0))
            for lv in ordered_levels
            if re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
        ]
        roof_fl = min(roof_indices) if roof_indices else ((max(full_story_indices) + 1) if full_story_indices else 999)

        # Auto-detect lowered exterior planter / sun-hood ledges when caller didn't pass glazed_ledge_spans
        eff_ledge_spans: dict[int, list[tuple[str, float, float]]] = {}
        if glazed_ledge_spans is not None:
            for k_fl, spans in glazed_ledge_spans.items():
                eff_ledge_spans[int(k_fl)] = [(str(f), float(a), float(b)) for f, a, b in spans]
        else:
            for lw in all_walls:
                if float(_num(lw.get("height_m"), 0.0)) > 1.35:
                    continue
                lfl = int(_num(lw.get("floor_index"), 0))
                lx1, ly1 = float(_num(lw.get("x1_m"), 0.0)), float(_num(lw.get("y1_m"), 0.0))
                lx2, ly2 = float(_num(lw.get("x2_m"), 0.0)), float(_num(lw.get("y2_m"), 0.0))
                lmx, lmy = 0.5 * (lx1 + lx2), 0.5 * (ly1 + ly2)
                if abs(ly2 - ly1) <= 0.20 and abs(lx2 - lx1) >= 0.30:
                    if (gy_min - 1.80) <= lmy <= (gy_min - 0.35):
                        eff_ledge_spans.setdefault(lfl, []).append(("north", min(lx1, lx2), max(lx1, lx2)))
                    elif (gy_max + 0.35) <= lmy <= (gy_max + 1.80):
                        eff_ledge_spans.setdefault(lfl, []).append(("south", min(lx1, lx2), max(lx1, lx2)))
                elif abs(lx2 - lx1) <= 0.20 and abs(ly2 - ly1) >= 0.30:
                    if (gx_min - 1.80) <= lmx <= (gx_min - 0.35):
                        eff_ledge_spans.setdefault(lfl, []).append(("west", min(ly1, ly2), max(ly1, ly2)))
                    elif (gx_max + 0.35) <= lmx <= (gx_max + 1.80):
                        eff_ledge_spans.setdefault(lfl, []).append(("east", min(ly1, ly2), max(ly1, ly2)))

        # Build ~4.0 m sub-bay intervals from structural grid lines
        def _subdivide_grid_bays(coords: Sequence[float]) -> list[tuple[float, float]]:
            bays: list[tuple[float, float]] = []
            for i in range(len(coords) - 1):
                g0, g1 = float(coords[i]), float(coords[i + 1])
                span = g1 - g0
                if span >= 7.0:
                    n_sub = max(2, int(round(span / 4.0)))
                    step = span / n_sub
                    for s in range(n_sub):
                        bays.append((g0 + s * step, g0 + (s + 1) * step))
                elif span >= 2.4:
                    bays.append((g0, g1))
            return bays

        x_bays = _subdivide_grid_bays(xs_grid)
        y_bays = _subdivide_grid_bays(ys_grid)

        _NON_GLAZED_ROOM_RE = re.compile(r"\b(?:taman\s+dalam|lobby|shaft)\b", re.I)
        excl_rooms_by_fl: dict[int, list[tuple[float, float, float, float]]] = {}
        shared_stair_boxes: list[tuple[float, float, float, float]] = []
        for rm in bim.get("rooms") or []:
            if not isinstance(rm, Mapping):
                continue
            label = " ".join(
                str(rm.get(k) or "") for k in ("name", "tag", "room", "type", "category")
            ).strip()
            is_stair_rm = bool(_STAIR_ROOM_RE.search(label))
            is_excl = is_stair_rm or bool(_VOID_ROOM_RE.search(label)) or bool(_NON_GLAZED_ROOM_RE.search(label))
            if not is_excl:
                continue
            poly = rm.get("polygon_m") or []
            if len(poly) < 3:
                continue
            box = _poly_bbox(poly)
            if (box[2] - box[0]) < 0.8 or (box[3] - box[1]) < 0.8:
                continue
            r_fl = int(_num(rm.get("floor_index"), 0))
            excl_rooms_by_fl.setdefault(r_fl, []).append(box)
            if is_stair_rm and min_full_fl < r_fl < roof_fl - 1:
                shared_stair_boxes.append(box)

        wall_floors = sorted({int(_num(w.get("floor_index"), 0)) for w in walls})
        for fl_idx in wall_floors:
            if fl_idx not in opening_floors:
                continue
            fl_walls = [w for w in walls if int(_num(w.get("floor_index"), 0)) == fl_idx]
            if not fl_walls:
                continue

            # Bay-aware classroom windows on glazed exterior walls behind cantilevered planter/sun-hood ledges
            fl_ledges = eff_ledge_spans.get(fl_idx) or []
            if fl_ledges and min_full_fl < fl_idx < (roof_fl - 1):
                fl_excl = list(excl_rooms_by_fl.get(fl_idx) or []) + shared_stair_boxes
                face_win_counter: dict[str, int] = {}
                for w in fl_walls:
                    if float(_num(w.get("height_m"), 0.0)) < 2.5:
                        continue
                    x1, y1 = float(_num(w.get("x1_m"), 0.0)), float(_num(w.get("y1_m"), 0.0))
                    x2, y2 = float(_num(w.get("x2_m"), 0.0)), float(_num(w.get("y2_m"), 0.0))
                    wlen = math.hypot(x2 - x1, y2 - y1)
                    if wlen < 2.4:
                        continue
                    xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                    face = ""
                    axis = ""
                    coord = 0.0
                    w_lo = 0.0
                    w_hi = 0.0
                    is_rev = False
                    if abs(y2 - y1) <= 0.25 and abs(ym - gy_min) <= 0.60:
                        face, axis, coord, w_lo, w_hi, is_rev = "north", "x", ym, min(x1, x2), max(x1, x2), (x2 < x1)
                    elif abs(y2 - y1) <= 0.25 and abs(ym - gy_max) <= 0.60:
                        face, axis, coord, w_lo, w_hi, is_rev = "south", "x", ym, min(x1, x2), max(x1, x2), (x2 < x1)
                    elif abs(x2 - x1) <= 0.25 and abs(xm - gx_min) <= 0.60:
                        face, axis, coord, w_lo, w_hi, is_rev = "west", "y", xm, min(y1, y2), max(y1, y2), (y2 < y1)
                    elif abs(x2 - x1) <= 0.25 and abs(xm - gx_max) <= 0.60:
                        face, axis, coord, w_lo, w_hi, is_rev = "east", "y", xm, min(y1, y2), max(y1, y2), (y2 < y1)
                    if not face:
                        continue
                    face_ledges = [(l0, l1) for f, l0, l1 in fl_ledges if f == face]
                    if not face_ledges:
                        continue

                    bays = x_bays if axis == "x" else y_bays
                    ops = list(w.get("openings") or [])
                    added_to_wall = False
                    for b0, b1 in bays:
                        u0 = max(w_lo, b0)
                        u1 = min(w_hi, b1)
                        if (u1 - u0) < 2.4:
                            continue
                        uc = 0.5 * (u0 + u1)
                        # Must be covered by a cantilevered planter/sun-hood ledge on this face
                        covered_by_ledge = any(
                            (l0 - 0.35) <= uc <= (l1 + 0.35)
                            and (min(u1, l1) - max(u0, l0)) >= 1.0
                            for l0, l1 in face_ledges
                        )
                        if not covered_by_ledge:
                            continue
                        # Must not lie inside an excluded non-glazed room (stair, void, lobby, shaft, taman dalam)
                        in_excl = False
                        for rx0, ry0, rx1, ry1 in fl_excl:
                            if axis == "x":
                                if (ry0 - 0.65) <= coord <= (ry1 + 0.65) and (rx0 - 0.15) <= uc <= (rx1 + 0.15):
                                    in_excl = True
                                    break
                            else:
                                if (rx0 - 0.65) <= coord <= (rx1 + 0.65) and (ry0 - 0.15) <= uc <= (ry1 + 0.15):
                                    in_excl = True
                                    break
                        if in_excl:
                            continue

                        win_w = round(min(2.4, max(1.4, (u1 - u0) * 0.58)), 2)
                        along_center = (w_hi - uc) if is_rev else (uc - w_lo)
                        off = round(max(0.15, min(wlen - win_w - 0.15, along_center - 0.5 * win_w)), 4)
                        new_mid = off + 0.5 * win_w
                        if any(
                            abs((float(op.get("offset_m") or 0.0) + 0.5 * float(op.get("width_m") or 0.0)) - new_mid)
                            < max(0.55, 0.45 * (float(op.get("width_m") or 0.0) + win_w))
                            for op in ops
                        ):
                            continue
                        k = face_win_counter.get(face, 0) + 1
                        face_win_counter[face] = k
                        ops.append(bim_model.normalize_opening({
                            "id": f"op_win_bay_fl{fl_idx}_{face}_{k}",
                            "kind": "window",
                            "offset_m": off,
                            "width_m": win_w,
                            "height_m": 1.5,
                            "sill_m": 0.9,
                            "tag": f"W{k}",
                        }))
                        added_to_wall = True
                    if added_to_wall:
                        ops.sort(key=lambda o: (o["offset_m"], o["id"]))
                        w["openings"] = ops

            win_count = sum(1 for w in fl_walls for op in (w.get("openings") or []) if op.get("kind") == "window")
            door_count = sum(1 for w in fl_walls for op in (w.get("openings") or []) if op.get("kind") == "door")
            if door_count == 0:
                best_w = max(
                    fl_walls,
                    key=lambda w: math.hypot(float(w["x2_m"]) - float(w["x1_m"]), float(w["y2_m"]) - float(w["y1_m"])),
                )
                wlen = math.hypot(float(best_w["x2_m"]) - float(best_w["x1_m"]), float(best_w["y2_m"]) - float(best_w["y1_m"]))
                if wlen >= 1.5:
                    ops = list(best_w.get("openings") or [])
                    ops.append(bim_model.normalize_opening({
                        "id": f"op_auto_d_{fl_idx}",
                        "kind": "door",
                        "offset_m": round(max(0.2, 0.5 * (wlen - 0.9)), 4),
                        "width_m": 0.9,
                        "height_m": 2.1,
                        "sill_m": 0.0,
                        "tag": "D",
                    }))
                    best_w["openings"] = ops
            if win_count < 4 and not fl_ledges:
                ext_wins = 0
                for w in fl_walls:
                    if ext_wins >= 10:
                        break
                    x1, y1, x2, y2 = float(w["x1_m"]), float(w["y1_m"]), float(w["x2_m"]), float(w["y2_m"])
                    wlen = math.hypot(x2 - x1, y2 - y1)
                    if wlen < 3.2 or abs(y2 - y1) > 0.35:
                        continue
                    my = 0.5 * (y1 + y2)
                    if abs(my - gy_max) > 1.8 and abs(my - gy_min) > 1.8:
                        continue
                    ops = list(w.get("openings") or [])
                    if any(op.get("kind") == "window" for op in ops):
                        continue
                    win_w = round(min(2.4, max(1.2, wlen * 0.45)), 2)
                    off = round(max(0.3, 0.5 * (wlen - win_w)), 4)
                    if any(abs(float(op.get("offset_m") or 0.0) - off) < 1.2 for op in ops):
                        continue
                    ext_wins += 1
                    ops.append(bim_model.normalize_opening({
                        "id": f"op_win_fl{fl_idx}_{ext_wins}",
                        "kind": "window",
                        "offset_m": off,
                        "width_m": win_w,
                        "height_m": 1.4,
                        "sill_m": 0.9,
                        "tag": f"W{ext_wins}",
                    }))
                    w["openings"] = ops

    after_total = sum(len(w.get("openings") or []) for w in walls)
    return max(0, after_total - before_total)


def _build_stair_elements(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build 3D single-flight & multi-flight dog-leg staircases (`kind="stair"`) from detected stair rooms."""
    stair_rooms: list[dict[str, Any]] = []
    for room in bim.get("rooms") or []:
        if not isinstance(room, Mapping):
            continue
        label = " ".join(
            str(room.get(k) or "")
            for k in ("name", "tag", "room", "type", "category")
        ).strip()
        if not _STAIR_ROOM_RE.search(label):
            continue
        poly = room.get("polygon_m") or []
        if len(poly) < 3:
            continue
        x0, y0, x1, y1 = _poly_bbox(poly)
        dx, dy = x1 - x0, y1 - y0
        if min(dx, dy) < 0.9 or max(dx, dy) < 1.4:
            continue
        stair_rooms.append({
            "name": str(room.get("name") or room.get("room") or "Stair").strip(),
            "tag": str(room.get("tag") or "").strip().upper(),
            "floor_index": int(_num(room.get("floor_index"), 0)),
            "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "cx": 0.5 * (x0 + x1), "cy": 0.5 * (y0 + y1),
            "source_sheet": str(room.get("source_sheet") or "").strip(),
        })
    if not stair_rooms:
        return []

    levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    ordered_indices = [int(_num(lv.get("index"), 0)) for lv in levels]
    lv_by_idx = {int(_num(lv.get("index"), 0)): lv for lv in levels}
    elev_by_idx = {int(_num(lv.get("index"), 0)): float(_num(lv.get("elevation_m"), 0.0)) for lv in levels}
    full_story_indices = [
        idx
        for idx in ordered_indices
        if not _is_partial_split_level(lv_by_idx[idx], levels)
        and not re.search(r"\b(?:roof|atap|dak)\b", str(lv_by_idx[idx].get("name") or ""), re.I)
    ]
    xs_grid, ys_grid = _grid_coords(bim)
    grid_mid_x = 0.5 * (xs_grid[0] + xs_grid[-1]) if len(xs_grid) >= 2 else None
    grid_mid_y = 0.5 * (ys_grid[0] + ys_grid[-1]) if len(ys_grid) >= 2 else None

    # Group stair rooms on different floors into vertical cores by horizontal centroid proximity
    cores: list[list[dict[str, Any]]] = []
    for sr in stair_rooms:
        matched_core = None
        sr_amphi = "amphi" in sr["name"].lower()
        for core in cores:
            ref = core[0]
            if sr_amphi != ("amphi" in ref["name"].lower()):
                continue
            if math.hypot(sr["cx"] - ref["cx"], sr["cy"] - ref["cy"]) <= 2.5:
                matched_core = core
                break
        if matched_core is None:
            cores.append([sr])
        else:
            matched_core.append(sr)

    out: list[dict[str, Any]] = []
    for core_i, core in enumerate(cores, 1):
        ref = core[0]
        x0 = min(r["x0"] for r in core)
        y0 = min(r["y0"] for r in core)
        x1 = max(r["x1"] for r in core)
        y1 = max(r["y1"] for r in core)
        tag = ref["tag"] or f"ST-{core_i}"
        label = ref["name"] or f"Stair {tag}"
        s_sheet = ref["source_sheet"]
        core_floors = sorted({r["floor_index"] for r in core})
        lbl_low = label.lower()
        is_amphi = "amphi" in lbl_low

        spans: list[tuple[int, int]] = []
        if len(core_floors) == 1:
            fl_room = core_floors[0]
            fl_below = None
            if fl_room in ordered_indices:
                pos = ordered_indices.index(fl_room)
                if pos > 0:
                    fl_below = ordered_indices[pos - 1]
            rise_below = (
                round(elev_by_idx[fl_room] - elev_by_idx[fl_below], 4)
                if (fl_below is not None and fl_room in elev_by_idx and fl_below in elev_by_idx)
                else 0.0
            )
            if (
                fl_below is not None
                and 0.45 <= rise_below < 2.2
                and (
                    is_amphi
                    or "lobby" in lbl_low
                    or _is_partial_split_level(lv_by_idx[fl_below], levels)
                )
            ):
                spans.append((fl_below, fl_room))
            elif fl_room in full_story_indices:
                fpos = full_story_indices.index(fl_room)
                if fpos + 1 < len(full_story_indices):
                    spans.append((fl_room, full_story_indices[fpos + 1]))
            elif fl_room in ordered_indices:
                pos = ordered_indices.index(fl_room)
                if pos + 1 < len(ordered_indices):
                    spans.append((fl_room, ordered_indices[pos + 1]))
        elif len(core_floors) >= 2:
            core_full = [f for f in core_floors if f in full_story_indices]
            if core_full:
                lo_pos = full_story_indices.index(min(core_full))
                hi_pos = full_story_indices.index(max(core_full))
                if lo_pos > 0:
                    spans.append((full_story_indices[lo_pos - 1], full_story_indices[lo_pos]))
                for i in range(lo_pos, hi_pos):
                    spans.append((full_story_indices[i], full_story_indices[i + 1]))
                if hi_pos + 1 < len(full_story_indices):
                    above_fl = full_story_indices[hi_pos + 1]
                    top_fl = full_story_indices[hi_pos]
                    if (
                        ordered_indices
                        and above_fl < ordered_indices[-1]
                        and (elev_by_idx.get(above_fl, 0.0) - elev_by_idx.get(top_fl, 0.0)) >= 2.2
                    ):
                        spans.append((top_fl, above_fl))
            else:
                for idx in range(len(core_floors) - 1):
                    spans.append((core_floors[idx], core_floors[idx + 1]))

        raw_w = x1 - x0
        raw_h = y1 - y0
        aspect = max(raw_w, raw_h) / max(0.1, min(raw_w, raw_h))
        cx = round(0.5 * (x0 + x1), 4)
        cy = round(0.5 * (y0 + y1), 4)

        for fl_from, fl_to in spans:
            if fl_from not in elev_by_idx or fl_to not in elev_by_idx:
                continue
            rise_total = round(elev_by_idx[fl_to] - elev_by_idx[fl_from], 4)
            if rise_total < 0.45:
                continue

            use_single_flight = (
                (rise_total < 2.2)
                or (aspect >= 2.0)
                or (min(raw_w, raw_h) < 2.1)
                or is_amphi
            )

            if use_single_flight:
                risers = max(3, int(round(rise_total / 0.18)))
                riser_m = round(rise_total / risers, 4)
                if is_amphi or (raw_w >= 4.0 and raw_h < raw_w):
                    # Wide amphitheater / split-level stair: flight runs along Y (short axis)
                    fl_w = round(max(1.2, raw_w - 0.30), 3)
                    run_len = round(max(0.6, raw_h), 4)
                    tread_m = round(run_len / risers, 4)
                    lower_rooms = _rooms_for_partial_level(bim, lv_by_idx[fl_from]) if fl_from in lv_by_idx else []
                    y_start, y_end = y0, y1
                    if lower_rooms:
                        l_cys = [
                            0.5 * (_poly_bbox(rm["polygon_m"])[1] + _poly_bbox(rm["polygon_m"])[3])
                            for rm in lower_rooms
                            if len(rm.get("polygon_m") or []) >= 3
                        ]
                        if l_cys:
                            mean_ly = sum(l_cys) / len(l_cys)
                            if mean_ly > cy:
                                y_start, y_end = y1, y0
                    flights = [{
                        "x1_m": cx, "y1_m": round(y_start, 4), "z1_m": 0.0,
                        "x2_m": cx, "y2_m": round(y_end, 4), "z2_m": rise_total,
                        "width_m": fl_w, "risers": risers, "tread_m": tread_m, "riser_m": riser_m,
                    }]
                elif raw_w > raw_h:
                    # Narrow straight stair running along X (long axis)
                    fl_w = round(max(0.85, raw_h - 0.10), 3)
                    run_len = round(max(0.6, raw_w), 4)
                    tread_m = round(run_len / risers, 4)
                    if grid_mid_x is None or cx <= grid_mid_x:
                        x_start, x_end = x0, x1
                    else:
                        x_start, x_end = x1, x0
                    flights = [{
                        "x1_m": round(x_start, 4), "y1_m": cy, "z1_m": 0.0,
                        "x2_m": round(x_end, 4), "y2_m": cy, "z2_m": rise_total,
                        "width_m": fl_w, "risers": risers, "tread_m": tread_m, "riser_m": riser_m,
                    }]
                else:
                    # Narrow straight stair running along Y (long axis)
                    fl_w = round(max(0.85, raw_w - 0.10), 3)
                    run_len = round(max(0.6, raw_h), 4)
                    tread_m = round(run_len / risers, 4)
                    if grid_mid_y is None or cy <= grid_mid_y:
                        y_start, y_end = y0, y1
                    else:
                        y_start, y_end = y1, y0
                    flights = [{
                        "x1_m": cx, "y1_m": round(y_start, 4), "z1_m": 0.0,
                        "x2_m": cx, "y2_m": round(y_end, 4), "z2_m": rise_total,
                        "width_m": fl_w, "risers": risers, "tread_m": tread_m, "riser_m": riser_m,
                    }]
                st_el = bim_model.normalize_element({
                    "id": f"bim_stair_{_safe_id(tag)}_{core_i}_fl{fl_from}",
                    "kind": "stair",
                    "discipline": "architectural",
                    "name": f"{label} (L{fl_from}→L{fl_to})",
                    "tag": tag,
                    "floor_index": fl_from,
                    "x_m": cx,
                    "y_m": cy,
                    "z_offset_m": 0.0,
                    "rotation_deg": 0.0,
                    "width_m": fl_w,
                    "run_m": run_len,
                    "rise_m": rise_total,
                    "risers": risers,
                    "tread_m": tread_m,
                    "riser_m": riser_m,
                    "waist_thickness_m": 0.15,
                    "landing_depth_m": 0.5,
                    "material": "Reinforced Concrete",
                    "flights": flights,
                    "landings": [],
                    "source": "auto_stair",
                    "source_sheet": s_sheet,
                    "manual_edit": False,
                    "reviewed": False,
                })
                st_el["to_floor_index"] = fl_to
                out.append(st_el)
                continue

            # Dog-leg two-flight staircase
            bay_w = max(2.2, raw_w)
            fl_w = round(min(1.5, max(0.95, (bay_w - 0.5) * 0.5)), 3)
            cx1 = round(x0 + 0.2 + fl_w * 0.5, 4)
            cx2 = round(x1 - 0.2 - fl_w * 0.5, 4)
            landing_d = round(min(1.4, max(1.0, fl_w)), 3)
            y_start = round(y1 - 0.35, 4)
            y_land = round(y0 + 0.25 + landing_d, 4)
            run_len = round(max(1.8, abs(y_start - y_land)), 4)

            half_rise = round(rise_total * 0.5, 4)
            total_risers = max(12, int(round(rise_total / 0.18)))
            r1 = total_risers // 2
            r2 = total_risers - r1
            tread_m = round(run_len / max(1, max(r1, r2) - 1), 4)
            riser_m = round(rise_total / total_risers, 4)
            landing_poly = _rect_poly(x0 + 0.15, y0 + 0.25, x1 - 0.15, y_land)

            st_el = bim_model.normalize_element({
                "id": f"bim_stair_{_safe_id(tag)}_{core_i}_fl{fl_from}",
                "kind": "stair",
                "discipline": "architectural",
                "name": f"{label} (L{fl_from}→L{fl_to})",
                "tag": tag,
                "floor_index": fl_from,
                "x_m": cx,
                "y_m": cy,
                "z_offset_m": 0.0,
                "rotation_deg": 0.0,
                "width_m": fl_w,
                "run_m": run_len,
                "rise_m": rise_total,
                "risers": total_risers,
                "tread_m": tread_m,
                "riser_m": riser_m,
                "waist_thickness_m": 0.15,
                "landing_depth_m": landing_d,
                "material": "Reinforced Concrete",
                "flights": [
                    {
                        "x1_m": cx1, "y1_m": y_start, "z1_m": 0.0,
                        "x2_m": cx1, "y2_m": y_land, "z2_m": half_rise,
                        "width_m": fl_w, "risers": r1, "tread_m": tread_m, "riser_m": round(half_rise / r1, 4),
                    },
                    {
                        "x1_m": cx2, "y1_m": y_land, "z1_m": half_rise,
                        "x2_m": cx2, "y2_m": y_start, "z2_m": rise_total,
                        "width_m": fl_w, "risers": r2, "tread_m": tread_m, "riser_m": round((rise_total - half_rise) / r2, 4),
                    },
                ],
                "landings": [
                    {"polygon_m": landing_poly, "z_m": half_rise, "thickness_m": 0.15},
                ],
                "source": "auto_stair",
                "source_sheet": s_sheet,
                "manual_edit": False,
                "reviewed": False,
            })
            st_el["to_floor_index"] = fl_to
            out.append(st_el)
    return out


def _remove_false_walls_inside_stairs(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Remove false pdf_vector/cad_vector step-line walls lying interior to stair flight footprints."""
    elev_by_idx = {
        int(_num(lv.get("index"), 0)): float(_num(lv.get("elevation_m"), 0.0))
        for lv in (bim.get("levels") or [])
        if isinstance(lv, Mapping)
    }
    flight_zones: list[tuple[set[int], float, float, float, float, str]] = []
    for el in elements:
        if el.get("kind") != "stair":
            continue
        fl_from = int(_num(el.get("floor_index"), 0))
        fl_to = el.get("to_floor_index")
        if fl_to is None:
            m_span = re.search(r"\(L(\d+)\s*[→\->]+\s*L(\d+)\)", str(el.get("name") or ""))
            if m_span:
                fl_to = int(m_span.group(2))
            elif fl_from in elev_by_idx:
                target_z = elev_by_idx[fl_from] + float(_num(el.get("rise_m"), 0.0))
                for lidx, lz in elev_by_idx.items():
                    if abs(lz - target_z) <= 0.25:
                        fl_to = lidx
                        break
        connected_floors = {fl_from}
        if fl_to is not None:
            connected_floors.add(int(fl_to))
        for fl in el.get("flights") or []:
            if not isinstance(fl, Mapping):
                continue
            x1 = float(_num(fl.get("x1_m"), 0.0))
            y1 = float(_num(fl.get("y1_m"), 0.0))
            x2 = float(_num(fl.get("x2_m"), 0.0))
            y2 = float(_num(fl.get("y2_m"), 0.0))
            w = float(_num(fl.get("width_m"), _num(el.get("width_m"), 1.2)))
            dx, dy = abs(x2 - x1), abs(y2 - y1)
            if max(dx, dy) < 0.2:
                continue
            if dy >= dx:
                fx0, fx1 = min(x1, x2) - 0.5 * w, max(x1, x2) + 0.5 * w
                fy0, fy1 = min(y1, y2), max(y1, y2)
                run_axis = "y"
            else:
                fx0, fx1 = min(x1, x2), max(x1, x2)
                fy0, fy1 = min(y1, y2) - 0.5 * w, max(y1, y2) + 0.5 * w
                run_axis = "x"
            flight_zones.append((connected_floors, fx0, fy0, fx1, fy1, run_axis))

    if not flight_zones:
        return 0

    # Also identify stair room interiors and their primary flight axis on each floor
    # so false horizontal/vertical landing-edge walls perpendicular to the flights are removed
    # while preserving central spine walls (parallel to flights) and perimeter stairwell walls.
    stair_room_zones: list[tuple[int, float, float, float, float, str]] = []
    for room in bim.get("rooms") or []:
        if not isinstance(room, Mapping):
            continue
        label = " ".join(
            str(room.get(k) or "")
            for k in ("name", "tag", "room", "type", "category")
        ).strip()
        if not _STAIR_ROOM_RE.search(label):
            continue
        poly = room.get("polygon_m") or []
        if len(poly) < 3:
            continue
        rx0, ry0, rx1, ry1 = _poly_bbox(poly)
        if (rx1 - rx0) < 0.9 or (ry1 - ry0) < 0.9:
            continue
        r_fl = int(_num(room.get("floor_index"), 0))
        y_cnt = 0
        x_cnt = 0
        for floors, fx0, fy0, fx1, fy1, run_axis in flight_zones:
            if r_fl not in floors:
                continue
            if rx0 - 0.5 <= fx1 and fx0 <= rx1 + 0.5 and ry0 - 0.5 <= fy1 and fy0 <= ry1 + 0.5:
                if run_axis == "y":
                    y_cnt += 1
                else:
                    x_cnt += 1
        if y_cnt == 0 and x_cnt == 0:
            continue
        primary_axis = "y" if y_cnt >= x_cnt else "x"
        stair_room_zones.append((r_fl, rx0, ry0, rx1, ry1, primary_axis))

    removed = 0
    kept: list[dict[str, Any]] = []
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            kept.append(el)
            continue
        w_fl = int(_num(el.get("floor_index"), 0))
        wx1, wy1 = float(_num(el.get("x1_m"), 0.0)), float(_num(el.get("y1_m"), 0.0))
        wx2, wy2 = float(_num(el.get("x2_m"), 0.0)), float(_num(el.get("y2_m"), 0.0))
        is_false = False
        for floors, fx0, fy0, fx1, fy1, run_axis in flight_zones:
            if w_fl not in floors:
                continue
            if not (
                fx0 - 0.25 <= wx1 <= fx1 + 0.25
                and fy0 - 0.25 <= wy1 <= fy1 + 0.25
                and fx0 - 0.25 <= wx2 <= fx1 + 0.25
                and fy0 - 0.25 <= wy2 <= fy1 + 0.25
            ):
                continue
            if run_axis == "y":
                # Perpendicular to Y-run => horizontal step line, interior by >= 0.10 m
                if abs(wy2 - wy1) <= 0.15 and abs(wx2 - wx1) >= 0.30:
                    wcy = 0.5 * (wy1 + wy2)
                    if (fy0 + 0.10) <= wcy <= (fy1 - 0.10):
                        is_false = True
                        break
            else:
                # Perpendicular to X-run => vertical step line, interior by >= 0.10 m
                if abs(wx2 - wx1) <= 0.15 and abs(wy2 - wy1) >= 0.30:
                    wcx = 0.5 * (wx1 + wx2)
                    if (fx0 + 0.10) <= wcx <= (fx1 - 0.10):
                        is_false = True
                        break
        if not is_false and stair_room_zones:
            wcx = 0.5 * (wx1 + wx2)
            wcy = 0.5 * (wy1 + wy2)
            for r_fl, rx0, ry0, rx1, ry1, primary_axis in stair_room_zones:
                if w_fl != r_fl:
                    continue
                if primary_axis == "y":
                    if (
                        abs(wy2 - wy1) <= 0.15
                        and abs(wx2 - wx1) >= 0.30
                        and (ry0 + 0.35) <= wcy <= (ry1 - 0.35)
                        and (rx0 + 0.15) <= wcx <= (rx1 - 0.15)
                        and (rx0 - 0.10) <= min(wx1, wx2)
                        and max(wx1, wx2) <= (rx1 + 0.10)
                    ):
                        is_false = True
                        break
                else:
                    if (
                        abs(wx2 - wx1) <= 0.15
                        and abs(wy2 - wy1) >= 0.30
                        and (rx0 + 0.35) <= wcx <= (rx1 - 0.35)
                        and (ry0 + 0.15) <= wcy <= (ry1 - 0.15)
                        and (ry0 - 0.10) <= min(wy1, wy2)
                        and max(wy1, wy2) <= (ry1 + 0.10)
                    ):
                        is_false = True
                        break
        if is_false:
            removed += 1
        else:
            kept.append(el)
    if removed > 0:
        elements[:] = kept
    return removed


def _refine_exterior_stairwell_screens(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Replace fragmented/diagonal/oversized exterior walls on upper emergency staircases with louver fins (SF.01)."""
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    full_story_indices = [
        int(_num(lv.get("index"), 0))
        for lv in ordered_levels
        if not _is_partial_split_level(lv, ordered_levels)
        and not re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
    ]
    if len(full_story_indices) <= 2:
        return 0
    min_full = min(full_story_indices)
    max_full = max(full_story_indices)
    target_floors = {fl for fl in full_story_indices if min_full < fl < max_full}
    if not target_floors:
        return 0

    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0
    gx_min, gx_max = xs_grid[0], xs_grid[-1]
    gy_min, gy_max = ys_grid[0], ys_grid[-1]

    to_remove_ids: set[int] = set()
    to_add: list[dict[str, Any]] = []
    processed_edges: set[tuple[int, str]] = set()
    changed = 0

    for room in bim.get("rooms") or []:
        if not isinstance(room, Mapping):
            continue
        label = " ".join(
            str(room.get(k) or "")
            for k in ("name", "tag", "room", "type", "category")
        ).strip()
        if not _EMERGENCY_STAIR_RE.search(label):
            continue
        fl = int(_num(room.get("floor_index"), 0))
        if fl not in target_floors:
            continue
        poly = room.get("polygon_m") or []
        if len(poly) < 3:
            continue
        rx0, ry0, rx1, ry1 = _poly_bbox(poly)
        if (rx1 - rx0) < 0.9 or (ry1 - ry0) < 0.9:
            continue

        touched_edges: list[str] = []
        if abs(rx1 - gx_max) <= 0.60:
            touched_edges.append("east")
        if abs(rx0 - gx_min) <= 0.60:
            touched_edges.append("west")
        if abs(ry0 - gy_min) <= 0.60:
            touched_edges.append("north")
        if abs(ry1 - gy_max) <= 0.60:
            touched_edges.append("south")
        if not touched_edges:
            continue

        _elev_m, raw_fl_h = bim_model.level_elevation_and_height(bim, fl)
        fl_h = round(float(raw_fl_h or 3.5), 4)
        source_sheet = str(room.get("source_sheet") or "").strip()

        for edge in touched_edges:
            if (fl, edge) in processed_edges:
                continue
            processed_edges.add((fl, edge))

            cands: list[tuple[int, dict[str, Any]]] = []
            existing_fins: list[tuple[int, dict[str, Any]]] = []
            id_prefix = f"auto_screen_{edge}_fl{fl}_"

            for idx_el, el in enumerate(elements):
                if idx_el in to_remove_ids:
                    continue
                if el.get("kind") != "wall" or el.get("manual_edit") or el.get("site_structure"):
                    continue
                if int(_num(el.get("floor_index"), 0)) != fl:
                    continue
                src = str(el.get("source") or "")
                if src == "auto_stair_screen" and str(el.get("id") or "").startswith(id_prefix):
                    existing_fins.append((idx_el, el))
                    continue
                if src not in ("pdf_vector", "cad_vector"):
                    continue
                x1 = float(_num(el.get("x1_m"), 0.0))
                y1 = float(_num(el.get("y1_m"), 0.0))
                x2 = float(_num(el.get("x2_m"), 0.0))
                y2 = float(_num(el.get("y2_m"), 0.0))
                if edge == "east":
                    in_band = (
                        (gx_max - 0.35) <= x1 <= (gx_max + 1.20)
                        and (gx_max - 0.35) <= x2 <= (gx_max + 1.20)
                        and (ry0 - 1.0) <= y1 <= (ry1 + 0.25)
                        and (ry0 - 1.0) <= y2 <= (ry1 + 0.25)
                    )
                elif edge == "west":
                    in_band = (
                        (gx_min - 1.20) <= x1 <= (gx_min + 0.35)
                        and (gx_min - 1.20) <= x2 <= (gx_min + 0.35)
                        and (ry0 - 1.0) <= y1 <= (ry1 + 0.25)
                        and (ry0 - 1.0) <= y2 <= (ry1 + 0.25)
                    )
                elif edge == "north":
                    in_band = (
                        (gy_min - 1.20) <= y1 <= (gy_min + 0.35)
                        and (gy_min - 1.20) <= y2 <= (gy_min + 0.35)
                        and (rx0 - 0.25) <= x1 <= (rx1 + 0.25)
                        and (rx0 - 0.25) <= x2 <= (rx1 + 0.25)
                    )
                else:  # south
                    in_band = (
                        (gy_max - 0.35) <= y1 <= (gy_max + 1.20)
                        and (gy_max - 0.35) <= y2 <= (gy_max + 1.20)
                        and (rx0 - 0.25) <= x1 <= (rx1 + 0.25)
                        and (rx0 - 0.25) <= x2 <= (rx1 + 0.25)
                    )
                if in_band:
                    cands.append((idx_el, el))

            has_diagonal = any(
                abs(float(_num(w.get("x2_m"), 0.0)) - float(_num(w.get("x1_m"), 0.0))) > 0.15
                and abs(float(_num(w.get("y2_m"), 0.0)) - float(_num(w.get("y1_m"), 0.0))) > 0.15
                for _i, w in cands
            )
            has_fragmented = len(cands) >= 2
            has_oversized = any(
                float(_num(w.get("thickness_m"), 0.15)) >= 0.24
                for _i, w in cands
            )
            triggered = has_diagonal or has_fragmented or has_oversized
            if not triggered and not existing_fins:
                continue

            expected_fins: list[dict[str, Any]] = []
            fin_idx = 0
            if edge in ("east", "west"):
                edge_x = gx_max if edge == "east" else gx_min
                y_pos = ry0 + 0.30
                y_end = ry1 - 0.30
                while y_pos <= y_end + 1e-6:
                    if not any(abs(y_pos - gy) < 0.30 for gy in ys_grid):
                        fin_idx += 1
                        expected_fins.append(bim_model.normalize_element({
                            "id": f"auto_screen_{edge}_fl{fl}_{fin_idx}",
                            "kind": "wall",
                            "discipline": "architectural",
                            "name": f"Stair Louver Screen SF.01 ({edge.title()}) #{fin_idx}",
                            "tag": "SF.01",
                            "floor_index": fl,
                            "x1_m": round(edge_x - 0.06, 4),
                            "y1_m": round(y_pos, 4),
                            "x2_m": round(edge_x + 0.06, 4),
                            "y2_m": round(y_pos, 4),
                            "thickness_m": 0.05,
                            "height_m": fl_h,
                            "z_offset_m": 0.0,
                            "material": "Steel Louver Screen (SF.01)",
                            "openings": [],
                            "source": "auto_stair_screen",
                            "source_sheet": source_sheet,
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                    y_pos += 0.25
            else:
                edge_y = gy_min if edge == "north" else gy_max
                x_pos = rx0 + 0.30
                x_end = rx1 - 0.30
                while x_pos <= x_end + 1e-6:
                    if not any(abs(x_pos - gx) < 0.30 for gx in xs_grid):
                        fin_idx += 1
                        expected_fins.append(bim_model.normalize_element({
                            "id": f"auto_screen_{edge}_fl{fl}_{fin_idx}",
                            "kind": "wall",
                            "discipline": "architectural",
                            "name": f"Stair Louver Screen SF.01 ({edge.title()}) #{fin_idx}",
                            "tag": "SF.01",
                            "floor_index": fl,
                            "x1_m": round(x_pos, 4),
                            "y1_m": round(edge_y - 0.06, 4),
                            "x2_m": round(x_pos, 4),
                            "y2_m": round(edge_y + 0.06, 4),
                            "thickness_m": 0.05,
                            "height_m": fl_h,
                            "z_offset_m": 0.0,
                            "material": "Steel Louver Screen (SF.01)",
                            "openings": [],
                            "source": "auto_stair_screen",
                            "source_sheet": source_sheet,
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                    x_pos += 0.25

            def _fin_sig(e: Mapping[str, Any]) -> tuple[Any, ...]:
                return (
                    str(e.get("id") or ""),
                    round(float(_num(e.get("x1_m"), 0.0)), 4),
                    round(float(_num(e.get("y1_m"), 0.0)), 4),
                    round(float(_num(e.get("x2_m"), 0.0)), 4),
                    round(float(_num(e.get("y2_m"), 0.0)), 4),
                    round(float(_num(e.get("height_m"), 0.0)), 4),
                )

            existing_sigs = [_fin_sig(e) for _i, e in existing_fins]
            expected_sigs = [_fin_sig(e) for e in expected_fins]
            if not cands and existing_sigs == expected_sigs:
                continue

            for idx_el, _w in cands:
                to_remove_ids.add(idx_el)
            for idx_el, _w in existing_fins:
                to_remove_ids.add(idx_el)
            to_add.extend(expected_fins)
            changed += len(cands) + len(expected_fins)

    if changed > 0:
        elements[:] = [el for idx_el, el in enumerate(elements) if idx_el not in to_remove_ids]
        elements.extend(to_add)
    return changed


def _lower_exterior_balcony_parapets(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Lower full-height cantilevered exterior balcony/planter walls (outside interior door walls) to 1.10 m parapets."""
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    full_story_indices = [
        int(_num(lv.get("index"), 0))
        for lv in ordered_levels
        if not _is_partial_split_level(lv, ordered_levels)
        and not re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
    ]
    if len(full_story_indices) <= 1:
        return 0
    min_full = min(full_story_indices)
    roof_indices = [
        int(_num(lv.get("index"), 0))
        for lv in ordered_levels
        if re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
    ]
    roof_floor_min = min(roof_indices) if roof_indices else None

    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0
    gx_min, gx_max = xs_grid[0], xs_grid[-1]
    gy_min, gy_max = ys_grid[0], ys_grid[-1]

    door_walls_by_fl: dict[int, list[dict[str, Any]]] = {}
    for w in elements:
        if w.get("kind") != "wall" or w.get("site_structure"):
            continue
        ops = w.get("openings") or []
        if any(isinstance(op, Mapping) and str(op.get("kind") or "").lower() == "door" for op in ops):
            door_walls_by_fl.setdefault(int(_num(w.get("floor_index"), 0)), []).append(w)

    changed = 0
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
            or el.get("openings")
        ):
            continue
        if float(_num(el.get("height_m"), 0.0)) <= 1.35:
            continue
        fl = int(_num(el.get("floor_index"), 0))
        if fl <= min_full or (roof_floor_min is not None and fl >= roof_floor_min):
            continue
        fl_door_walls = door_walls_by_fl.get(fl)
        if not fl_door_walls:
            continue

        x1 = float(_num(el.get("x1_m"), 0.0))
        y1 = float(_num(el.get("y1_m"), 0.0))
        x2 = float(_num(el.get("x2_m"), 0.0))
        y2 = float(_num(el.get("y2_m"), 0.0))

        side = ""
        run_lo = 0.0
        run_hi = 0.0
        xm = 0.5 * (x1 + x2)
        ym = 0.5 * (y1 + y2)
        if abs(x2 - x1) <= 0.15 and abs(y2 - y1) >= 0.30:
            run_lo, run_hi = min(y1, y2), max(y1, y2)
            if xm > gx_max + 0.20:
                side = "east"
            elif xm < gx_min - 0.20:
                side = "west"
        elif abs(y2 - y1) <= 0.15 and abs(x2 - x1) >= 0.30:
            run_lo, run_hi = min(x1, x2), max(x1, x2)
            if ym > gy_max + 0.20:
                side = "south"
            elif ym < gy_min - 0.20:
                side = "north"
        if not side:
            continue

        run_len = run_hi - run_lo
        matched_interior_door = False
        for iw in fl_door_walls:
            if iw is el:
                continue
            ix1 = float(_num(iw.get("x1_m"), 0.0))
            iy1 = float(_num(iw.get("y1_m"), 0.0))
            ix2 = float(_num(iw.get("x2_m"), 0.0))
            iy2 = float(_num(iw.get("y2_m"), 0.0))
            if side in ("east", "west"):
                if abs(ix2 - ix1) > 0.15:
                    continue
                ixm = 0.5 * (ix1 + ix2)
                inward_dist = (xm - ixm) if side == "east" else (ixm - xm)
                if not (0.40 <= inward_dist <= 1.80):
                    continue
                ov = min(run_hi, max(iy1, iy2)) - max(run_lo, min(iy1, iy2))
                if ov >= 0.50 * run_len:
                    matched_interior_door = True
                    break
            else:
                if abs(iy2 - iy1) > 0.15:
                    continue
                iym = 0.5 * (iy1 + iy2)
                inward_dist = (ym - iym) if side == "south" else (iym - ym)
                if not (0.40 <= inward_dist <= 1.80):
                    continue
                ov = min(run_hi, max(ix1, ix2)) - max(run_lo, min(ix1, ix2))
                if ov >= 0.50 * run_len:
                    matched_interior_door = True
                    break

        if matched_interior_door:
            el["height_m"] = 1.10
            el["tag"] = "WP"
            el["material"] = "Balcony / Planter Parapet"
            changed += 1

    return changed


def _find_rhythmic_exterior_fin_ids(
    walls: Sequence[Mapping[str, Any]],
    gx0: float,
    gx1: float,
    gy0: float,
    gy1: float,
) -> set[str]:
    """Identify IDs of rhythmic architectural exterior fin arrays (>= 3 parallel short walls outside the grid)."""
    # Group by (floor_index, face) -> list of (wall_id, axis_pos, span_lo, span_hi)
    groups: dict[tuple[int, str], list[tuple[str, float, float, float]]] = {}
    for w in walls:
        if w.get("kind") != "wall" or w.get("site_structure"):
            continue
        wid = str(w.get("id") or "")
        if not wid:
            continue
        x1 = float(_num(w.get("x1_m"), 0.0))
        y1 = float(_num(w.get("y1_m"), 0.0))
        x2 = float(_num(w.get("x2_m"), 0.0))
        y2 = float(_num(w.get("y2_m"), 0.0))
        wlen = math.hypot(x2 - x1, y2 - y1)
        if not (0.15 <= wlen <= 1.65):
            continue
        xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        fl = int(_num(w.get("floor_index"), 0))
        if dx <= 0.15 and dy >= 0.15:
            if ym < gy0:
                groups.setdefault((fl, "north"), []).append((wid, xm, min(y1, y2), max(y1, y2)))
            elif ym > gy1:
                groups.setdefault((fl, "south"), []).append((wid, xm, min(y1, y2), max(y1, y2)))
        elif dy <= 0.15 and dx >= 0.15:
            if xm < gx0:
                groups.setdefault((fl, "west"), []).append((wid, ym, min(x1, x2), max(x1, x2)))
            elif xm > gx1:
                groups.setdefault((fl, "east"), []).append((wid, ym, min(x1, x2), max(x1, x2)))

    fin_ids: set[str] = set()
    for items in groups.values():
        if len(items) < 3:
            continue
        n = len(items)
        adj: list[list[int]] = [[] for _ in range(n)]
        for i in range(n):
            _, pi, loi, hii = items[i]
            for j in range(i + 1, n):
                _, pj, loj, hij = items[j]
                gap = abs(pi - pj)
                if 0.25 <= gap <= 0.90 and abs(loi - loj) <= 0.15 and abs(hii - hij) <= 0.15:
                    adj[i].append(j)
                    adj[j].append(i)
        visited = [False] * n
        for i in range(n):
            if visited[i]:
                continue
            comp: list[int] = []
            stack = [i]
            visited[i] = True
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nb in adj[cur]:
                    if not visited[nb]:
                        visited[nb] = True
                        stack.append(nb)
            if len(comp) >= 3:
                for idx in comp:
                    fin_ids.add(items[idx][0])
    return fin_ids


def _expanded_stair_room_bboxes(
    bim: Mapping[str, Any],
    gx0: float,
    gx1: float,
    gy0: float,
    gy1: float,
    target_floors: set[int] | None = None,
) -> list[tuple[int, float, float, float, float]]:
    """Return expanded stair room bboxes ``(floor_index, x0, y0, x1, y1)`` (0.60 m lateral, 2.0 m outward)."""
    boxes: list[tuple[int, float, float, float, float]] = []
    for rm in bim.get("rooms") or []:
        if not isinstance(rm, Mapping):
            continue
        label = " ".join(
            str(rm.get(k) or "") for k in ("name", "tag", "room", "type", "category")
        ).strip()
        if not _STAIR_ROOM_RE.search(label):
            continue
        poly = rm.get("polygon_m") or []
        if len(poly) < 3:
            continue
        rx0, ry0, rx1, ry1 = _poly_bbox(poly)
        if (rx1 - rx0) < 0.8 or (ry1 - ry0) < 0.8:
            continue
        r_fl = int(_num(rm.get("floor_index"), 0))
        if target_floors is not None and r_fl not in target_floors:
            continue
        ex0 = rx0 - (2.0 if abs(rx0 - gx0) <= 1.2 else 0.60)
        ex1 = rx1 + (2.0 if abs(rx1 - gx1) <= 1.2 else 0.60)
        ey0 = ry0 - (2.0 if abs(ry0 - gy0) <= 1.2 else 0.60)
        ey1 = ry1 + (2.0 if abs(ry1 - gy1) <= 1.2 else 0.60)
        boxes.append((r_fl, ex0, ey0, ex1, ey1))
    return boxes


def _lower_cantilevered_planter_and_sunhood_walls(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> tuple[int, dict[int, list[tuple[str, float, float]]]]:
    """Lower cantilevered exterior planter/sun-hood ledges & side returns on upper habitable floors to 0.65 m."""
    glazed_ledge_spans: dict[int, list[tuple[str, float, float]]] = {}
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    full_story_indices = [
        int(_num(lv.get("index"), 0))
        for lv in ordered_levels
        if not _is_partial_split_level(lv, ordered_levels)
        and not re.search(r"\b(?:roof|atap|dak)\b", str(lv.get("name") or ""), re.I)
    ]
    if len(full_story_indices) <= 2:
        return 0, glazed_ledge_spans
    min_full = min(full_story_indices)
    max_full = max(full_story_indices)
    target_floors = {fl for fl in full_story_indices if min_full < fl < max_full}
    if not target_floors:
        return 0, glazed_ledge_spans

    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0, glazed_ledge_spans
    gx0, gx1 = xs_grid[0], xs_grid[-1]
    gy0, gy1 = ys_grid[0], ys_grid[-1]

    # Collect stair room bboxes across target floors (vertical stair shafts span all upper floors even if untagged on one)
    stair_boxes = _expanded_stair_room_bboxes(bim, gx0, gx1, gy0, gy1, target_floors=target_floors)

    def _in_stair_shaft(x: float, y: float) -> bool:
        return any(sx0 <= x <= sx1 and sy0 <= y <= sy1 for _fl, sx0, sy0, sx1, sy1 in stair_boxes)

    fin_ids = _find_rhythmic_exterior_fin_ids(elements, gx0, gx1, gy0, gy1)

    # Full-height backing walls per target floor
    backing_walls_by_fl: dict[int, list[dict[str, Any]]] = {}
    for w in elements:
        if w.get("kind") != "wall" or w.get("site_structure"):
            continue
        wfl = int(_num(w.get("floor_index"), 0))
        if wfl not in target_floors:
            continue
        if float(_num(w.get("height_m"), 0.0)) >= 2.0:
            backing_walls_by_fl.setdefault(wfl, []).append(w)

    changed = 0

    # Pass 1: Parallel cantilevered ledge walls (0.35-1.80 m outside grid envelope, backed by parallel full-height wall)
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            continue
        fl = int(_num(el.get("floor_index"), 0))
        if fl not in target_floors:
            continue
        if str(el.get("id") or "") in fin_ids:
            continue
        x1 = float(_num(el.get("x1_m"), 0.0))
        y1 = float(_num(el.get("y1_m"), 0.0))
        x2 = float(_num(el.get("x2_m"), 0.0))
        y2 = float(_num(el.get("y2_m"), 0.0))
        xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        dx, dy = abs(x2 - x1), abs(y2 - y1)

        face = ""
        run_lo = 0.0
        run_hi = 0.0
        if dy <= 0.20 and dx >= 0.30:
            if (gy0 - 1.80) <= ym <= (gy0 - 0.35):
                face, run_lo, run_hi = "north", min(x1, x2), max(x1, x2)
            elif (gy1 + 0.35) <= ym <= (gy1 + 1.80):
                face, run_lo, run_hi = "south", min(x1, x2), max(x1, x2)
        elif dx <= 0.20 and dy >= 0.30:
            if (gx0 - 1.80) <= xm <= (gx0 - 0.35):
                face, run_lo, run_hi = "west", min(y1, y2), max(y1, y2)
            elif (gx1 + 0.35) <= xm <= (gx1 + 1.80):
                face, run_lo, run_hi = "east", min(y1, y2), max(y1, y2)
        if not face:
            continue
        if _in_stair_shaft(xm, ym):
            continue

        run_len = run_hi - run_lo
        ov_intervals: list[tuple[float, float]] = []
        for bw in backing_walls_by_fl.get(fl, ()):
            if bw is el:
                continue
            bx1 = float(_num(bw.get("x1_m"), 0.0))
            by1 = float(_num(bw.get("y1_m"), 0.0))
            bx2 = float(_num(bw.get("x2_m"), 0.0))
            by2 = float(_num(bw.get("y2_m"), 0.0))
            if face in ("north", "south"):
                if abs(by2 - by1) > 0.20:
                    continue
                bym = 0.5 * (by1 + by2)
                inward = (bym - ym) if face == "north" else (ym - bym)
                if not (0.40 <= inward <= 1.80):
                    continue
                lo, hi = max(run_lo, min(bx1, bx2)), min(run_hi, max(bx1, bx2))
                if hi > lo:
                    ov_intervals.append((lo, hi))
            else:
                if abs(bx2 - bx1) > 0.20:
                    continue
                bxm = 0.5 * (bx1 + bx2)
                inward = (bxm - xm) if face == "west" else (xm - bxm)
                if not (0.40 <= inward <= 1.80):
                    continue
                lo, hi = max(run_lo, min(by1, by2)), min(run_hi, max(by1, by2))
                if hi > lo:
                    ov_intervals.append((lo, hi))
        if not ov_intervals:
            continue
        ov_intervals.sort()
        covered = 0.0
        cur_lo, cur_hi = ov_intervals[0]
        for lo, hi in ov_intervals[1:]:
            if lo <= cur_hi:
                cur_hi = max(cur_hi, hi)
            else:
                covered += cur_hi - cur_lo
                cur_lo, cur_hi = lo, hi
        covered += cur_hi - cur_lo
        if covered < 0.35 * run_len:
            continue

        glazed_ledge_spans.setdefault(fl, []).append((face, run_lo, run_hi))
        if float(_num(el.get("height_m"), 0.0)) > 1.35 or bool(el.get("openings")):
            el["height_m"] = 0.65
            el["tag"] = "WP"
            el["material"] = "Exterior Planter / Sun-Hood Ledge"
            el["openings"] = []
            changed += 1

    # Pass 2: Perpendicular side-return stubs (len <= 1.85 m, midpoint outside grid envelope, not fin, not stair)
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            continue
        fl = int(_num(el.get("floor_index"), 0))
        if fl not in target_floors:
            continue
        if float(_num(el.get("height_m"), 0.0)) <= 1.35:
            continue
        if str(el.get("id") or "") in fin_ids:
            continue
        x1 = float(_num(el.get("x1_m"), 0.0))
        y1 = float(_num(el.get("y1_m"), 0.0))
        x2 = float(_num(el.get("x2_m"), 0.0))
        y2 = float(_num(el.get("y2_m"), 0.0))
        wlen = math.hypot(x2 - x1, y2 - y1)
        if not (0.15 <= wlen <= 1.85):
            continue
        xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        is_perp_outside = (
            (dx <= 0.20 and dy >= 0.15 and (ym < gy0 - 0.15 or ym > gy1 + 0.15))
            or (dy <= 0.20 and dx >= 0.15 and (xm < gx0 - 0.15 or xm > gx1 + 0.15))
        )
        if not is_perp_outside:
            continue
        if _in_stair_shaft(xm, ym):
            continue
        el["height_m"] = 0.65
        el["tag"] = "WP"
        el["material"] = "Exterior Planter Return"
        el["openings"] = []
        changed += 1

    return changed, glazed_ledge_spans


def _remove_stray_exterior_wall_fragments(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Remove floating exterior diagonal wall fragments and short isolated stubs outside open split-level lobbies."""
    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0
    gx0, gx1 = xs_grid[0], xs_grid[-1]
    gy0, gy1 = ys_grid[0], ys_grid[-1]

    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    cutout_zones: list[tuple[int, float, float, float, float]] = []
    for pos in range(len(ordered_levels) - 1):
        lv_split = ordered_levels[pos]
        if not _is_partial_split_level(lv_split, ordered_levels):
            continue
        fl_upper = int(_num(ordered_levels[pos + 1].get("index"), 0))
        matched_rooms = _rooms_for_partial_level(bim, lv_split)
        r_boxes = [_poly_bbox(rm["polygon_m"]) for rm in matched_rooms if len(rm.get("polygon_m") or []) >= 3]
        if r_boxes:
            cutout_zones.append((
                fl_upper,
                min(b[0] for b in r_boxes),
                min(b[1] for b in r_boxes),
                max(b[2] for b in r_boxes),
                max(b[3] for b in r_boxes),
            ))

    fin_ids = _find_rhythmic_exterior_fin_ids(elements, gx0, gx1, gy0, gy1)

    def _strictly_outside(x: float, y: float) -> bool:
        return not (gx0 - 0.35 <= x <= gx1 + 0.35 and gy0 - 0.35 <= y <= gy1 + 0.35)

    removed = 0
    kept: list[dict[str, Any]] = []
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            kept.append(el)
            continue
        wx1 = float(_num(el.get("x1_m"), 0.0))
        wy1 = float(_num(el.get("y1_m"), 0.0))
        wx2 = float(_num(el.get("x2_m"), 0.0))
        wy2 = float(_num(el.get("y2_m"), 0.0))
        if not (_strictly_outside(wx1, wy1) and _strictly_outside(wx2, wy2)):
            kept.append(el)
            continue
        is_diag = abs(wx2 - wx1) > 0.20 and abs(wy2 - wy1) > 0.20
        is_lobby_stub = False
        if not is_diag and str(el.get("id") or "") not in fin_ids:
            wlen = math.hypot(wx2 - wx1, wy2 - wy1)
            if wlen <= 0.70 and cutout_zones:
                w_fl = int(_num(el.get("floor_index"), 0))
                wmx, wmy = 0.5 * (wx1 + wx2), 0.5 * (wy1 + wy2)
                for fl_upper, lx0, ly0, lx1, ly1 in cutout_zones:
                    if w_fl == fl_upper and (lx0 - 1.50) <= wmx <= (lx1 + 1.50) and (ly0 - 1.50) <= wmy <= (ly1 + 1.50):
                        is_lobby_stub = True
                        break
        if is_diag or is_lobby_stub:
            removed += 1
        else:
            kept.append(el)

    if removed > 0:
        elements[:] = kept
    return removed


def _deduplicate_overlapping_roofs(elements: list[dict[str, Any]]) -> int:
    """Remove duplicate overlapping non-manual roof slabs/canopies on the same floor (IoU >= 0.75)."""
    by_fl: dict[int, list[tuple[int, dict[str, Any], tuple[float, float, float, float], float]]] = {}
    for idx, el in enumerate(elements):
        if el.get("kind") != "roof" or el.get("manual_edit") or el.get("site_structure"):
            continue
        poly = el.get("polygon_m") or []
        if len(poly) < 3:
            continue
        box = _poly_bbox(poly)
        area = max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])
        if area <= 1e-4:
            continue
        fl = int(_num(el.get("floor_index"), 0))
        by_fl.setdefault(fl, []).append((idx, el, box, area))

    to_drop: set[int] = set()
    for roofs in by_fl.values():
        if len(roofs) < 2:
            continue
        # Prefer sloped roofs over flat, then larger bbox area
        ordered = sorted(
            roofs,
            key=lambda item: (1 if float(_num(item[1].get("slope_deg"), 0.0)) > 0.1 else 0, item[3]),
            reverse=True,
        )
        kept_boxes: list[tuple[tuple[float, float, float, float], float]] = []
        for idx, _el, box, area in ordered:
            bx0, by0, bx1, by1 = box
            is_dup = False
            for (kx0, ky0, kx1, ky1), karea in kept_boxes:
                ix0, iy0 = max(bx0, kx0), max(by0, ky0)
                ix1, iy1 = min(bx1, kx1), min(by1, ky1)
                inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
                union = area + karea - inter
                if union > 1e-9 and (inter / union) >= 0.75:
                    is_dup = True
                    break
            if is_dup:
                to_drop.add(idx)
            else:
                kept_boxes.append((box, area))

    if to_drop:
        elements[:] = [el for idx, el in enumerate(elements) if idx not in to_drop]
    return len(to_drop)


def _trim_top_floor_fascia_overhangs(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Trim overhanging top-floor (roof_fl - 1) roof-fascia collar walls outside the grid envelope to 1.55 m."""
    roof_els = [e for e in elements if e.get("kind") == "roof" and not e.get("site_structure")]
    if roof_els:
        roof_fl = max(int(_num(e.get("floor_index"), 0)) for e in roof_els)
    else:
        levels = [lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)]
        if not levels:
            return 0
        roof_fl = max(int(_num(lv.get("index"), 0)) for lv in levels)
    fascia_fl = roof_fl - 1
    if fascia_fl < 0:
        return 0

    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0
    gx0, gx1 = xs_grid[0], xs_grid[-1]
    gy0, gy1 = ys_grid[0], ys_grid[-1]

    fin_ids = _find_rhythmic_exterior_fin_ids(elements, gx0, gx1, gy0, gy1)
    stair_boxes = _expanded_stair_room_bboxes(bim, gx0, gx1, gy0, gy1)

    changed = 0
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            continue
        if int(_num(el.get("floor_index"), 0)) != fascia_fl:
            continue
        if float(_num(el.get("height_m"), 0.0)) <= 1.80:
            continue
        if str(el.get("id") or "") in fin_ids:
            continue
        x1 = float(_num(el.get("x1_m"), 0.0))
        y1 = float(_num(el.get("y1_m"), 0.0))
        x2 = float(_num(el.get("x2_m"), 0.0))
        y2 = float(_num(el.get("y2_m"), 0.0))
        xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        outside = (ym < gy0 - 0.80) or (ym > gy1 + 0.80) or (xm < gx0 - 0.80) or (xm > gx1 + 0.80)
        if not outside:
            continue
        if any(sx0 <= xm <= sx1 and sy0 <= ym <= sy1 for _fl, sx0, sy0, sx1, sy1 in stair_boxes):
            continue
        el["height_m"] = 1.55
        el["tag"] = "WP"
        el["material"] = "Roof Fascia / Lisplang"
        changed += 1
    return changed


def _clip_segment_to_aabb(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> tuple[float, float] | None:
    """Liang-Barsky 1D parametric overlap ``(t0, t1)`` in ``[0, 1]`` of segment with AABB."""
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x1 - bx0),
        (dx, bx1 - x1),
        (-dy, y1 - by0),
        (dy, by1 - y1),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    if t1 <= t0:
        return None
    return (t0, t1)


def _has_collinear_upper_wall_above(
    seg: tuple[float, float, float, float],
    upper_walls: Sequence[tuple[float, float, float, float]],
    perp_tol: float = 0.35,
    min_ov_frac: float = 0.50,
) -> bool:
    """Return True if ``upper_walls`` cover >= ``min_ov_frac`` of ``seg`` within ``perp_tol``."""
    ax1, ay1, ax2, ay2 = seg
    adx, ady = ax2 - ax1, ay2 - ay1
    la = math.hypot(adx, ady)
    if la < 1e-4 or not upper_walls:
        return False
    ux, uy = adx / la, ady / la
    intervals: list[tuple[float, float]] = []
    for bx1, by1, bx2, by2 in upper_walls:
        bdx, bdy = bx2 - bx1, by2 - by1
        lb = math.hypot(bdx, bdy)
        if lb < 1e-4:
            continue
        vx, vy = bdx / lb, bdy / lb
        if abs(ux * vx + uy * vy) < 0.96:
            continue
        bmx, bmy = 0.5 * (bx1 + bx2), 0.5 * (by1 + by2)
        perp = abs((bmx - ax1) * (-uy) + (bmy - ay1) * ux)
        if perp > perp_tol:
            continue
        t1 = (bx1 - ax1) * ux + (by1 - ay1) * uy
        t2 = (bx2 - ax1) * ux + (by2 - ay1) * uy
        lo, hi = max(0.0, min(t1, t2)), min(la, max(t1, t2))
        if hi > lo:
            intervals.append((lo, hi))
    if not intervals:
        return False
    intervals.sort()
    covered = 0.0
    cur_lo, cur_hi = intervals[0]
    for lo, hi in intervals[1:]:
        if lo <= cur_hi:
            cur_hi = max(cur_hi, hi)
        else:
            covered += cur_hi - cur_lo
            cur_lo, cur_hi = lo, hi
    covered += cur_hi - cur_lo
    return (covered / la) >= min_ov_frac


def _remove_floating_walls_on_split_level_cutout(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Remove floating non-manual pdf_vector/cad_vector exterior walls on ``fl_upper`` over open split-level lobbies."""
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    if len(ordered_levels) < 2:
        return 0
    xs_grid, ys_grid = _grid_coords(bim)
    if len(xs_grid) < 2 or len(ys_grid) < 2:
        return 0
    gx_min, gx_max = xs_grid[0], xs_grid[-1]
    gy_min, gy_max = ys_grid[0], ys_grid[-1]

    cutout_zones: list[tuple[int, float, float, float, float]] = []
    for pos in range(len(ordered_levels) - 1):
        lv_split = ordered_levels[pos]
        if not _is_partial_split_level(lv_split, ordered_levels):
            continue
        fl_upper = int(_num(ordered_levels[pos + 1].get("index"), 0))
        matched_rooms = _rooms_for_partial_level(bim, lv_split)
        if not matched_rooms:
            continue
        r_boxes = [_poly_bbox(rm["polygon_m"]) for rm in matched_rooms if len(rm.get("polygon_m") or []) >= 3]
        if not r_boxes:
            continue
        lx0 = min(b[0] for b in r_boxes)
        ly0 = min(b[1] for b in r_boxes)
        lx1 = max(b[2] for b in r_boxes)
        ly1 = max(b[3] for b in r_boxes)
        cutout_zones.append((fl_upper, lx0, ly0, lx1, ly1))

    if not cutout_zones:
        return 0

    tol = 0.35
    removed = 0
    kept: list[dict[str, Any]] = []
    for el in elements:
        if (
            el.get("kind") != "wall"
            or el.get("manual_edit")
            or el.get("site_structure")
            or str(el.get("source") or "") not in ("pdf_vector", "cad_vector")
        ):
            kept.append(el)
            continue
        w_fl = int(_num(el.get("floor_index"), 0))
        wx1, wy1 = float(_num(el.get("x1_m"), 0.0)), float(_num(el.get("y1_m"), 0.0))
        wx2, wy2 = float(_num(el.get("x2_m"), 0.0)), float(_num(el.get("y2_m"), 0.0))
        is_floating = False
        for fl_upper, lx0, ly0, lx1, ly1 in cutout_zones:
            if w_fl != fl_upper:
                continue
            if not (
                lx0 - tol <= wx1 <= lx1 + tol
                and ly0 - tol <= wy1 <= ly1 + tol
                and lx0 - tol <= wx2 <= lx1 + tol
                and ly0 - tol <= wy2 <= ly1 + tol
            ):
                continue
            is_vert_outer = abs(wx2 - wx1) <= tol and (
                abs(0.5 * (wx1 + wx2) - gx_min) <= tol or abs(0.5 * (wx1 + wx2) - gx_max) <= tol
            )
            is_horiz_outer = abs(wy2 - wy1) <= tol and (
                abs(0.5 * (wy1 + wy2) - gy_min) <= tol or abs(0.5 * (wy1 + wy2) - gy_max) <= tol
            )
            if is_vert_outer or is_horiz_outer:
                is_floating = True
                break
        if is_floating:
            removed += 1
        else:
            kept.append(el)

    if removed > 0:
        elements[:] = kept
    return removed


def _cap_walls_under_partial_split_slabs(
    bim: Mapping[str, Any],
    elements: list[dict[str, Any]],
) -> int:
    """Cap (or cleanly split) lower-level walls poking up through a partial split-level slab."""
    ordered_levels = sorted(
        (lv for lv in (bim.get("levels") or []) if isinstance(lv, Mapping)),
        key=lambda lv: int(_num(lv.get("index"), 0)),
    )
    if len(ordered_levels) < 2:
        return 0
    elev_by_idx = {
        int(_num(lv.get("index"), 0)): float(_num(lv.get("elevation_m"), 0.0))
        for lv in ordered_levels
    }

    split_zones: list[tuple[int, int, float, float, tuple[float, float, float, float]]] = []
    for pos in range(len(ordered_levels) - 1):
        lv_split = ordered_levels[pos]
        if not _is_partial_split_level(lv_split, ordered_levels):
            continue
        fl_split = int(_num(lv_split.get("index"), 0))
        fl_upper = int(_num(ordered_levels[pos + 1].get("index"), 0))
        elev_split = float(_num(lv_split.get("elevation_m"), 0.0))
        fl_slabs = [
            el for el in elements
            if el.get("kind") == "slab"
            and not el.get("site_structure")
            and int(_num(el.get("floor_index"), 0)) == fl_split
            and len(el.get("polygon_m") or []) >= 3
        ]
        if not fl_slabs:
            continue
        s_boxes = [_poly_bbox(s["polygon_m"]) for s in fl_slabs]
        lx0 = min(b[0] for b in s_boxes)
        ly0 = min(b[1] for b in s_boxes)
        lx1 = max(b[2] for b in s_boxes)
        ly1 = max(b[3] for b in s_boxes)
        slab_thick = max(float(_num(s.get("thickness_m"), 0.15)) or 0.15 for s in fl_slabs)
        split_zones.append((fl_split, fl_upper, elev_split, slab_thick, (lx0, ly0, lx1, ly1)))

    if not split_zones:
        return 0

    upper_walls_by_fl: dict[int, list[tuple[float, float, float, float]]] = {}
    for el in elements:
        if el.get("kind") == "wall" and not el.get("site_structure"):
            fl_u = int(_num(el.get("floor_index"), 0))
            upper_walls_by_fl.setdefault(fl_u, []).append((
                float(_num(el.get("x1_m"), 0.0)),
                float(_num(el.get("y1_m"), 0.0)),
                float(_num(el.get("x2_m"), 0.0)),
                float(_num(el.get("y2_m"), 0.0)),
            ))

    total_changed = 0
    tol = 0.35

    for fl_split, fl_upper, elev_split, slab_thick, (lx0, ly0, lx1, ly1) in split_zones:
        bx0, by0, bx1, by1 = lx0 - tol, ly0 - tol, lx1 + tol, ly1 + tol
        upper_walls = upper_walls_by_fl.get(fl_upper) or []
        zone_changed = 0
        out_elements: list[dict[str, Any]] = []

        for el in elements:
            if (
                el.get("kind") != "wall"
                or el.get("manual_edit")
                or el.get("site_structure")
            ):
                out_elements.append(el)
                continue
            fl_w = int(_num(el.get("floor_index"), 0))
            if fl_w >= fl_split or fl_w not in elev_by_idx:
                out_elements.append(el)
                continue
            elev_w = elev_by_idx[fl_w]
            z_off = float(_num(el.get("z_offset_m"), 0.0))
            height_m = float(_num(el.get("height_m"), 0.0))
            if (elev_w + z_off + height_m) <= (elev_split + 0.05):
                out_elements.append(el)
                continue

            x1 = float(_num(el.get("x1_m"), 0.0))
            y1 = float(_num(el.get("y1_m"), 0.0))
            x2 = float(_num(el.get("x2_m"), 0.0))
            y2 = float(_num(el.get("y2_m"), 0.0))
            dx, dy = x2 - x1, y2 - y1
            wlen = math.hypot(dx, dy)
            if wlen < 0.40:
                out_elements.append(el)
                continue

            ov_exp = _clip_segment_to_aabb(x1, y1, x2, y2, bx0, by0, bx1, by1)
            if ov_exp is None:
                out_elements.append(el)
                continue
            t0, t1 = ov_exp
            if (t1 - t0) * wlen < 0.40:
                out_elements.append(el)
                continue

            capped_h = round(max(0.30, (elev_split - slab_thick) - (elev_w + z_off)), 4)
            if height_m <= capped_h + 0.02:
                out_elements.append(el)
                continue

            is_full_overlap = (t0 <= 0.05 and t1 >= 0.95)
            if is_full_overlap:
                clip_seg = (x1, y1, x2, y2)
                if _has_collinear_upper_wall_above(clip_seg, upper_walls, perp_tol=tol, min_ov_frac=0.50):
                    out_elements.append(el)
                    continue
                el["height_m"] = capped_h
                out_elements.append(el)
                zone_changed += 1
                continue

            # Partial overlap: split cleanly at the un-expanded slab edge along the wall's run axis
            if abs(dx) >= abs(dy):
                ov_exact = _clip_segment_to_aabb(x1, y1, x2, y2, lx0, by0, lx1, by1)
            else:
                ov_exact = _clip_segment_to_aabb(x1, y1, x2, y2, bx0, ly0, bx1, ly1)
            if ov_exact is None:
                out_elements.append(el)
                continue
            et0, et1 = ov_exact
            if et0 * wlen < 0.25:
                et0 = 0.0
            if (1.0 - et1) * wlen < 0.25:
                et1 = 1.0
            if (et1 - et0) * wlen < 0.40:
                out_elements.append(el)
                continue

            ix1 = x1 + et0 * dx
            iy1 = y1 + et0 * dy
            ix2 = x1 + et1 * dx
            iy2 = y1 + et1 * dy
            if _has_collinear_upper_wall_above((ix1, iy1, ix2, iy2), upper_walls, perp_tol=tol, min_ov_frac=0.50):
                out_elements.append(el)
                continue

            if et0 <= 0.0 and et1 >= 1.0:
                el["height_m"] = capped_h
                out_elements.append(el)
                zone_changed += 1
                continue

            orig_id = str(el.get("id") or "wall")
            orig_ops = list(el.get("openings") or [])
            segs_spec: list[tuple[float, float, float, str]] = []
            full_count = 0
            if et0 > 0.0 and et0 * wlen >= 0.25:
                full_count += 1
                segs_spec.append((0.0, et0, height_m, f"{orig_id}_full"))
            if (et1 - et0) * wlen >= 0.25:
                segs_spec.append((et0, et1, capped_h, f"{orig_id}_below_split"))
            if et1 < 1.0 and (1.0 - et1) * wlen >= 0.25:
                full_count += 1
                suffix = "_full" if full_count == 1 else "_full_2"
                segs_spec.append((et1, 1.0, height_m, f"{orig_id}{suffix}"))

            for ta, tb, seg_h, seg_id in segs_spec:
                sx1 = round(x1 + ta * dx, 4)
                sy1 = round(y1 + ta * dy, 4)
                sx2 = round(x1 + tb * dx, 4)
                sy2 = round(y1 + tb * dy, 4)
                d0, d1 = ta * wlen, tb * wlen
                seg_len = d1 - d0
                seg_ops: list[dict[str, Any]] = []
                for op in orig_ops:
                    if not isinstance(op, Mapping):
                        continue
                    op_off = float(_num(op.get("offset_m"), 0.0))
                    op_w = float(_num(op.get("width_m"), 0.9))
                    op_mid = op_off + 0.5 * op_w
                    if d0 <= op_mid <= d1 and seg_len >= 0.35:
                        op_copy = dict(op)
                        op_sill = float(_num(op_copy.get("sill_m"), 0.0))
                        op_copy["offset_m"] = round(
                            max(0.02, min(op_off - d0, max(0.02, seg_len - op_w - 0.02))), 4
                        )
                        op_h = float(_num(op_copy.get("height_m"), 2.1))
                        if op_sill + op_h > seg_h - 0.05:
                            op_copy["height_m"] = round(max(0.30, seg_h - op_sill - 0.05), 4)
                        seg_ops.append(bim_model.normalize_opening(op_copy, len(seg_ops)))
                seg_el = dict(el)
                seg_el["id"] = seg_id
                seg_el["x1_m"] = sx1
                seg_el["y1_m"] = sy1
                seg_el["x2_m"] = sx2
                seg_el["y2_m"] = sy2
                seg_el["height_m"] = seg_h
                seg_el["openings"] = seg_ops
                out_elements.append(bim_model.normalize_element(seg_el))
            zone_changed += 1

        if zone_changed > 0:
            elements[:] = out_elements
            total_changed += zone_changed

    return total_changed


def _build_roof_parapet_and_framing(bim: Mapping[str, Any], elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add perimeter roof parapet walls, stair penthouse enclosures (only for real stairs), and roof purlins."""
    roof_els = [e for e in elements if e.get("kind") == "roof"]
    if not roof_els:
        return []
    roof_fl = max(int(_num(e.get("floor_index"), 0)) for e in roof_els)
    fl_roofs = [e for e in roof_els if int(_num(e.get("floor_index"), 0)) == roof_fl]
    rxs = [float(p[0]) for r in fl_roofs for p in (r.get("polygon_m") or []) if len(p) >= 2]
    rys = [float(p[1]) for r in fl_roofs for p in (r.get("polygon_m") or []) if len(p) >= 2]
    if rxs and rys:
        bx0, bx1, by0, by1 = min(rxs), max(rxs), min(rys), max(rys)
    else:
        xs_grid, ys_grid = _grid_coords(bim)
        if len(xs_grid) < 3 or len(ys_grid) < 2:
            return []
        bx0, bx1 = xs_grid[0], xs_grid[-1]
        by0, by1 = ys_grid[0], ys_grid[-1]
    roof_sheet = str(fl_roofs[0].get("source_sheet") or "").strip()
    out: list[dict[str, Any]] = []

    # 1. Perimeter roof parapet walls (1.10m high) if roof floor has no walls yet
    existing_roof_walls = [e for e in elements if e.get("kind") == "wall" and int(_num(e.get("floor_index"), 0)) == roof_fl]
    if len(existing_roof_walls) < 4:
        parapet_segs = [
            ("north", bx0, by0, bx1, by0),
            ("south", bx0, by1, bx1, by1),
            ("west", bx0, by0, bx0, by1),
            ("east", bx1, by0, bx1, by1),
        ]
        for pname, x1, y1, x2, y2 in parapet_segs:
            out.append(bim_model.normalize_element({
                "id": f"arch_parapet_fl{roof_fl}_{pname}",
                "kind": "wall",
                "discipline": "architectural",
                "name": f"Roof Parapet ({pname.title()})",
                "tag": "WP",
                "floor_index": roof_fl,
                "x1_m": round(x1, 4),
                "y1_m": round(y1, 4),
                "x2_m": round(x2, 4),
                "y2_m": round(y2, 4),
                "thickness_m": 0.15,
                "height_m": 1.10,
                "z_offset_m": 0.0,
                "material": "Concrete / Masonry Parapet",
                "openings": [],
                "source": "auto_roof_frame",
                "source_sheet": roof_sheet,
                "manual_edit": False,
                "reviewed": False,
            }))

        # Stair penthouse enclosure walls only for enclosed staircases reaching the roof / top floor
        def _stair_top_floor(st_el: Mapping[str, Any]) -> int:
            if st_el.get("to_floor_index") is not None:
                return int(_num(st_el.get("to_floor_index"), 0))
            m_lbl = re.search(r"\(L\d+\s*(?:→|->)\s*L(\d+)\)", str(st_el.get("name") or ""))
            if m_lbl:
                return int(m_lbl.group(1))
            fl_from = int(_num(st_el.get("floor_index"), 0))
            rise = float(_num(st_el.get("rise_m"), 0.0))
            if rise > 0.1:
                elev_from, _ = bim_model.level_elevation_and_height(bim, fl_from)
                top_z = elev_from + rise
                best_idx: int | None = None
                best_diff = 0.65
                for lv in bim.get("levels") or []:
                    if not isinstance(lv, Mapping):
                        continue
                    diff = abs(float(_num(lv.get("elevation_m"), 0.0)) - top_z)
                    if diff < best_diff:
                        best_diff = diff
                        best_idx = int(_num(lv.get("index"), 0))
                if best_idx is not None:
                    return best_idx
            return fl_from + 1

        stair_els = [e for e in elements if e.get("kind") == "stair"]
        top_stairs_by_tag: dict[str, tuple[int, dict[str, Any]]] = {}
        for st in stair_els:
            st_tag = str(st.get("tag") or st.get("id") or "ST")
            st_top = _stair_top_floor(st)
            prev = top_stairs_by_tag.get(st_tag)
            if prev is None or st_top > prev[0]:
                top_stairs_by_tag[st_tag] = (st_top, st)
        for st_tag, (fl_to, st) in top_stairs_by_tag.items():
            if fl_to < roof_fl - 1:
                continue
            st_blob = f"{st.get('name') or ''} {st.get('tag') or ''}"
            if _EMERGENCY_STAIR_RE.search(st_blob):
                continue
            pts: list[tuple[float, float]] = []
            for ld in st.get("landings") or []:
                for p in ld.get("polygon_m") or []:
                    if len(p) >= 2:
                        pts.append((float(p[0]), float(p[1])))
            for flg in st.get("flights") or []:
                hw = 0.5 * float(_num(flg.get("width_m"), 1.0))
                for kx, ky in (("x1_m", "y1_m"), ("x2_m", "y2_m")):
                    fx, fy = float(_num(flg.get(kx), 0.0)), float(_num(flg.get(ky), 0.0))
                    pts.extend([(fx - hw, fy), (fx + hw, fy)])
            if not pts:
                continue
            x0 = min(p[0] for p in pts) - 0.15
            x1 = max(p[0] for p in pts) + 0.15
            y0 = min(p[1] for p in pts) - 0.15
            y1 = max(p[1] for p in pts) + 0.15
            cid = _safe_id(st_tag)
            p_segs = [
                ("n", x0, y0, x1, y0),
                ("s", x0, y1, x1, y1),
                ("w", x0, y0, x0, y1),
                ("e", x1, y0, x1, y1),
            ]
            for sn, px1, py1, px2, py2 in p_segs:
                out.append(bim_model.normalize_element({
                    "id": f"arch_penthouse_{cid}_fl{roof_fl}_{sn}",
                    "kind": "wall",
                    "discipline": "architectural",
                    "name": f"Stair Penthouse {st_tag} ({sn.upper()})",
                    "tag": "W-PH",
                    "floor_index": roof_fl,
                    "x1_m": round(px1, 4),
                    "y1_m": round(py1, 4),
                    "x2_m": round(px2, 4),
                    "y2_m": round(py2, 4),
                    "thickness_m": 0.15,
                    "height_m": 2.60,
                    "z_offset_m": 0.0,
                    "material": "Masonry Penthouse",
                    "openings": [bim_model.normalize_opening({
                        "id": f"op_ph_{cid}_d",
                        "kind": "door",
                        "offset_m": round(max(0.2, 0.5 * (abs(px2 - px1) - 0.9)), 4),
                        "width_m": 0.9,
                        "height_m": 2.1,
                        "sill_m": 0.0,
                        "tag": "D-RF",
                    })] if sn == "s" and abs(px2 - px1) >= 1.5 else [],
                    "source": "auto_roof_frame",
                    "source_sheet": roof_sheet,
                    "manual_edit": False,
                    "reviewed": False,
                }))

    # 2. Steel purlins / framing beams spaced every ~2.5m east-west beneath the roof deck
    _elev_m, fl_h = bim_model.level_elevation_and_height(bim, roof_fl)
    z_purlin = round(max(2.6, fl_h - 0.18), 4)
    n_purlins = max(4, int(round((by1 - by0) / 2.5)))
    for i in range(n_purlins + 1):
        py = round(by0 + (by1 - by0) * (i / n_purlins), 4)
        out.append(bim_model.normalize_element({
            "id": f"str_purlin_fl{roof_fl}_{i}",
            "kind": "beam",
            "discipline": "structural",
            "name": f"Roof Purlin CNP-150 #{i + 1}",
            "code": "CNP-150",
            "floor_index": roof_fl,
            "x1_m": round(bx0 - 0.8, 4),
            "y1_m": py,
            "x2_m": round(bx1 + 0.8, 4),
            "y2_m": py,
            "width_m": 0.08,
            "depth_m": 0.15,
            "z_offset_m": z_purlin,
            "concrete_grade": "SS400 Steel",
            "rebar_code": "CNP-150",
            "source": "auto_roof_frame",
            "source_sheet": roof_sheet,
            "manual_edit": False,
            "reviewed": False,
        }))
    return out


def _build_site_structure_elements(
    project_id: str,
    bim: Mapping[str, Any],
    target_sheets: Sequence[Mapping[str, Any]],
    *,
    site_layout: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Synthesize 3D site structures (`site_structure=True`) from registered site plans or matching site sheets."""
    return bim_site_infra.build_site_structure_elements(
        project_id,
        bim,
        target_sheets,
        layout=site_layout,
    )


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

    # Enrich sheet_alignments with clean sheet_no and sheet_title (so UI never shows raw filenames)
    enriched_aligns, aligns_changed = _enrich_sheet_alignment_metadata(project_id, bim, target_sheets)
    if aligns_changed:
        bim = bim_model.save_bim(
            project_id,
            {"sheet_alignments": enriched_aligns},
            preserve_alignment_fields=False,
        )

    # Resolve structural rebar data once (also tells architectural builder which conditions are rebar)
    try:
        rebar_data = rebar_details.resolve_project_rebar(project_id, ann=ann)
    except Exception:  # noqa: BLE001
        rebar_data = {"members": []}

    pre_rebar_cids: set[str] = set()
    pre_rebar_codes: set[str] = set()
    for m in rebar_data.get("members") or []:
        if isinstance(m, Mapping):
            if m.get("linked_condition_id"):
                pre_rebar_cids.add(str(m["linked_condition_id"]))
            if m.get("code"):
                pre_rebar_codes.add(str(m["code"]).strip().upper())

    pre_rooms: list[dict[str, Any]] = []
    if "architectural" in disc_set or "structural" in disc_set:
        try:
            pre_rooms, _ = _extract_rooms_and_finish_zones(
                project_id, bim, ann, mechx, target_sheets, pre_rebar_cids, pre_rebar_codes
            )
            if pre_rooms:
                bim = dict(bim)
                bim["rooms"] = pre_rooms
        except Exception:  # noqa: BLE001
            log.debug("bim_builder: pre-extract rooms skipped for %s", project_id, exc_info=True)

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
        # Lower cantilevered exterior planter/sun-hood ledges before snapping openings onto full-height walls
        _planter_cnt, arch_ledge_spans = _lower_cantilevered_planter_and_sunhood_walls(bim, arch_els)
        # Ensure all-floor doors & windows from A8-* kusen plans and annotations.json are snapped
        arch_walls = [e for e in arch_els if e.get("kind") == "wall"]
        _snap_annotations_and_a8_openings(
            project_id, bim, ann, mechx, target_sheets, arch_walls, glazed_ledge_spans=arch_ledge_spans
        )
        new_elements.extend(arch_els)
        replace_bim_disciplines.append("architectural")

    # Cover uncovered steel roof-beam bay (e.g. Grids A-B to the west of traced A2-006 roof polygons)
    if "architectural" in disc_set and "structural" in disc_set:
        roof_els = [e for e in new_elements if e.get("kind") == "roof"]
        if roof_els:
            roof_fl = max(int(_num(e.get("floor_index"), 0)) for e in roof_els)
            fl_roofs = [e for e in roof_els if int(_num(e.get("floor_index"), 0)) == roof_fl]
            fl_beams = [e for e in new_elements if e.get("kind") == "beam" and int(_num(e.get("floor_index"), 0)) == roof_fl]
            if fl_beams:
                bxs = [c for b in fl_beams for c in (float(b["x1_m"]), float(b["x2_m"]))]
                bys = [c for b in fl_beams for c in (float(b["y1_m"]), float(b["y2_m"]))]
                bx0, bx1, by0, by1 = min(bxs), max(bxs), min(bys), max(bys)
                rxs = [float(p[0]) for r in fl_roofs for p in (r.get("polygon_m") or [])]
                rys = [float(p[1]) for r in fl_roofs for p in (r.get("polygon_m") or [])]
                if rxs and rys:
                    rx0, rx1, ry0, ry1 = min(rxs), max(rxs), min(rys), max(rys)
                    z_off_ref = float(fl_roofs[0].get("z_offset_m") or 0.0)
                    y_min_bay = round(min(by0 - 0.8, ry0), 4)
                    y_max_bay = round(max(by1 + 0.8, ry1), 4)
                    if rx0 - bx0 >= 3.0:
                        x_w0, x_w1 = round(bx0 - 1.2, 4), round(rx0, 4)
                        new_elements.append(bim_model.normalize_element({
                            "id": f"arch_roof_auto_bay_{roof_fl}_west",
                            "kind": "roof",
                            "discipline": "architectural",
                            "name": "Roof Canopy Bay (West)",
                            "tag": "RF",
                            "code": "RF",
                            "floor_index": roof_fl,
                            "polygon_m": [[x_w0, y_min_bay], [x_w1, y_min_bay], [x_w1, y_max_bay], [x_w0, y_max_bay]],
                            "thickness_m": 0.12,
                            "z_offset_m": z_off_ref,
                            "slope_deg": 5.0,
                            "roof_style": "shed",
                            "ridge_axis": "y",
                            "material": "Spandek Metal Roof",
                            "source": "auto_roof_frame",
                            "source_sheet": fl_roofs[0].get("source_sheet") or "",
                            "manual_edit": False,
                            "reviewed": False,
                        }))
                    if bx1 - rx1 >= 3.0:
                        x_e0, x_e1 = round(rx1, 4), round(bx1 + 1.2, 4)
                        new_elements.append(bim_model.normalize_element({
                            "id": f"arch_roof_auto_bay_{roof_fl}_east",
                            "kind": "roof",
                            "discipline": "architectural",
                            "name": "Roof Canopy Bay (East)",
                            "tag": "RF",
                            "code": "RF",
                            "floor_index": roof_fl,
                            "polygon_m": [[x_e0, y_min_bay], [x_e1, y_min_bay], [x_e1, y_max_bay], [x_e0, y_max_bay]],
                            "thickness_m": 0.12,
                            "z_offset_m": z_off_ref,
                            "slope_deg": 5.0,
                            "roof_style": "shed",
                            "ridge_axis": "y",
                            "material": "Spandek Metal Roof",
                            "source": "auto_roof_frame",
                            "source_sheet": fl_roofs[0].get("source_sheet") or "",
                            "manual_edit": False,
                            "reviewed": False,
                        }))

    # Add 3D staircases (single-flight split-level & multi-flight dog-leg) and strip false step-line walls
    if "architectural" in disc_set:
        new_elements.extend(_build_stair_elements(project_id, bim, target_sheets))
        _remove_false_walls_inside_stairs(bim, new_elements)
        _refine_exterior_stairwell_screens(bim, new_elements)
        _lower_exterior_balcony_parapets(bim, new_elements)
        _lower_cantilevered_planter_and_sunhood_walls(bim, new_elements)
        _remove_stray_exterior_wall_fragments(bim, new_elements)
        _deduplicate_overlapping_roofs(new_elements)
        _trim_top_floor_fascia_overhangs(bim, new_elements)

    # Apply partial-level slab scoping, slab void cutouts, floating split-cutout wall removal,
    # and lower-wall capping under partial split-level slabs.
    if "architectural" in disc_set or "structural" in disc_set:
        _scope_partial_level_slabs(bim, new_elements)
        _apply_slab_void_cutouts(bim, new_elements)
        _remove_floating_walls_on_split_level_cutout(bim, new_elements)
        _cap_walls_under_partial_split_slabs(bim, new_elements)

    # Add roof parapet, stair penthouse enclosure walls & steel purlins on roof floor
    if "architectural" in disc_set and "structural" in disc_set:
        new_elements.extend(_build_roof_parapet_and_framing(bim, new_elements))

    # Merge architectural/structural elements while preserving levels, grids, alignments, & manual/reviewed elements
    if replace_bim_disciplines:
        bim = bim_model.merge_elements(
            project_id,
            new_elements,
            replace_disciplines=replace_bim_disciplines,
        )
    else:
        bim = bim_model.load_bim(project_id)

    if pre_rooms:
        bim["rooms"] = pre_rooms

    # Enrich merged elements (including pre-existing reviewed=True, manual_edit=False elements)
    # with partial-level slab scoping, slab void cutouts (`holes_m`), false stair-wall removal,
    # and A8/annotation door & window openings.
    # Never touches manual_edit=True elements and keeps reviewed=True intact.
    post_changed = False
    if "architectural" in disc_set or "structural" in disc_set:
        if _scope_partial_level_slabs(bim, bim["elements"]) > 0:
            post_changed = True
        if _apply_slab_void_cutouts(bim, bim["elements"]) > 0:
            post_changed = True
        if _remove_floating_walls_on_split_level_cutout(bim, bim["elements"]) > 0:
            post_changed = True
        if _cap_walls_under_partial_split_slabs(bim, bim["elements"]) > 0:
            post_changed = True
    if "architectural" in disc_set:
        if _remove_false_walls_inside_stairs(bim, bim["elements"]) > 0:
            post_changed = True
        if _refine_exterior_stairwell_screens(bim, bim["elements"]) > 0:
            post_changed = True
        if _lower_exterior_balcony_parapets(bim, bim["elements"]) > 0:
            post_changed = True
        planter_changed, merged_ledge_spans = _lower_cantilevered_planter_and_sunhood_walls(bim, bim["elements"])
        if planter_changed > 0:
            post_changed = True
        if _remove_stray_exterior_wall_fragments(bim, bim["elements"]) > 0:
            post_changed = True
        if _deduplicate_overlapping_roofs(bim["elements"]) > 0:
            post_changed = True
        if _trim_top_floor_fascia_overhangs(bim, bim["elements"]) > 0:
            post_changed = True
        merged_walls = [e for e in bim["elements"] if e.get("kind") == "wall" and not e.get("site_structure")]
        if _snap_annotations_and_a8_openings(
            project_id, bim, ann, mechx, target_sheets, merged_walls, glazed_ledge_spans=merged_ledge_spans
        ) > 0:
            post_changed = True
    if post_changed:
        bim = bim_model.save_bim(
            project_id,
            {"elements": bim["elements"]},
            preserve_alignment_fields=True,
        )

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

        # Spatially link architectural walls & slabs to clean room polygons and finish metadata
        try:
            bim = _enrich_bim_rooms_and_wall_metadata(
                project_id, bim, ann, mechx, target_sheets, rebar_cids, rebar_codes
            )
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: room & wall metadata enrichment skipped for %s", project_id, exc_info=True)

        # Extract registered site plan layout once and synthesize landscape + site structures
        site_layout = None
        try:
            site_layout = bim_site_infra.extract_site_plan_layout(project_id, bim, target_sheets)
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: site plan layout extraction skipped for %s", project_id, exc_info=True)

        # Synthesize architectural ground apron, lawns, roads, ramps, parking, curbs, drainage, court & trees
        try:
            ls_els = _build_landscape_elements(project_id, bim, target_sheets, site_layout=site_layout)
            if ls_els:
                bim = bim_model.merge_elements(
                    project_id,
                    ls_els,
                    replace_disciplines=["architectural"],
                    replace_sources=["site_landscape"],
                )
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: landscape synthesis skipped for %s", project_id, exc_info=True)

        # Synthesize 3D site structures (Canteen, Canopies, Guardhouse, Utility Building, Perimeter Fence & Portals)
        try:
            site_els = _build_site_structure_elements(project_id, bim, target_sheets, site_layout=site_layout)
            if site_els:
                bim = bim_model.merge_elements(
                    project_id,
                    site_els,
                    replace_disciplines=["architectural", "structural"],
                    replace_sources=["site_structures"],
                )
        except Exception:  # noqa: BLE001
            log.warning("bim_builder: site structures synthesis skipped for %s", project_id, exc_info=True)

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
