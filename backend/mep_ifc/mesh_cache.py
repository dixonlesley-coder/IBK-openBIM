"""Storey binary GLB mesh cache & 2D horizontal 1.2m cut vector PDF floor sheets.

- ``build_storey_meshes`` writes ``PROJECTS_DIR/<id>/ifc/storey_<idx>.glb`` in
  Three.js Y-up SI meters ``(x_m, z_up_m, y_m)`` matching
  ``(node.x * mpp, elev_m, node.y * mpp)``.
- ``generate_floor_cut_pdfs`` slices architectural geometry at 1.2 m above each
  storey's floor elevation, renders calibrated vector PDF floor sheets via
  ``reportlab``, and optionally registers them in ``source/`` & ``annotations.json``.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

if TYPE_CHECKING:
    import numpy as np
    import trimesh
else:
    from .arch_import import _LazyModule

    np = _LazyModule("numpy", ns=globals(), alias="np")
    trimesh = _LazyModule("trimesh", ns=globals(), alias="trimesh")

from collab.workspace import atomic_write
from export_units import M_PER_FT
from project_lock import project_write_lock

from .arch_import import ArchImportResult, StructuralObstacle

PX_PER_PT = 2.0

# Subtle architectural RGBA colors per IFC class
_ARCH_COLORS: dict[str, tuple[int, int, int, int]] = {
    "IfcSlab": (205, 212, 220, 255),
    "IfcRoof": (185, 195, 205, 255),
    "IfcWall": (232, 234, 238, 255),
    "IfcWallStandardCase": (232, 234, 238, 255),
    "IfcCurtainWall": (165, 210, 235, 150),
    "IfcBeam": (148, 163, 184, 255),
    "IfcColumn": (130, 145, 165, 255),
    "IfcFooting": (120, 125, 135, 255),
    "IfcMember": (148, 163, 184, 255),
    "IfcStair": (190, 196, 204, 255),
    "IfcRamp": (190, 196, 204, 255),
    "IfcDoor": (180, 145, 110, 255),
    "IfcWindow": (147, 197, 253, 140),
}


def save_obstacles(obstacles: Sequence[StructuralObstacle], path: Path) -> Path:
    """Persist structural obstacles to ``PROJECTS_DIR/<id>/ifc/obstacles.json``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "obstacles": [o.to_dict() for o in obstacles]}
    atomic_write(path, json.dumps(payload, indent=2).encode("utf-8"))
    return path


def load_obstacles(path: Path) -> list[StructuralObstacle]:
    """Load structural obstacles from ``obstacles.json`` (empty list if missing)."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("obstacles") if isinstance(raw, Mapping) else raw
    if not isinstance(items, list):
        return []
    out: list[StructuralObstacle] = []
    for item in items:
        if isinstance(item, Mapping):
            try:
                out.append(StructuralObstacle.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _sheet_to_three_verts(verts_sheet_m: np.ndarray) -> np.ndarray:
    """Convert ``(N, 3)`` sheet-SI ``(x_m, y_m, z_m)`` -> Three.js Y-up ``(x_m, z_m, y_m)``."""
    if verts_sheet_m.size == 0:
        return verts_sheet_m.reshape(0, 3)
    out = np.empty_like(verts_sheet_m, dtype=float)
    out[:, 0] = verts_sheet_m[:, 0]
    out[:, 1] = verts_sheet_m[:, 2]
    out[:, 2] = verts_sheet_m[:, 1]
    return out


def build_storey_meshes(
    arch_result: ArchImportResult,
    ifc_dir: Path | None = None,
) -> dict[int, bytes]:
    """Build binary ``.glb`` meshes per storey in Three.js Y-up SI meters.

    Also writes ``storey_<idx>.glb`` and ``obstacles.json`` to ``ifc_dir`` when given.
    """
    glbs: dict[int, bytes] = {}
    origin = arch_result.origin_transform
    w_m = origin.sheet_w_px * origin.default_mpp
    h_m = origin.sheet_h_px * origin.default_mpp

    for s in arch_result.storey_meta:
        idx = int(s["index"])
        elev_m = float(s.get("elevation_m") or 0.0)
        scene = trimesh.Scene()
        items = arch_result.storey_meshes_world.get(idx) or []
        added = 0
        for item in items:
            verts_s = np.asarray(item["verts"], dtype=float)
            faces = np.asarray(item["faces"], dtype=int)
            if verts_s.shape[0] < 3 or faces.shape[0] < 1:
                continue
            verts_three = _sheet_to_three_verts(verts_s)
            rgba = _ARCH_COLORS.get(item.get("ifc_class") or "", (200, 205, 212, 255))
            mesh = trimesh.Trimesh(vertices=verts_three, faces=faces, process=False)
            mesh.visual = trimesh.visual.ColorVisuals(
                mesh=mesh,
                face_colors=np.tile(np.array(rgba, dtype=np.uint8), (len(faces), 1)),
            )
            node_name = f"{item.get('ifc_class', 'Element')}_{item.get('id', added)}"
            scene.add_geometry(mesh, node_name=node_name)
            added += 1

        if added == 0:
            # Subtle thin floor plate at storey elevation so GLTFLoader always succeeds
            plate = trimesh.creation.box(extents=(max(w_m, 1.0), 0.02, max(h_m, 1.0)))
            plate.apply_translation((w_m * 0.5, elev_m - 0.01, h_m * 0.5))
            plate.visual = trimesh.visual.ColorVisuals(
                mesh=plate,
                face_colors=np.tile(np.array([215, 220, 228, 120], dtype=np.uint8), (len(plate.faces), 1)),
            )
            scene.add_geometry(plate, node_name=f"StoreyDatum_{idx}")

        glb_bytes = bytes(scene.export(file_type="glb"))
        glbs[idx] = glb_bytes
        if ifc_dir is not None:
            ifc_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(ifc_dir / f"storey_{idx}.glb", glb_bytes)

    if ifc_dir is not None:
        save_obstacles(arch_result.obstacles, ifc_dir / "obstacles.json")

    arch_result.glbs = glbs
    return glbs


def _slice_mesh_z(verts_s: np.ndarray, faces: np.ndarray, z_cut: float) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Slice a triangle mesh in sheet-SI meters at horizontal plane ``z = z_cut``."""
    if verts_s.shape[0] < 3 or faces.shape[0] < 1:
        return []
    z0 = float(verts_s[:, 2].min())
    z1 = float(verts_s[:, 2].max())
    if z_cut < z0 - 1e-4 or z_cut > z1 + 1e-4:
        return []
    try:
        mesh = trimesh.Trimesh(vertices=verts_s, faces=faces, process=False)
        lines = trimesh.intersections.mesh_plane(
            mesh,
            plane_normal=(0.0, 0.0, 1.0),
            plane_origin=(0.0, 0.0, float(z_cut)),
        )
        if lines is not None and len(lines) > 0:
            segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
            for seg in lines:
                segs.append(((float(seg[0][0]), float(seg[0][1])), (float(seg[1][0]), float(seg[1][1]))))
            return segs
    except Exception:
        pass
    # Fallback: element XY bounding rectangle
    x0, y0 = float(verts_s[:, 0].min()), float(verts_s[:, 1].min())
    x1, y1 = float(verts_s[:, 0].max()), float(verts_s[:, 1].max())
    return [
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    ]


def generate_floor_cut_pdfs(
    arch_result: ArchImportResult,
    source_dir: Path | None = None,
    *,
    cut_offset_m: float = 1.2,
    register_project_id: str | None = None,
) -> list[dict[str, Any]]:
    """Generate calibrated 2D horizontal cut vector PDF sheets (1.2m above each floor).

    Returns metadata + PDF bytes per storey, writing ``ifc_storey_<idx>.pdf`` to
    ``source_dir`` and registering sheets in ``annotations.json`` when requested.
    """
    from reportlab.lib import colors
    from reportlab.pdfgen import canvas as rl_canvas

    origin = arch_result.origin_transform
    mpp = origin.default_mpp
    w_px = origin.sheet_w_px
    h_px = origin.sheet_h_px
    w_pt = w_px / PX_PER_PT
    h_pt = h_px / PX_PER_PT

    def to_pt(x_m: float, y_m: float) -> tuple[float, float]:
        x_px = x_m / mpp
        y_px = y_m / mpp
        return x_px / PX_PER_PT, h_pt - (y_px / PX_PER_PT)

    def px_to_pt(x_px: float, y_px: float) -> tuple[float, float]:
        return x_px / PX_PER_PT, h_pt - (y_px / PX_PER_PT)

    rooms_by_floor: dict[int, list[dict[str, Any]]] = {}
    for r in arch_result.mechx.get("rooms") or []:
        rooms_by_floor.setdefault(int(r.get("floor") or 0), []).append(r)

    grids_by_sheet: dict[str, list[dict[str, Any]]] = {}
    for g in arch_result.mechx.get("gridLines") or []:
        grids_by_sheet.setdefault(str(g.get("sheetId") or ""), []).append(g)

    results: list[dict[str, Any]] = []
    for s in arch_result.storey_meta:
        idx = int(s["index"])
        sid = f"ifc_storey_{idx}.pdf"
        elev_m = float(s.get("elevation_m") or 0.0)
        fl_h = float(s.get("height_m") or 3.5)
        z_cut = elev_m + min(float(cut_offset_m), max(0.3, fl_h * 0.5))

        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=(w_pt, h_pt))
        c.setTitle(f"{s['name']} — IFC Horizontal Cut (+{cut_offset_m:.1f}m)")

        # White paper background
        c.setFillColor(colors.white)
        c.rect(0, 0, w_pt, h_pt, stroke=0, fill=1)

        # 1. Room fills + labels
        for room in rooms_by_floor.get(idx, []):
            x0, y0 = px_to_pt(float(room["ax"]), float(room["ay"]))
            x1, y1 = px_to_pt(float(room["bx"]), float(room["by"]))
            rx0, rx1 = min(x0, x1), max(x0, x1)
            ry0, ry1 = min(y0, y1), max(y0, y1)
            c.setFillColorRGB(0.95, 0.97, 0.99)
            c.setStrokeColorRGB(0.75, 0.80, 0.86)
            c.setLineWidth(0.5)
            c.rect(rx0, ry0, max(1.0, rx1 - rx0), max(1.0, ry1 - ry0), stroke=1, fill=1)
            c.setFillColorRGB(0.25, 0.32, 0.42)
            c.setFont("Helvetica", 7)
            c.drawCentredString((rx0 + rx1) * 0.5, (ry0 + ry1) * 0.5, str(room.get("name") or room["id"])[:28])

        # 2. Structural grid axes
        c.setLineWidth(0.4)
        c.setDash(4, 3)
        c.setStrokeColorRGB(0.60, 0.65, 0.72)
        for g in grids_by_sheet.get(sid, []):
            pos_px = float(g.get("pos") or 0.0)
            lbl = str(g.get("label") or "")
            if g.get("axis") == "col":
                gx, _ = px_to_pt(pos_px, 0.0)
                c.line(gx, 18.0, gx, h_pt - 18.0)
                c.setDash()
                c.circle(gx, h_pt - 10.0, 7.0, stroke=1, fill=0)
                c.setFont("Helvetica-Bold", 6)
                c.drawCentredString(gx, h_pt - 12.0, lbl)
                c.setDash(4, 3)
            else:
                _, gy = px_to_pt(0.0, pos_px)
                c.line(18.0, gy, w_pt - 18.0, gy)
                c.setDash()
                c.circle(10.0, gy, 7.0, stroke=1, fill=0)
                c.setFont("Helvetica-Bold", 6)
                c.drawCentredString(10.0, gy - 2.0, lbl)
                c.setDash(4, 3)
        c.setDash()

        # 3. Cut architectural meshes at z_cut (walls, columns, doors, windows) + overhead beams dashed
        items = arch_result.storey_meshes_world.get(idx) or []
        for item in items:
            cls_name = item.get("ifc_class") or ""
            verts_s = np.asarray(item["verts"], dtype=float)
            faces = np.asarray(item["faces"], dtype=int)
            if verts_s.size == 0:
                continue
            if cls_name == "IfcBeam":
                # Overhead beam projection dashed
                x0, y0 = to_pt(float(verts_s[:, 0].min()), float(verts_s[:, 1].min()))
                x1, y1 = to_pt(float(verts_s[:, 0].max()), float(verts_s[:, 1].max()))
                c.setDash(3, 2)
                c.setStrokeColorRGB(0.45, 0.50, 0.58)
                c.setLineWidth(0.7)
                c.rect(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0), stroke=1, fill=0)
                c.setDash()
                continue
            if cls_name == "IfcSlab":
                # Slab perimeter outline
                x0, y0 = to_pt(float(verts_s[:, 0].min()), float(verts_s[:, 1].min()))
                x1, y1 = to_pt(float(verts_s[:, 0].max()), float(verts_s[:, 1].max()))
                c.setStrokeColorRGB(0.70, 0.74, 0.78)
                c.setLineWidth(0.6)
                c.rect(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0), stroke=1, fill=0)
                continue

            segs = _slice_mesh_z(verts_s, faces, z_cut)
            if not segs and cls_name in ("IfcWall", "IfcWallStandardCase", "IfcColumn"):
                # Project footprint if element does not cross exact cut plane
                x0, y0 = to_pt(float(verts_s[:, 0].min()), float(verts_s[:, 1].min()))
                x1, y1 = to_pt(float(verts_s[:, 0].max()), float(verts_s[:, 1].max()))
                c.setStrokeColorRGB(0.18, 0.22, 0.28)
                c.setLineWidth(1.0)
                c.rect(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0), stroke=1, fill=0)
                continue

            if cls_name in ("IfcWall", "IfcWallStandardCase", "IfcColumn"):
                c.setStrokeColorRGB(0.12, 0.16, 0.22)
                c.setLineWidth(1.4)
            elif cls_name in ("IfcWindow", "IfcCurtainWall"):
                c.setStrokeColorRGB(0.20, 0.50, 0.80)
                c.setLineWidth(0.8)
            else:
                c.setStrokeColorRGB(0.30, 0.34, 0.40)
                c.setLineWidth(0.8)

            for (ax_m, ay_m), (bx_m, by_m) in segs:
                px0, py0 = to_pt(ax_m, ay_m)
                px1, py1 = to_pt(bx_m, by_m)
                c.line(px0, py0, px1, py1)

        # 4. Title block stamp (bottom-left)
        c.setFillColorRGB(0.15, 0.20, 0.28)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(14, 12, f"{s['name']} | FFL {elev_m:+.2f}m | Cut +{cut_offset_m:.1f}m | Scale 1:{round(mpp * 2.0 * 72.0 / 0.0254)}")

        c.showPage()
        c.save()
        pdf_bytes = buf.getvalue()

        pdf_path: str | None = None
        if source_dir is not None:
            source_dir.mkdir(parents=True, exist_ok=True)
            out_pdf = source_dir / sid
            atomic_write(out_pdf, pdf_bytes)
            pdf_path = str(out_pdf)

        results.append(
            {
                "sheet_id": sid,
                "floor_index": idx,
                "name": s["name"],
                "pdf_path": pdf_path,
                "pdf_bytes": pdf_bytes,
                "w_pt": w_pt,
                "h_pt": h_pt,
                "w_px": w_px,
                "h_px": h_px,
                "meters_per_pixel": mpp,
            }
        )

    if register_project_id is not None and results:
        _register_cut_sheets_in_annotations(register_project_id, results)

    arch_result.floor_cuts = [
        {k: v for k, v in r.items() if k != "pdf_bytes"} for r in results
    ]
    return results


def _register_cut_sheets_in_annotations(project_id: str, cut_results: Sequence[Mapping[str, Any]]) -> None:
    """Register generated 2D cut PDFs in ``annotations.json`` ``sheets`` with calibrated ``units_per_px``."""
    import mep_estimating_bridge as bridge

    with project_write_lock(project_id):
        ann = bridge.read_project_annotations(project_id)
        sheets = list(ann.get("sheets") or [])
        by_id = {s.get("sheet_id"): idx for idx, s in enumerate(sheets) if isinstance(s, Mapping) and s.get("sheet_id")}
        for r in cut_results:
            sid = str(r["sheet_id"])
            upp = float(r["meters_per_pixel"]) / M_PER_FT
            entry = {
                "sheet_id": sid,
                "label": f"{r['name']} (IFC Cut +1.2m)",
                "page_label": str(r["name"]),
                "units_per_px": upp,
                "source": "ifc_floor_cut",
            }
            if sid in by_id:
                sheets[by_id[sid]] = {**sheets[by_id[sid]], **entry}
            else:
                by_id[sid] = len(sheets)
                sheets.append(entry)
        ann["sheets"] = sheets
        bridge._write_project_annotations_locked(project_id, ann)
