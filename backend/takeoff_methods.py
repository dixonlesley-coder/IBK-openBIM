"""The measuring methods the assistant loads on demand (agent tool takeoff_method), one per kind of takeoff.

The doctrine is at its size budget and the model is a small one: it follows tools better than prose. So the full method
for tracing floors, wall tile and base lives here and comes back as a tool result when the assistant starts that kind
of work; the doctrine keeps a one-line pointer. The method is general estimating practice (wall faces, doors on the
wall line, casework never deducted, base as open runs, every shape checked on an overlay), written from an expert
estimator's rulebook (2026-09-28) and the 2026-11-05 new-customer run, where the automatic floor model's rooms were off by
up to 73% per finish and a finish plan with tag boxes and no room numbers lost a whole room.

What differs from one contractor to the next is NOT written here as fact: it comes from the company's Settings
(settings.py: base_behind_appliances, wall_tile_top_trim, transition_sticks) and is stated as that company's rule.
No prices, waste or scope rules of any one company.
"""
from __future__ import annotations

KINDS = ("floor", "wall_tile", "base", "doors_windows", "masonry_walls", "structural_boq", "general")

_FLOOR = """\
# FLOOR AREAS: trace from the drawing's own wall linework
When the floor model is running, floor_takeoff may FIND rooms and candidates; it never decides their shape. When it is \
not, every room is found on the plan (reconcile_rooms, find_text) and traced; never mention the model to the person. Every room shape you \
propose or keep must sit on the drawn wall faces. Never use flood fill to make a takeoff shape (trace_room, \
detect_rooms, One-Click, the cells / fills / net engines): they trace around door swings and hatch.
Per room, one region (a unit, a wing, a cluster) at a time:
1. FIND: find_text the room number or name, or the finish tag (FT-1) where the finish plan has tag boxes and no room \
numbers; then get_sheet_image with a tight crop around it. A room the floor model missed is still a room: trace it.
2. READ THE WALLS: get_sheet_vectors on the same tight crop with min_width_pt 0.5 (drops hatch). Its numbers are in \
the verts_norm frame: copy them verbatim, never convert.
3. BUILD the polygon on the INNERMOST wall faces; every vertex on a wall-face line:
   - cross doors and cased openings on the wall centerline, so both rooms share that edge;
   - run straight past windows; wrap columns, chases and wall stubs;
   - never follow hatch, casework, fixtures, a door leaf or its swing; the floor runs under cabinets, vanities and \
fixtures to the wall (casework is never a deduction);
   - grid images are for reading dimensions, never for placing vertices.
4. PROPOSE: propose_floor_from_walls, one shape per room, under the room's finish condition, label "101 OFFICE - FT-1". \
A floor-model room already pencil on the canvas is reshaped in place with revise_proposal (many in ONE call), never \
proposed twice.
5. VERIFY: get_sheet_image on the same crop with overlay:true. Every edge must sit on a wall face. Fix with \
revise_proposal before the next room. The server lists sides off the faces (off_sides, or the review's off_wall_faces) \
with suggested_verts where a face lies close beside: check and use them.
LARGE OPEN AREAS (dining, service, sales floor, open office; rooms open to each other; the floor model's rooms bad or \
missing): trace_open_area with the room's name (label) or a seed_norm on its floor. The server walks the wall faces by \
these same rules and returns one outline; areas open to each other come back as one: split it by the finish plan's \
GRAPHICS, its floor-pattern extents (split_by_hatch, with split_hatch_sheet_id = the finish plan when it is another \
sheet; never by its text), or along the drawn finish line (split_lines_norm), exclude rooms by others (exclude_labels), then \
propose:true under the finish condition(s). An open sweep, a glazed front or no partitions is never a reason to stop. \
It is a helper, never the only path: when it comes back escaped (after one boundaries_norm retry), on_wall twice, with \
area.check, or with an outline far smaller than the room on the plan, trace that area's rooms one by one by steps 1-5.
FINISH BOUNDARIES, in order of authority: (1) a floor pattern plan's hatch extents keyed to its legend; (2) transition \
lines with finish markers ("LVT1 / CPT3" arrows): the line is the border, solve it from the markers, do not ask; \
(3) wall faces.
Unit plans: one shape per room, times N on the condition (set_multiplier), never duplicated shapes. A room drawn with \
2-3 tile sizes: measure the module off the hatch and split by area share, and say so. A room the documents give no \
finish for is still traced (UNASSIGNED FINISH) and reported; its finish is never guessed."""

# The whole-sheet bar an estimator accepts traced floors at, from the 11-07 traced-takeoff runs (100-420 rooms per sheet,
# every room filled, zero overlaps): the spline-traced-takeoff skill Claude and Codex trace with. Part of every floor
# method since 2026-11-08 (it was Flooring-suite only, and the General-suite sandbox demo never got it).
_FLOORING_SUITE = """\
# FLOORING SUITE: every room on the sheet, the whole sheet, then check it
FILL every real room inside the building, each its own shape: every room of a unit (living, kitchen, each bedroom, \
bath, each closet, the mech / laundry / water-heater closet); each shower stall, closed at its curb line (read hairline \
curbs with min_width_pt 0), and each tub alcove (a roll-in shower with no curb stays in the bath, labelled so); stairs \
to the inner face of the stair wall; elevator lobbies; mech and electrical rooms; rooms marked NIC or by others \
(labelled so: the estimator removes them, you never skip them); balconies and patios inside the railing, labelled \
BALCONY. A room the documents give no finish for is still traced, under an UNASSIGNED FINISH condition, and reported; \
never guess its finish.
LEAVE OUT wall thickness, chases, shafts, walled boxes with no door, elevator shafts and pits, trash chutes, courtyards \
open to the sky, the void of an area marked VOID / OPEN TO BELOW or stairwell on an upper floor, porches, breezeways and canopies outside \
the exterior walls, and everything outside the building. A double-height room is floor on its own level. On metric drawings, preserve printed metric units (never assume imperial defaults).
SPLIT only where something is drawn: a door, a wall end, a finish line or a hatch edge. Kitchen and living split at a \
drawn finish line, else they stay one open area. A corridor split at a junction with nothing drawn runs on the \
extension of the adjoining wall face: say so. A room cut by the drawing's crop line stops at that line, labelled "cut at \
view edge". A room inside another room's outline (an island in a corridor ring) gets a matching measure_role deduct \
shape.
EACH UNIT FROM ITS OWN LINES: when the plan draws every unit, trace every unit. Units mirror and differ by inches: never \
copy or shift one unit's corners onto another. set_multiplier is only for a typical plan drawn once for N units.
WALL LINES: start get_sheet_vectors at min_width_pt 0.5; walls back empty, retry at 0.3, then 0.2 (1/16" sheets); \
heavy-wall sheets read at 1.0. A crop that comes back truncated: halve it.
BATCHES: propose 5-15 rooms per propose_floor_from_walls call, overlay-check that region, fix it, then the next batch. \
Never stack a correction on a bad shape: withdraw_proposal it and propose the fix. A propose that timed out may have \
landed: read get_annotations for the sheet before any retry.
THE WHOLE SHEET: finish every floor plan on the sheet (a page can hold two levels; skip RCPs, enlarged plans, key \
plans, schedules and the title block) before you report it; a half-traced sheet reads as incomplete. Then one \
full-sheet overlay: every room filled.
SHEET CHECK before you report: the sheet's total traced SF; no two shapes overlapping (an island and its deduct are \
fine); and where the sheet has a floor-area table, net traced SF against its gross (typically 85-92% for hotels and \
multifamily; read the table's figure exactly). Report rooms, SF, what you left out and every judgment call (open areas \
merged, splits with no drawn line, unlabelled rooms filled, room names inferred)."""

# Doors & windows and every other takeoff: the same discipline as the traced floor method (the spline-traced-takeoff
# skill Claude and Codex work by; owner 2026-11-08: "people should be able to utilize the assistant for windows and
# doors and for general takeoffs utilizing the same skill ... not limited to flooring"): the one-call tool does the
# counting, then the WHOLE set is checked with eyes on every result, misses are fixed, totals are reconciled, and the
# report names every judgment call.
_DOORS_WINDOWS = """\
# DOORS & WINDOWS: the schedule against the plans, every opening, then check it
1. RUN doors_windows_takeoff once (no sheet_id: the server finds every plan sheet). It reads the door and window \
schedules, matches each row to its tag on the plans and puts one pencil count marker at each located tag.
2. THE WHOLE SET: every plan sheet that draws doors or windows (each level, each building, enlarged plans only where \
the main plan does not show the tag). A scheduled door found on no plan is not done until you have looked for it.
3. LOOK at the markers: get_sheet_image overlay:true on each plan, region by region (crops of a few rooms, px 1400+). \
Every marker sits on its tag; every door swing and window in the walls has a marker. A tag the server missed (rotated, \
leader-lined, in a cloud, an unusual font): find_text it, then propose_takeoff a measure_role count marker at the tag \
under its type's condition. A marker on something that is not that opening: withdraw_proposal it with the reason.
4. RESOLVE every needs_you row, do not just list it: a door number on the schedule and on no plan (find_text it on \
every sheet; a demolition plan or an existing door says so in the schedule); a plan tag with no schedule row (read the \
tag again on a tight crop: 101A vs 1O1A); window counts that differ from the schedule QTY (count the tags on the \
elevations too). Only what the documents cannot answer stays open, with both citations.
5. NO SCHEDULE: count doors from the swings drawn on the plans by leaf width and type (single, pair, sliding, \
overhead, by others), windows from their tags or the glass drawn in the walls; check CAD vector exterior glazing bands \
when schedules or BIM miss bays, and check each region on an overlay. Exclude existing/demo/NIC doors and windows from new-work totals (list them separately).
6. RECONCILE: the count per type against the schedule (or the plan count when there is none); frames per frame type; \
hardware sets with their items as printed (a set the drawings do not print is in the specification: say so).
REPORT counts per door type and size and per window type with the schedule citation, frames, hardware sets, install \
items, what you added or removed (existing/demo/NIC excluded), and what stays open. Never call it complete while a scheduled opening is \
unlocated or a plan tag unmatched."""

_GENERAL = """\
# ANY OTHER TAKEOFF (counts, lines, areas): the same bar as a traced floor takeoff
SCOPE FROM THE DOCUMENTS: read what is to be measured before measuring: the schedule (query_table), the legend symbol, \
the specification section, the keynotes. Name the unit (EA, LF, SF) and the condition per type from those rows.
SHEET DISCIPLINE PREFIXES: match multi-letter MEP/Indonesian sheet prefixes (`LIFT`, `AC`/`HVAC`, `CWS`/`HWS`/`SWP`/`RWP`/`WWP`/`LPG`, `CCTV`/`IP`/`PA`/`TS`/`TV`, `SLD`/`FF`/`FA`/`FH`) before single-letter US NCS fallbacks so Lift/ELV/Plumbing/Fire sheets are never misclassified as Landscape/Interiors/Structural, and disambiguate `SS` (sound/Tata Suara), `D` (WiFi/LAN/data), and `CC` (CCTV/security) by sheet title.
CAD SHEET SPLITTING & NUMBERS: bare AutoCAD default `Layout1`/`Layout2` stubs (paper canvas viewport + 1 bare model viewport with no Paper Space title block) must fall back to Model-Space `model_frames` splitting (dropping outer non-title-block grouping boxes that enclose multiple KOP frames); 3-decimal survey/manhole elevations (e.g. `MH 217.743`) and month+year date tokens (`OKT 2026`, `NOV 2026`) are never sheet numbers.
MEP TAKEOFF GUARDRAILS: cross-check typical room/villa multipliers against electrical and HVAC Single Line Diagrams (SLDs) rather than assuming uniform counts; preserve exact `CAD 1:1` (mm) scale over `144 px/in` PDF-DPI estimates on `model_frames` CAD sheets; persist explicit or buildup estimate quantities using native `basis: "manual"` with `manual_qty` and `basis_qty` so committed Estimate lines never show `Needs quantity`; avoid double-pricing companion `titik`/point installation items against measured linear branch cables; always capture `TRAY ELEKTRONIK` (ELV/Electronics cable trays) separately from Electrical trays so it is never dropped between trades; count unlabelled CAD blocks/geometry (not just text callouts) for site/storm elements such as `Sumur Resapan`, area drains, and garden drains; check pool pump room sheets for dedicated exhaust fans/ducts while verifying duty+standby vs single pump/filter per pool schematic instead of assuming 1+1 everywhere. On 2D MEP plan takeoffs, horizontal polylines do not capture `Δz`; explicitly add vertical shaft risers (from riser schematics × floor-to-floor height), vertical cable trays/ladders, and vertical drops/chases to panels, fixtures, switches, sockets, sprinkler heads, and AC condenser decks, recording the horizontal + vertical basis in `qty_note`.
THE ONE-CALL TOOL FIRST when the trade has one: trade_takeoff (plumbing, lighting, air devices: schedule marks on the \
plans), count_takeoff (a schedule's marks on one sheet), symbol_sweep seeded on the legend symbol then \
propose_symbol_count (untagged devices), ceiling_takeoff (ceilings per type and height, after the rooms), \
framing_takeoff (walls per type), wall_finish_takeoff (wall finishes per room), list_systems / measure_systems (drawn \
pipe, conduit, duct by system and size). Its withheld and needs_you rows are the work, not a footnote.
MEASURE FROM THE DRAWING'S OWN LINES: counts sit on the symbol or tag; lines run on the drawn line (get_sheet_vectors, \
trace_line); areas are traced from wall faces or the drawn boundary (propose_floor_from_walls, trace_open_area). \
Never flood fill, never guess from a grid, never copy one unit onto another.
CANONICAL ROLES & FINISH NAMES: always emit canonical `measure_role` values (`floor_area`, `deduct`, `linear`, `surface_area`, `count` — never `"area"`), and store finish material names in the condition `buildup` / `name`.
THE WHOLE SET: every sheet that shows the scope (each level, each building); skip details, sections and enlarged views \
that repeat a plan. Batches of a region at a time.
LOOK AT EVERY BATCH: get_sheet_image overlay:true on a tight crop of the region. Every marker on its symbol, every run on \
its line, every area on its faces; nothing missed in the region. Fix before the next region (propose_takeoff a missed \
count or run, revise_proposal a shape off its lines, withdraw_proposal a wrong one with the reason, then propose the \
fix; never stack a fix on a bad shape).
RECONCILE: totals per type against the schedule QTY or the legend count where the documents give one; the same type \
counted once (no duplicates across sheets or overlapping views). Always run `list_overlaps` and judge/trim real double counts yourself (mark genuinely intentional pairs via `review_overlap` with a reason; opposite interior faces of a shared wall between adjacent rooms are NOT double counts for paint/tile, whereas overlapping collinear masonry walls ARE real duplicates to trim). Exclude VOID / OPEN TO BELOW / stairwells / shafts from ceilings & floors; distinguish clear below-beam height (`story_h - beam_drop`) for masonry vs ceiling height for paint vs parapet height (`~1.1 m`) on roof/dak beton. Waterproofing applies only to wet rooms, balconies, and flat concrete roof decks (`DAK BETON`) — never pitched/metal roofing (`Spandek`/`Galvalume`); keep `Gravel / Drainage Cell` (`Batu Split + Drainage Cell`) and `Floor Hardener` under their own separate conditions. Separate net theoretical quantities from allowances (waste, laps/hooks, connection plates).
REPORT the quantity per type with its source (schedule row, legend, spec section), deductions (openings, columns), what you left out and why (by \
others, NIC, existing/demo, cantilevered curbs/fins), every judgment call, and what the documents leave open (raise_decision with both citations). \
Never call it complete while part of a sheet is unmeasured."""

_WALL_TILE = """\
# WALL TILE AND WALL FINISHES
- DRAWN ON INTERIOR ELEVATIONS (a tile face to a finish line, a wainscot, a lavatory wall): measure it ON the elevation \
sheet with elevation_wall_area. An elevation has no rooms and needs none: never refuse it for that, and never send \
drawn extents to an RFI. Step 1 (condition only) finds the whole tiled field of EVERY view a tag points into (the \
drawn coursing to the top-of-tile line, the top of base, around openings) with SF per view; step 2 passes every view's \
faces as regions with propose:true, label the view, citation sheet and view (an outline of your own: corners from \
get_sheet_vectors). Report each view's SF, never one view as the finish. A face already drawn is revised in place \
(replaces + reason), never re-drawn on a later turn. That is height x run at the ELEVATION's own scale (its view title's): if the sheet has no scale, offer \
that scale to the person first. Never measure an elevation at the plan's scale or draw wall area on the floor plan.
- WHEN THE ELEVATION'S FACES DO NOT CLOSE (open edges, faces stopping short of the dimensioned tile line, no field found) but the views dimension the tile line (4'-0\" on every wall): never stop there. In the same turn take that code off the floor plan's rooms with wall_finish_takeoff (sheet_id: the plan sheet, only_codes: [the code]): it reads each room's interior elevations itself and runs the tile round the room at the height that room's views dimension (the most common one where they differ, said). Say which way it was measured and cite the dimension.
- "Wall tile" means EVERY wall tile code the documents give those rooms (a field tile and the accent behind the lavatory mirror): take each, never just the first. Detect wet rooms by BOTH room name AND wet-area floor finish tags (e.g., 30x30 anti-slip ceramic), and include interior toilet cubicle partitions (both faces) for wet-area wall tile. A code on ONE wall only (tile behind a mirror) or accent/feature stone is measured on its elevation, never wrapped around 100% of a room perimeter without flagging an elevation confirmation; wall_finish_takeoff names that wall and its side on the plan (from the plan's elevation callouts, never by assuming north is up). Deduct both door/window openings and structural column intersections (1D interval overlap per wall; never double-deduct split walls). Paint above the tile only when asked.
- Wall tile runs down to the floor behind cabinets and vanities (casework is never a deduction): read the elevations.
- A height the documents give for whole rooms ("WT5 to 6'-8\\" ALL 4 WALLS", a schedule column): wall_finish_takeoff \
codes[] with height_ft, rooms and citation, on the floor plan whose rooms are drawn.
- {top_trim}
- One condition per finish code; the person's own statement of a quantity goes in with propose_quantity_edit."""

_MASONRY_WALLS = """\
# MASONRY & AAC WALLS: clear below-beam heights, column/opening deductions, core envelope
- HEIGHTS: use clear below-beam height (`story_h - beam_drop`) for masonry infill walls — distinct from ceiling height for paint and parapet height (`~1.1 m`) on roof / dak beton.
- DEDUCTIONS: deduct BOTH door/window openings (including CAD vector exterior glazing bands when schedules or BIM miss bays) AND structural column intersections via 1D interval overlap per wall. Never double-deduct split walls; never generate lintels for columns.
- ENVELOPE & EXCLUSIONS: measure core grid envelope walls only; exclude cantilevered concrete balcony/planter curbs, facade fins, interior catwalk guardrails, and existing/demo/NIC partitions from AAC masonry. Always run `list_overlaps` and trim/remove any collinear overlapping masonry wall duplicates yourself before finalizing.
- OUTPUT ROWS: report AAC block / mortar / plaster / skim-coat / lintel / Kolom Praktis (KP) / Balok Praktis (BP) rows clearly, separating net theoretical area/volume from waste allowances and noting any unverified beam drops or opening heights.
- PRACTICAL CONFINEMENT (SNI / Indonesian masonry):
  * Kolom Praktis (KP): merge collinear split wall segments first, then place at wall corners, T-junctions, free ends, wide opening jambs (>= 2.0 m when unbraced), and subdivide only unbraced spans between structural columns / corners / T-junctions at spacing <= 3.5 m (panel <= 12 m² / H), skipping any point within 0.55 m of a structural column (K1/K2). Dimensional check: `Area ÷ 12` is panel COUNT, NOT linear meters — vertical KP in m' MUST multiply by wall height H (`Area ÷ 12 × H`); flag BOQs where KP (m') ≈ `Area ÷ 12`.
  * Balok Lintel (BL): `opening width + 2 × 0.20 m` bearing on non-full-height doors/windows (skip full-height openings & columns).
  * Balok Praktis / Ring Balok (BP): horizontal tie beams along masonry walls taller than 3.0 m are included by default (m'), while parapet coping/ring beams are NOT assumed by default — auto-detect from the project's structural & architectural detail drawings (ON when drawings explicitly call out a parapet practical/ring/coping beam, OFF when drawings show an RC parapet such as M8-150 / Lisplang Beton or plain masonry parapet with no top beam)."""

_STRUCTURAL_BOQ = """\
# STRUCTURAL BOQ: RC joint deductions, stirrup legs, sanity checks, steel specs
- RC JOINTS & STIRRUPS: apply RC beam-column joint deductions so concrete volume is never double-counted; account for compound stirrup legs (inner/outer ties and hooks) separately from main longitudinal bars.
- NET VS ALLOWANCES: separate net theoretical rebar/concrete/steel quantities from allowances (laps, hooks, waste, steel connection plates) for apples-to-apples BOQ reconciliation.
- SANITY CHECKS: verify pilecap and footing volumes against `footprint x depth` to catch 8x-10x decimal typos immediately.
- STEEL SECTIONS: verify exact steel section specs against schedules/drawings (e.g. flag `CNP 200x3.2` vs `C-150x2.3` mismatches) and report every discrepancy explicitly.
- BOQ LINE STRUCTURE, LEAN CONCRETE (LC) & SOIL EXCAVATION: break out every structural RC member under 1 parent header into indented `Rebar (kg)` → `Concrete (m³)` → `Formwork (m²)` sub-rows. Always classify footings, pile caps, and tie beams/sloof under `Foundation / Substructure` (never elevated floors). Include **Lean Concrete / Lantai Kerja (`LC`, `m³`)** ONLY for ground-floor, basement, and substructure elements (footings, pile caps, tie beams/sloof, and ground/basement slabs-on-grade — never elevated slabs) at the thickness stated in structural detail drawings (default `50 mm`, `K-100 / B0`), and include **Soil Excavation / Galian Tanah (`m³`)** for footings/pile caps and tie beams/sloof using drawing-verified pit/trench depth and side working clearance (keeping bulk site Cut & Fill separate).
- FOUNDATION PILES (`bored_pile` / `driven_pile`) & DISCREPANCIES: extract cast-in-place `bored_pile` (Strauss / Bored Pile: `ØD`, `L`, longitudinal + spiral rebar `kg`, drilling `m'`, cast-in-place concrete `m³`, zero formwork/LC/excavation) and precast `driven_pile` (Mini / Spun Pile: `WxH` or `ØD`, `L`, supply & driving `m'`), always under `Foundation / Substructure`. Cross-check total pile count against pile caps (`PC2×2 + PC3×3 + PC4×4`, etc.) and raise a cited multiple-choice Question in the Questions tab whenever foundation drawings conflict on pile type (e.g. Strauss/Bored Pile vs Precast Mini Pile)."""

_BASE = """\
# BASE AND TRANSITIONS
- BASE = open linear runs on the room's wall faces, with real gaps at doors, cased openings, cabinet boxes, shower \
edges and open sides; {appliances}. Never a closed ring with an LF allowance subtracted.
- derive_base (include_pencil:true) derives the runs from the rooms; check them on a get_sheet_image overlay and fix a \
run with revise_proposal (its points on the wall faces). Base follows the floor shapes, so trace the floors first.
- TRANSITIONS = 2-point linears across the door or opening where two finishes meet (derive_transitions, \
skip_existing:true). {sticks}"""

_TRIM = {
    "each_field": "This company's rule (Settings): every wall-tile field gets a top trim or edge LF along its top edge; "
                  "take it with the field.",
    "when_specified": "A top trim or edge profile is taken (LF along the field's top edge) where the documents call for one; "
                      "otherwise say none is shown.",
}
_APPLIANCES = {
    "run": "base continues behind appliances (this company's rule, Settings)",
    "gap": "base stops at appliances (this company's rule, Settings)",
    "": "base behind appliances follows the documents; say which way you carried it",
}
_STICKS = {
    "per_doorway": "This company buys each doorway threshold as its own whole stick(s) (transition_sticks per_doorway).",
    "pooled": "Transition LF is pooled into whole sticks (transition_sticks pooled) unless the person says otherwise.",
}


def method(kind: str, company: dict | None = None, suite: str | None = None) -> dict:
    """{kind, method, company_rules} for one kind of takeoff; ValueError for an unknown kind. ``company`` is the company's
    Settings (settings.get_settings()); its rules are named as the company's, never as general practice. ``suite`` is the
    project's suite profile (suite_scope.project_profile): the Flooring suite's floor method adds _FLOORING_SUITE."""
    company = company or {}
    kind = str(kind or "").strip().lower().replace("-", "_").replace(" ", "_")
    kind = {"floors": "floor", "flooring": "floor", "room": "floor", "rooms": "floor", "wall": "wall_tile",
            "walls": "wall_tile", "wall_finish": "wall_tile", "tile": "wall_tile", "elevation": "wall_tile",
            "transitions": "base", "transition": "base", "doors": "doors_windows", "door": "doors_windows",
            "windows": "doors_windows", "window": "doors_windows", "openings": "doors_windows",
            "doors_and_windows": "doors_windows", "frames": "doors_windows", "hardware": "doors_windows",
            "count": "general", "counts": "general", "other": "general", "any": "general", "linear": "general",
            "area": "general", "ceilings": "general", "ceiling": "general", "plumbing": "general",
            "electrical": "general", "mechanical": "general", "framing": "general", "paint": "general",
            "masonry": "masonry_walls", "aac": "masonry_walls", "block": "masonry_walls", "brick": "masonry_walls",
            "structural": "structural_boq", "structure": "structural_boq", "rebar": "structural_boq",
            "concrete": "structural_boq", "steel": "structural_boq", "boq": "structural_boq"}.get(kind, kind)
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    trim = str(company.get("wall_tile_top_trim") or "when_specified")
    appliances = str(company.get("base_behind_appliances") or "")
    sticks = str(company.get("transition_sticks") or "pooled")
    rules = {}
    if kind == "floor":
        # Every floor takeoff gets the whole-sheet traced bar, whatever suite is active (2026-11-08: the sandbox demo opens
        # on General, so a visitor's floor takeoff never got it and traced like a draft; owner: "give it the skills you
        # and codex have")
        text = _FLOOR + "\n\n" + _FLOORING_SUITE
    elif kind == "doors_windows":
        text = _DOORS_WINDOWS
    elif kind == "masonry_walls":
        text = _MASONRY_WALLS
    elif kind == "structural_boq":
        text = _STRUCTURAL_BOQ
    elif kind == "general":
        text = _GENERAL
    elif kind == "wall_tile":
        text = _WALL_TILE.replace("{top_trim}", _TRIM.get(trim, _TRIM["when_specified"]))
        rules["wall_tile_top_trim"] = trim
    else:
        text = (_BASE.replace("{appliances}", _APPLIANCES.get(appliances, _APPLIANCES[""]))
                .replace("{sticks}", _STICKS.get(sticks, _STICKS["pooled"])))
        rules.update(base_behind_appliances=appliances or "documents", transition_sticks=sticks)
    return {"kind": kind, "method": text, "company_rules": rules,
            "note": "Follow this method for every shape of this kind in this conversation; no need to load it again."}
