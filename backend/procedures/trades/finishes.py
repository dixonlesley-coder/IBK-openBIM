"""Interior finishes: floors (finish + base + transitions), wall finishes, framing / drywall, ceilings, paint."""
from ..spec import TradeSpec

_NOT_FLOOR_BASE = (r"REFLECTED|\bRCP\b|DEMO|ENLARGED|\bPOWER\b|LIGHTING|ELECTRICAL|PLUMBING|MECHANICAL|HVAC|FRAMING|"
                    r"FOUNDATION|\bSITE\b|\bBLOK\s+PLAN\b|FURNITURE|\bTANGGA\b|^\s*CEILING|\bCEILING\s+(?:FINISH\s+)?PLANS?\b|"
                    r"ELEVATION|TAMPAK|SECTION|POTONGAN|DETAIL|KUSEN|PLAFOND?")
_NOT_FLOOR = r"\bROOF\b|\bATAP\b|" + _NOT_FLOOR_BASE
# Allow A5-006 ("DENAH FINISHING LANTAI, LANTAI ATAP") for floors and A6-006 ("DENAH FINISHING DINDING, ATAP") for walls/paint,
# while preventing floors from matching FINISHING DINDING and walls/paint from matching FINISHING LANTAI.
_NOT_FLOOR_FINISH = (r"^(?![\s\S]*\bFINISHING\s+LANTAI\b)[\s\S]*\b(?:ROOF|ATAP)\b|\bFINISHING\s+DINDING\b|"
                     + _NOT_FLOOR_BASE)
_NOT_WALL_FINISH = (r"^(?![\s\S]*\bFINISHING\s+DINDING\b)[\s\S]*\b(?:ROOF|ATAP)\b|\bFINISHING\s+LANTAI\b|"
                    + _NOT_FLOOR_BASE)
_FLOOR_PLAN = (r"\bFLOOR\b.*\bPLAN|\bFINISH\s+PLANS?\b|\bFINISH\s+(?:SCHEDULE\s+)?AND\s+FINISH\b|"
               r"\bDENAH\s+(?:LANTAI|FINISHING\s+LANTAI|FINISHING\s+DINDING|R\.\s*MEP)\b|"
               r"\bLANTAI\s+(?:LOWER\s+GROUND|UPPER\s+GROUND|GROUND|DASAR|MEZZANIN\w*|MEP|\d)\b|"
               r"\bFINISHING\s+(?:LANTAI|DINDING)\b")
_FLOOR_FINISH_PLAN = (r"\bFLOOR\b.*\bPLAN|\bFINISH\s+PLANS?\b|\bFINISH\s+(?:SCHEDULE\s+)?AND\s+FINISH\b|"
                      r"\bDENAH\s+(?:LANTAI|FINISHING\s+LANTAI|R\.\s*MEP)\b|"
                      r"\bLANTAI\s+(?:LOWER\s+GROUND|UPPER\s+GROUND|GROUND|DASAR|MEZZANIN\w*|MEP|\d)\b|"
                      r"\bFINISHING\s+LANTAI\b")
_WALL_FINISH_PLAN = (r"\bFLOOR\b.*\bPLAN|\bFINISH\s+PLANS?\b|\bFINISH\s+(?:SCHEDULE\s+)?AND\s+FINISH\b|"
                     r"\bDENAH\s+(?:LANTAI|FINISHING\s+DINDING|R\.\s*MEP)\b|"
                     r"\bLANTAI\s+(?:LOWER\s+GROUND|UPPER\s+GROUND|GROUND|DASAR|MEZZANIN\w*|MEP|\d)\b|"
                     r"\bFINISHING\s+DINDING\b")

FLOORS = TradeSpec(
    name="floors", label="floor finishes", aliases=("floor", "flooring", "floor_finishes", "floor_areas", "base",
                                                     "transitions"),
    families=("floor",), schedule_kinds=("room_finish", "material"), legend_kinds=("hatch",),
    legend_title=r"FLOOR|FINISH", title_any=_FLOOR_FINISH_PLAN, title_not=_NOT_FLOOR_FINISH, prefer=r"FINISH\s+PLAN|FINISHING\s+LANTAI",
    one_per_level=True, measure="floor_takeoff", measure_kind="area",
    assign=("scope_key", "label_code", "room_finish", "callout", "hatch", "tool"),
    quantity=("waste", "base", "transitions"),
    reconcile=("rows_without_quantity", "quantity_without_row", "rooms_without_finish", "printed_vs_measured"))

WALLS = TradeSpec(
    name="walls", label="wall finishes", condition_trade="wall finishes", package_trade="wall_finish", also_trades=("drywall", "wall_finish"),
    aliases=("wall_finishes", "wall_finish", "wallcovering", "wall_tile"),
    families=("wall",), schedule_kinds=("room_finish", "material"),
    code_not=r"\bPAINT\b|\bPT-?\d|\bCAT\b|KAMPROT|DECORSHIELD|DECORLOTUS|WEATHERCOAT|DECOR\s+DAE|PROPAN|MOWILEX",
    title_any=_WALL_FINISH_PLAN, title_not=_NOT_WALL_FINISH, prefer=r"FINISH\s+PLAN|FINISHING\s+DINDING", one_per_level=True,
    measure="tool_sheet", measure_args={"tool": "wall_finish_takeoff", "rooms_first": True}, measure_kind="area",
    assign=("room_finish", "tool"), quantity=("openings", "waste"),
    reconcile=("rows_without_quantity", "quantity_without_row", "rooms_without_finish"))

FRAMING = TradeSpec(
    name="framing", label="framing and drywall", condition_trade="framing", package_trade="framing",
    aliases=("drywall", "partitions", "studs", "wall_types", "gypsum_board"),
    families=("wall",), schedule_kinds=("wall_type",), legend_kinds=("walltype",),
    title_any=r"\bFLOOR\b.*\bPLAN|PARTITION|CONSTRUCTION\s+PLAN|\bWALL\b.*\bPLAN|\bDENAH\s+LANTAI\b|\bFINISHING\s+DINDING\b|\bDINDING\b", title_not=_NOT_FLOOR.replace("FRAMING|", ""),
    prefer=r"PARTITION|CONSTRUCTION", one_per_level=True,
    measure="tool_sheet", measure_args={"tool": "framing_takeoff", "args": {"propose": True}}, measure_kind="linear",
    assign=("mark", "tool"), quantity=("both_faces", "waste"), params={"faces_default": 2},
    reconcile=("rows_without_quantity", "quantity_without_row"))

CEILINGS = TradeSpec(
    name="ceilings", label="ceilings", condition_trade="ceiling", package_trade="ceiling",
    # the app books an ACT-x condition as "acoustical ceiling" (otprofile.PREFIX_TRADES): those are this trade's too
    also_trades=("acoustical ceiling", "acoustical_ceilings", "act"),
    aliases=("ceiling", "act", "acoustical_ceilings", "rcp"),
    families=("ceiling",), schedule_kinds=("room_finish", "ceiling", "material"), legend_kinds=("ceiling", "hatch"),
    legend_title=r"CEILING|RCP|REFLECTED|PLAFOND?", title_any=_FLOOR_PLAN + r"|REFLECTED|\bRCP\b|CEILING\s+PLAN|\bPLAFOND?\b",
    title_not=r"\bROOF\b|\bATAP\b|DEMO|\bPOWER\b|ELECTRICAL|PLUMBING|MECHANICAL|ELEVATION|TAMPAK|SECTION|POTONGAN|DETAIL|FURNITURE|\bSITE\b|\bBLOK\s+PLAN\b",
    prefer=_FLOOR_PLAN, one_per_level=True,
    measure="tool_sheet", measure_args={"tool": "ceiling_takeoff", "rooms_first": True}, measure_kind="area",
    assign=("room_finish", "hatch", "tool"), quantity=("waste",),
    reconcile=("rows_without_quantity", "quantity_without_row", "rooms_without_finish"))

PAINT = TradeSpec(
    name="paint", label="paint (walls and painter trim)", condition_trade="paint", package_trade="paint",
    aliases=("painting", "painter", "painter_trim", "coatings"),
    families=("paint",), schedule_kinds=("room_finish", "material", "door"),
    code_words=r"\bPAINT\b|\bPT-?\d|\bCAT\b|COATING|KAMPROT|DECORSHIELD|DECORLOTUS|WEATHERCOAT|DECOR\s+DAE|PROPAN|MOWILEX|DULUX|JOTUN|NIPPON",
    code_not=r"\bPINTU\b|\bDOOR\b|ANDESIT|CERAMIC|KERAMIK|TILE|30\s*[x×]\s*60",
    title_any=_WALL_FINISH_PLAN, title_not=_NOT_WALL_FINISH, prefer=r"FINISH\s+PLAN|FINISHING\s+DINDING", one_per_level=True,
    measure="composite", measure_args={"parts": [["tool_sheet", {"tool": "wall_finish_takeoff", "rooms_first": True}],
                                                 ["tool_job", {"tool": "painter_trim_takeoff"}]]},
    measure_kind="area", assign=("room_finish", "tool"), quantity=("openings", "trim_lf", "waste"),
    reconcile=("rows_without_quantity", "quantity_without_row", "rooms_without_finish"))

SPECS = (FLOORS, WALLS, FRAMING, CEILINGS, PAINT)
