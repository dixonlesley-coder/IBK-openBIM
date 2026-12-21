"""Concrete (slabs, footings, walls by area and volume; rebar unresolved unless scheduled), masonry (wall area by
type, openings deducted), structural / miscellaneous steel (counts and lengths from schedules)."""
from ..spec import TradeSpec

CONCRETE = TradeSpec(
    name="concrete", label="concrete", condition_trade="concrete", package_trade="concrete",
    aliases=("structural", "slabs", "footings", "foundations", "cast_in_place"),
    code_words=r"\bSLAB|\bSOG\b|FOOTING|\bFTG|\bF-?\d+\b|PIER|GRADE\s+BEAM|\bGB-?\d|CONC|PILE\s+CAP|STEM\s+WALL",
    code_not=r"\bREBAR|REINF", disciplines=("structural",), title_any=r"FOUNDATION|SLAB|\bPLAN\b|\bDENAH\b|\bPONDASI\b|\bPELAT\b|\bSLOOF\b",
    title_not=r"ROOF\s+FRAMING|DETAIL|SCHEDULE|SECTION|POTONGAN", measure="pours", measure_kind="volume",
    assign=("mark", "tool", "single_code"), quantity=("volume", "waste"),
    params={"rebar": "unresolved unless a rebar schedule gives it"},
    reconcile=("rows_without_quantity", "quantity_without_row"))

MASONRY = TradeSpec(
    name="masonry", label="masonry", condition_trade="masonry", package_trade="masonry",
    aliases=("cmu", "brick", "block", "aac", "bata_ringan"), legend_kinds=("walltype", "hatch"),
    code_words=(
        r"\bCMU\b|MASONRY|\bBRICK|CONCRETE\s+BLOCK|STONE\s+VENEER|\bMU-?\d|"
        r"BATA(?:\s+RINGAN)?|\bHEBEL\b|\bAAC\b|DINDING\s+BATA|PAS\.?\s*DINDING|PLESTER|ACIAN|M-AAC|M-PARAPET"
    ),
    sheet_types=("plans", "elevations"),
    title_any=r"\bPLAN\b|ELEVATION|\bDENAH\b|\bTAMPAK\b|\bDINDING\b",
    title_not=r"DETAIL|SCHEDULE|REFLECTED|POTONGAN|FURNITURE|FINISHING\s+LANTAI|FINISHING\s+DINDING|PLAFOND|CEILING|KUSEN|ATAP|ROOF|SITE|BLOK|BLOCK\s+PLAN",
    measure="masonry_walls", measure_kind="area", assign=("hatch", "tool", "single_code"), quantity=("openings", "waste"),
    reconcile=("rows_without_quantity", "quantity_without_row"))

STEEL = TradeSpec(
    name="steel", label="structural and miscellaneous steel", condition_trade="steel", package_trade="steel",
    aliases=("structural_steel", "misc_steel", "joists", "lintels", "baja"),
    code_words=(
        r"\bCOLUMN|\bBEAM\b|JOIST|LINTEL|\bW\d+X\d+|\bHSS|\bANGLE|\bL\d|BRACE|EMBED|"
        r"\bC-?\d+\b|\bB-?\d+\b|\bJ-?\d+\b|"
        r"\bWF\b|\bCNP\b|GORDING|RAFTER|KUDA[- ]KUDA|RANGKA\s+ATAP|IKATAN\s+ANGIN|TREKSTANG|HOLLOW|\bBAJA\b"
    ),
    disciplines=("structural",),
    title_any=r"FRAMING|\bPLAN\b|\bDENAH\b|\bKOLOM\b|\bBALOK\b|RANGKA\s+ATAP|KUDA[- ]KUDA|\bBAJA\b",
    title_not=r"DETAIL|SECTION|POTONGAN", needs_scale=False,
    measure="count_marks", measure_kind="count", assign=("mark", "tool", "single_code"), quantity=("waste",),
    reconcile=("rows_without_quantity", "quantity_without_row", "schedule_qty"))

SPECS = (CONCRETE, MASONRY, STEEL)
