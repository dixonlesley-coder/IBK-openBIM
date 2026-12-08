"""Bill-of-materials derivation (pure).

Ported verbatim from packages/mechx_engine/lib/electrical/bom.dart.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import NamedTuple

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.puil import BreakerClass, BreakerCurve
from .busbar import neutral_bar_spec, pe_bar_spec
from .catalog import Part, PartCategory, seed_catalog
from .earthing import RcdType, rcd_type_rank
from .enclosure import EnclosureResult, max_internal_temp_rise_k
from .fault import FaultStudyResult, cascade_backup_available, specified_breaker_ka
from .load_kind import LoadKind
from .panel_results import ElectricalCircuitResult, ElectricalPanelResult, ElectricalSystemResult
from .results import BreakerResult, BusbarResult, NeutralPeBars, k_star_delta_internal_wiring_m
from .sizing import _dart_fixed, _dart_round

# ── Accessory takeoff coverage (VERIFY — representative trade figures) ──────

# Connected watts per lighting point (typical LED/TL fitting).
_watts_per_light_point: float = 36.0  # VERIFY

# Lighting points controlled per switch (saklar) gang group.
_points_per_switch: int = 3  # VERIFY

# Connected VA per socket outlet (stop kontak) — SNI ~200 VA/point.
_va_per_socket: float = 200.0  # VERIFY

# Minimum conductor section (mm²) that terminates with a cable lug (skun);
# smaller cables clamp directly into the terminal.
_skun_min_csa_mm2: float = 10.0  # VERIFY

_RCD_TYPE_SPLIT_RE = re.compile(r"[\s\-]")


# ── matchers ─────────────────────────────────────────────────────────────────


def _class_str(c: BreakerClass) -> str:
    """Map a BreakerClass to the catalogue deviceClass string."""
    return BreakerClass(c).code


def _curve_str(c: BreakerCurve) -> str:
    """Map a BreakerCurve to the catalogue curve string."""
    bc = BreakerCurve(c)
    if bc is BreakerCurve.b:
        return "B"
    if bc is BreakerCurve.c:
        return "C"
    return "D"


def _r1(v: float) -> float:
    return _dart_round(v * 10.0) / 10.0


def _fmt(v: float) -> str:
    """Format a number without a trailing .0."""
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return str(_dart_round(vf))
    return str(vf)


def _rcd_type(t: RcdType) -> str:
    rt = RcdType(t)
    if rt is RcdType.ac:
        return "AC"
    if rt is RcdType.a:
        return "A"
    if rt is RcdType.f:
        return "F"
    return "B"


class BomLocationSplit(NamedTuple):
    base: str
    suffix: str


class _ReducedMakeup(NamedTuple):
    full: int
    suffix: str


class FaultSpecifiedKa(NamedTuple):
    bus: dict[str, float]
    incomers: dict[str, float]
    breakers: dict[str, float]


@dual_kwargs
def match_breaker_sku(
    breaker: BreakerResult,
    parts: Sequence[Part],
    *,
    poles: int,
    min_breaking_ka: float | None = None,
) -> str | None:
    """Pick the catalogue breaker SKU for a sized breaker."""
    part = _match_breaker(
        breaker,
        parts,
        poles=poles,
        min_breaking_ka=min_breaking_ka,
    )
    return None if part is None else part.sku


def _match_breaker(
    breaker: BreakerResult,
    parts: Sequence[Part],
    *,
    poles: int,
    min_breaking_ka: float | None = None,
    incomer: bool = False,
) -> Part | None:
    want_class = _class_str(breaker.device_class)
    want_curve = _curve_str(breaker.curve)
    need = breaker.rating_a.amperes

    candidates = [
        p
        for p in _exact_rating_breakers(parts, need)
        if (not incomer or _incomer_compatible(p, want_class, poles))
        and not _ka_short(p, min_breaking_ka)
    ]
    if not candidates:
        return None

    def penalty(p: Part) -> int:
        s = 0
        # An RCCB (residual-current only) is never an overcurrent breaker.
        if p.device_class == "RCCB":
            s += 2000
        if p.device_class is not None and p.device_class != want_class:
            s += 1000
        if p.poles is not None and p.poles != poles:
            s += 100
        if p.curve is not None and p.curve != want_curve:
            s += 10
        return s

    candidates.sort(
        key=lambda p: (
            penalty(p),
            p.rating_a if p.rating_a is not None else 0.0,
            p.poles if p.poles is not None else 9,
        )
    )
    return candidates[0]


def _substitution_note(p: Part | None, breaker: BreakerResult, poles: int) -> str | None:
    if p is None:
        return None
    want_class = _class_str(breaker.device_class)
    want_curve = _curve_str(breaker.curve)
    need = breaker.rating_a.amperes
    class_diff = p.device_class is not None and p.device_class != want_class
    rating_diff = p.rating_a is not None and abs(p.rating_a - need) > 1e-9
    curve_diff = p.curve is not None and p.curve != want_curve
    poles_diff = p.poles is not None and p.poles != poles
    if not class_diff and not rating_diff and not curve_diff and not poles_diff:
        return None
    attrs: list[str] = [p.device_class if p.device_class is not None else want_class]
    if p.rating_a is not None:
        attrs.append(f"{_fmt(p.rating_a)}A")
    if p.curve is not None:
        attrs.append(p.curve)
    if p.poles is not None:
        attrs.append(f"{p.poles}P")
    return f" (catalogue part: {' '.join(attrs)})"


def _way_breaker_poles(c: ElectricalCircuitResult, *, board_three_phase: bool) -> int:
    """The breaker pole count the schedule prints for a way (E8b)."""
    if c.phase.is_three_phase:
        return 3
    if c.load_kind == LoadKind.feeder and board_three_phase:
        return 2
    return 1


def _incomer_compatible(p: Part, want_class: str, poles: int) -> bool:
    """True when p may serve as a board incomer of want_class with poles."""
    return (
        p.device_class != "RCCB"
        and (p.device_class is None or p.device_class == want_class)
        and (p.poles is None or p.poles >= poles)
    )


def _exact_rating_breakers(parts: Sequence[Part], need_a: float) -> list[Part]:
    """The catalogue breakers of EXACTLY need_a (the sized rating)."""
    return [
        p
        for p in parts
        if p.category == PartCategory.breaker
        and p.rating_a is not None
        and abs(p.rating_a - need_a) <= 1e-9
    ]


def _reduced_makeup(c: ElectricalCircuitResult, cores: int) -> _ReducedMakeup | None:
    """A multi-core way's REDUCED make-up for its price key, or None when uniform."""
    csa = c.cable.csa_mm2
    live = 3 if c.three_phase else 1
    pe_csa = c.grounding.pe_csa_mm2
    has_pe = pe_csa > 0
    has_n = cores - live - (1 if has_pe else 0) >= 1
    n_csa = c.grounding.neutral_csa_mm2 if c.grounding.neutral_csa_mm2 > 0 else csa
    conductors: list[float] = [csa] * live
    if has_n:
        conductors.append(n_csa)
    if has_pe:
        conductors.append(pe_csa)
    if len(conductors) != cores:
        return None
    full = sum(1 for x in conductors if abs(x - csa) <= 1e-9)
    if full == len(conductors):
        return None
    reduced: dict[float, int] = {}
    for x in conductors:
        if abs(x - csa) <= 1e-9:
            continue
        reduced[x] = reduced.get(x, 0) + 1
    sizes = sorted(reduced.keys(), reverse=True)
    suffix = "".join(
        f"+{f'{reduced[s]}x' if reduced[s] > 1 else ''}{_fmt(s)}"
        for s in sizes
    )
    return _ReducedMakeup(full=full, suffix=suffix)


def _ka_short(p: Part | None, min_breaking_ka: float | None) -> bool:
    """True when p cannot be shown to reach min_breaking_ka."""
    need = 0.0 if min_breaking_ka is None else float(min_breaking_ka)
    if need <= 0:
        return False
    ka = None if p is None else p.breaking_ka
    return ka is None or ka + 1e-9 < need


@dual_kwargs
def match_rcd_sku(
    residual_ma: int,
    breaker_a: float,
    parts: Sequence[Part],
    *,
    three_phase: bool,
    type: RcdType | None = None,
    time_delayed: bool = False,
) -> str | None:
    """Pick the catalogue RCCB / RCBO part for a way's residual-current device."""
    want_poles = 4 if three_phase else 2

    def rank_of(p: Part) -> int | None:
        t = p.rcd_type
        if t is None:
            return None
        base = _RCD_TYPE_SPLIT_RE.split(t)[0]
        if base == "AC":
            return rcd_type_rank(RcdType.ac)
        if base == "A":
            return rcd_type_rank(RcdType.a)
        if base == "F":
            return rcd_type_rank(RcdType.f)
        if base == "B":
            return rcd_type_rank(RcdType.b)
        return None

    def type_ok(p: Part) -> bool:
        if type is None:
            return True
        r = rank_of(p)
        return r is not None and r >= rcd_type_rank(type)

    def exact(p: Part) -> int:
        return 0 if (p.poles if p.poles is not None else want_poles) == want_poles else 1

    c = [
        p
        for p in parts
        if p.device_class in ("RCCB", "RCBO")
        and p.residual_ma is not None
        and abs(p.residual_ma - residual_ma) < 1e-9
        and p.rating_a is not None
        and p.rating_a >= breaker_a
        and (p.poles if p.poles is not None else want_poles) >= want_poles
        and type_ok(p)
        and (not time_delayed or p.rcd_time_delayed)
    ]
    c.sort(
        key=lambda p: (
            exact(p),
            p.rating_a if p.rating_a is not None else 0.0,
            rank_of(p) if rank_of(p) is not None else 9,
            p.poles if p.poles is not None else 9,
        )
    )
    return None if not c else c[0].sku


@dual_kwargs
def match_cable_sku(
    csa_mm2: float,
    parts: Sequence[Part],
    *,
    cable_type: str | None = None,
) -> str | None:
    """Pick a catalogue cable SKU whose section is >= csa_mm2, matching cable_type."""
    pool = [
        p
        for p in parts
        if p.category == PartCategory.cable
        and p.csa_mm2 is not None
        and p.csa_mm2 >= csa_mm2
        and (cable_type is None or p.cable_type == cable_type)
    ]
    if not pool:
        return None
    pool.sort(key=lambda p: p.csa_mm2 if p.csa_mm2 is not None else 0.0)
    return pool[0].sku


def is_single_core_cable_family(cable_type: str | None) -> bool:
    """True for a SINGLE-CORE cable family (NYA / NYAF). Case-insensitive."""
    if cable_type is None:
        return False
    t = cable_type.strip().upper()
    return t == "NYA" or t == "NYAF"


# ── BOM line + bill ──────────────────────────────────────────────────────────


@dual_dataclass
class BomLine:
    """One aggregated bill-of-materials line."""

    description: str
    qty: float
    category: PartCategory
    sku: str | None = None
    runs: int = 1
    price_key: str | None = None
    breaking_capacity_short: bool = False
    device_substituted: bool = False
    legacy_price_key: str | None = None
    location: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "qty", float(self.qty))
        object.__setattr__(self, "category", PartCategory(self.category))
        object.__setattr__(self, "runs", int(self.runs))
        if self.price_key is None and self.sku is not None:
            object.__setattr__(self, "price_key", self.sku)

    @property
    def base_description(self) -> str:
        """The description WITHOUT its ' — <location>' suffix."""
        return split_bom_location(self.description, self.location).base

    def copy_with(
        self,
        *,
        qty: float | None = None,
        runs: int | None = None,
    ) -> BomLine:
        return BomLine(
            description=self.description,
            qty=float(qty) if qty is not None else self.qty,
            category=self.category,
            sku=self.sku,
            runs=int(runs) if runs is not None else self.runs,
            price_key=self.price_key,
            breaking_capacity_short=self.breaking_capacity_short,
            device_substituted=self.device_substituted,
            legacy_price_key=self.legacy_price_key,
            location=self.location,
        )


def split_bom_location(description: str, location: str | None) -> BomLocationSplit:
    """Split a BOM description into its base text and the ' — <location>' suffix."""
    if location is not None:
        tail = f" — {location}"
        if description.endswith(tail):
            return BomLocationSplit(
                base=description[: len(description) - len(tail)],
                suffix=tail,
            )
        return BomLocationSplit(base=description, suffix="")
    i = description.rfind(" — ")
    if i < 0:
        return BomLocationSplit(base=description, suffix="")
    return BomLocationSplit(base=description[:i], suffix=description[i:])


k_elec_price_key_prefix: str = "elec:"
kElecPriceKeyPrefix: str = k_elec_price_key_prefix


@dual_dataclass
class Bom:
    """A whole project's bill of materials (consolidated lines)."""

    lines: list[BomLine]

    def __post_init__(self) -> None:
        object.__setattr__(self, "lines", list(self.lines))

    @property
    def total_qty(self) -> float:
        """Total piece/metre count across all lines (informational)."""
        return sum((l.qty for l in self.lines), 0.0)


# ── derivation ───────────────────────────────────────────────────────────────


def _panel_lines(
    panel: ElectricalPanelResult,
    parts: Sequence[Part],
    *,
    min_breaking_ka: float | None = None,
    incomer_ka: float | None = None,
    breaker_ka_by_circuit_id: Mapping[str, float] | None = None,
    enclosure: EnclosureResult | None = None,
) -> list[BomLine]:
    bk_map = breaker_ka_by_circuit_id or {}
    lines: list[BomLine] = []
    pname = panel.name
    part_by_sku: dict[str, Part] = {p.sku: p for p in parts}

    def breaker_line(
        description: str,
        b: BreakerResult,
        poles: int,
        *,
        specified_ka: float | None = None,
        incomer: bool = False,
        location: str | None = None,
    ) -> BomLine:
        need_ka = specified_ka if specified_ka is not None else min_breaking_ka
        ka_tag = f" {_fmt(_r1(need_ka))}kA" if (need_ka or 0.0) > 0.0 else ""
        part = _match_breaker(
            b,
            parts,
            poles=poles,
            min_breaking_ka=need_ka,
            incomer=incomer,
        )
        short = (
            part is None
            and (need_ka or 0.0) > 0.0
            and any(
                _ka_short(p, need_ka)
                for p in _exact_rating_breakers(parts, b.rating_a.amperes)
                if not incomer or _incomer_compatible(p, _class_str(b.device_class), poles)
            )
        )
        subst = _substitution_note(part, b, poles)

        def with_note(d: str, note: str) -> str:
            s = split_bom_location(d, location)
            return f"{s.base}{note}{s.suffix}"

        bus_ka = 0.0 if min_breaking_ka is None else float(min_breaking_ka)
        inc = panel.incomer.breaker
        cascade = (
            not incomer
            and bus_ka > 0.0
            and cascade_backup_available(
                way_class=b.device_class,
                way_overridden=b.overridden,
                bus_fault_ka=bus_ka,
                incomer_class=inc.device_class,
                incomer_ka=(
                    incomer_ka
                    if incomer_ka is not None
                    else specified_breaker_ka(inc.rating_a.amperes, inc.device_class, bus_ka)
                ),
            )
        )
        flag_short = short and not cascade
        desc = description
        if subst is not None:
            desc = with_note(desc, subst)
        if cascade:
            desc = with_note(desc, " (back-up protected (cascade, verify))")
        if flag_short:
            desc = with_note(desc, f" (no catalogue part reaches{ka_tag})")
        if part is None and ka_tag:
            desc = with_note(desc, ka_tag)
        need_ka_suffix = (
            f":{_fmt(_r1(need_ka))}kA" if (need_ka is not None and need_ka > 0.0) else ""
        )
        return BomLine(
            description=desc,
            qty=1.0,
            category=PartCategory.breaker,
            sku=None if part is None else part.sku,
            price_key=(
                f"{k_elec_price_key_prefix}breaker:{_class_str(b.device_class)}:"
                f"{_fmt(b.rating_a.amperes)}A:{poles}P{need_ka_suffix}"
                if part is None
                else None
            ),
            breaking_capacity_short=flag_short,
            device_substituted=subst is not None,
            location=location,
        )

    # Panel incomer (main breaker).
    inc = panel.incomer
    lines.append(
        breaker_line(
            f"{_class_str(inc.breaker.device_class)} {_fmt(inc.breaker.rating_a.amperes)}A "
            f"{inc.poles}P incomer — {pname}",
            inc.breaker,
            inc.poles,
            specified_ka=incomer_ka,
            incomer=True,
            location=pname,
        )
    )

    # Enclosure — one per panel.
    if enclosure is not None:
        dims = (
            f"{_fmt(float(_dart_round(enclosure.width_mm)))}x"
            f"{_fmt(float(_dart_round(enclosure.height_mm)))}x"
            f"{_fmt(float(_dart_round(enclosure.depth_mm)))}"
        )
        hot = not enclosure.within_temp_limit or not math.isfinite(enclosure.temp_rise_k)
        rise_text = (
            f"{_dart_fixed(enclosure.temp_rise_k, 0)} K"
            if math.isfinite(enclosure.temp_rise_k)
            else "n/a"
        )
        hot_note = (
            f" (temp rise {rise_text} > {_fmt(max_internal_temp_rise_k)} K, verify)"
            if hot
            else ""
        )
        lines.append(
            BomLine(
                description=f"Enclosure {dims} mm {enclosure.ip}{hot_note} — {pname}",
                location=pname,
                qty=1.0,
                category=PartCategory.enclosure,
                price_key=f"{k_elec_price_key_prefix}enclosure:{dims}",
            )
        )
    else:
        lines.append(
            BomLine(
                description=f"Enclosure / panel board — {pname}",
                location=pname,
                qty=1.0,
                category=PartCategory.enclosure,
                price_key=f"{k_elec_price_key_prefix}enclosure",
            )
        )

    # Busbar set + neutral/PE bars — one per panel.
    lines.append(_busbar_line(panel.busbar, pname, three_phase=inc.poles >= 3))
    lines.extend(_neutral_pe_lines(panel.neutral_pe_bars, pname))

    board_three_phase = bool(panel.system.is_three_phase)
    for c in panel.circuits:
        poles = _way_breaker_poles(c, board_three_phase=board_three_phase)

        # Branch breaker.
        curve_part = f"curve {_curve_str(c.breaker.curve)} " if c.breaker.device_class.has_trip_curve else ""
        lines.append(
            breaker_line(
                f"{_class_str(c.breaker.device_class)} {_fmt(c.breaker.rating_a.amperes)}A "
                f"{curve_part}— {c.name}",
                c.breaker,
                poles,
                specified_ka=bk_map.get(c.circuit_id),
                location=c.name,
            )
        )

        # Cable run.
        if c.load_kind != LoadKind.spare:
            rpp = c.cable.runs_per_phase
            runs = rpp if (rpp is not None and rpp > 1) else 1
            raw_spec = c.grounding.cable_spec
            run_prefix = f"{runs}× "
            spec = raw_spec[len(run_prefix) :] if (runs > 1 and raw_spec.startswith(run_prefix)) else raw_spec
            run_length_m = float(math.ceil(c.length_m)) if c.length_m > 0.0 else 1.0
            star_delta = c.motor_leads is not None
            supply_length_m = (
                float(math.ceil(k_star_delta_internal_wiring_m)) if star_delta else run_length_m
            )
            internal_note = " (internal, breaker to starter)" if star_delta else ""
            cable_sku = match_cable_sku(c.cable.csa_mm2, parts, cable_type=c.grounding.cable_type)
            cable_part = None if cable_sku is None else part_by_sku.get(cable_sku)
            cores = c.grounding.cores
            family = c.grounding.cable_type

            if is_single_core_cable_family(family) or (cable_part is not None and cable_part.cores == 1):
                def single_core_sku(sku: str | None) -> str | None:
                    if sku is not None:
                        pt = part_by_sku.get(sku)
                        if pt is not None and pt.cores == 1:
                            return sku
                    return None

                def single_core_key(csa: float) -> str:
                    return f"{k_elec_price_key_prefix}cable:{family}:1x{_fmt(csa)}"

                has_pe = c.grounding.pe_csa_mm2 > 0
                live = max(1, cores - 1) if has_pe else cores
                live_sku = single_core_sku(cable_sku)
                lines.append(
                    BomLine(
                        description=f"Cable {spec} ({live} × 1C){internal_note} — {c.name}",
                        location=c.name,
                        qty=supply_length_m * runs * live,
                        category=PartCategory.cable,
                        sku=live_sku,
                        runs=runs,
                        price_key=live_sku if live_sku is not None else single_core_key(c.cable.csa_mm2),
                    )
                )
                if has_pe:
                    pe_sku = single_core_sku(
                        match_cable_sku(c.grounding.pe_csa_mm2, parts, cable_type=family)
                    )
                    lines.append(
                        BomLine(
                            description=(
                                f"Cable {family} 1×{_fmt(c.grounding.pe_csa_mm2)} mm² PE"
                                f"{internal_note} — {c.name}"
                            ),
                            location=c.name,
                            qty=supply_length_m * runs,
                            category=PartCategory.cable,
                            sku=pe_sku,
                            runs=runs,
                            price_key=pe_sku if pe_sku is not None else single_core_key(c.grounding.pe_csa_mm2),
                        )
                    )
            else:
                makeup = _reduced_makeup(c, cores)
                legacy_key = (
                    f"{k_elec_price_key_prefix}cable:{family}:{cores}x{_fmt(c.cable.csa_mm2)}"
                    if cable_sku is None
                    else f"{cable_sku}:{cores}C"
                )
                if makeup is None:
                    key = legacy_key
                elif cable_sku is None:
                    key = (
                        f"{k_elec_price_key_prefix}cable:{family}:"
                        f"{makeup.full}x{_fmt(c.cable.csa_mm2)}{makeup.suffix}"
                    )
                else:
                    key = f"{cable_sku}:{makeup.full}C{makeup.suffix}"
                lines.append(
                    BomLine(
                        description=f"Cable {spec}{internal_note} — {c.name}",
                        location=c.name,
                        qty=supply_length_m * runs,
                        category=PartCategory.cable,
                        sku=cable_sku,
                        runs=runs,
                        price_key=key,
                        legacy_price_key=None if makeup is None else legacy_key,
                    )
                )

            leads = c.motor_leads
            if leads is not None:
                lrpp = leads.runs_per_phase
                lead_runs = 2 * (lrpp if (lrpp is not None and lrpp > 1) else 1)
                pe = c.motor_leads_pe_csa_mm2 if c.motor_leads_pe_csa_mm2 is not None else leads.csa_mm2
                if is_single_core_cable_family(family):
                    def lead_single_core_sku(sku: str | None) -> str | None:
                        if sku is not None:
                            pt = part_by_sku.get(sku)
                            if pt is not None and pt.cores == 1:
                                return sku
                        return None

                    def lead_single_core_key(csa: float) -> str:
                        return f"{k_elec_price_key_prefix}cable:{family}:1x{_fmt(csa)}"

                    live_sku = lead_single_core_sku(
                        match_cable_sku(leads.csa_mm2, parts, cable_type=family)
                    )
                    lines.append(
                        BomLine(
                            description=(
                                f"Cable {family} 1×{_fmt(leads.csa_mm2)} mm² "
                                f"motor leads (star-delta, {lead_runs} runs × 3 × 1C) — {c.name}"
                            ),
                            qty=run_length_m * lead_runs * 3,
                            category=PartCategory.cable,
                            sku=live_sku,
                            runs=lead_runs,
                            price_key=live_sku if live_sku is not None else lead_single_core_key(leads.csa_mm2),
                            location=c.name,
                        )
                    )
                    if pe > 0:
                        pe_sku = lead_single_core_sku(match_cable_sku(pe, parts, cable_type=family))
                        lines.append(
                            BomLine(
                                description=(
                                    f"Cable {family} 1×{_fmt(pe)} mm² PE motor leads "
                                    f"(star-delta, {lead_runs} runs) — {c.name}"
                                ),
                                qty=run_length_m * lead_runs,
                                category=PartCategory.cable,
                                sku=pe_sku,
                                runs=lead_runs,
                                price_key=pe_sku if pe_sku is not None else lead_single_core_key(pe),
                                location=c.name,
                            )
                        )
                else:
                    reduced = pe > 0 and abs(pe - leads.csa_mm2) > 1e-9
                    lead_spec = (
                        f"{family} 3×{_fmt(leads.csa_mm2)} + {_fmt(pe)} mm²"
                        if reduced
                        else f"{family} 4×{_fmt(leads.csa_mm2)} mm²"
                    )
                    lead_sku = match_cable_sku(leads.csa_mm2, parts, cable_type=family)
                    suffix = f"3C+{_fmt(pe)}" if reduced else "4C"
                    if lead_sku is None:
                        lead_pk = (
                            f"{k_elec_price_key_prefix}cable:{family}:"
                            f"{f'3x{_fmt(leads.csa_mm2)}+{_fmt(pe)}' if reduced else f'4x{_fmt(leads.csa_mm2)}'}"
                        )
                    else:
                        lead_pk = f"{lead_sku}:{suffix}"
                    lines.append(
                        BomLine(
                            description=(
                                f"Cable {lead_spec} motor leads (star-delta, "
                                f"{lead_runs} runs) — {c.name}"
                            ),
                            qty=run_length_m * lead_runs,
                            category=PartCategory.cable,
                            sku=lead_sku,
                            runs=lead_runs,
                            price_key=lead_pk,
                            location=c.name,
                        )
                    )

                lead_lugs: dict[float, int] = {}
                for sz in (leads.csa_mm2, leads.csa_mm2, leads.csa_mm2, pe):
                    if sz < _skun_min_csa_mm2:
                        continue
                    lead_lugs[sz] = lead_lugs.get(sz, 0) + 1
                for sz, count in lead_lugs.items():
                    lines.append(
                        BomLine(
                            description=f"Cable lug (skun) {_fmt(sz)} mm² — {c.name} motor leads",
                            location=c.name,
                            qty=float(count * 2 * lead_runs),
                            category=PartCategory.accessory,
                            price_key=f"{k_elec_price_key_prefix}accessory:lug-{_fmt(sz)}",
                        )
                    )

            # Wiring accessories (estimate).
            if c.load_kind == LoadKind.lighting:
                points = max(
                    c.points,
                    max(1, math.ceil(c.connected_w_or_load / _watts_per_light_point)),
                )
                switches = max(1, math.ceil(points / _points_per_switch))
                lines.append(
                    BomLine(
                        description=f"Light point — {c.name}",
                        location=c.name,
                        qty=float(points),
                        category=PartCategory.accessory,
                        price_key=f"{k_elec_price_key_prefix}accessory:light-point",
                    )
                )
                lines.append(
                    BomLine(
                        description=f"Light switch (saklar) — {c.name}",
                        location=c.name,
                        qty=float(switches),
                        category=PartCategory.accessory,
                        price_key=f"{k_elec_price_key_prefix}accessory:light-switch",
                    )
                )
            elif c.load_kind == LoadKind.socket:
                sockets = max(
                    c.points,
                    max(1, math.ceil(c.connected_w_or_load / _va_per_socket)),
                )
                lines.append(
                    BomLine(
                        description=f"Socket outlet (stop kontak) — {c.name}",
                        location=c.name,
                        qty=float(sockets),
                        category=PartCategory.accessory,
                        price_key=f"{k_elec_price_key_prefix}accessory:socket-outlet",
                    )
                )

            if c.cable.csa_mm2 >= _skun_min_csa_mm2:
                live = 3 if c.three_phase else 1
                has_pe = c.grounding.pe_csa_mm2 > 0
                has_n = cores - live - (1 if has_pe else 0) >= 1
                sizes: list[float] = [c.cable.csa_mm2] * live
                if has_n:
                    sizes.append(
                        c.grounding.neutral_csa_mm2
                        if c.grounding.neutral_csa_mm2 > 0
                        else c.cable.csa_mm2
                    )
                if has_pe:
                    sizes.append(c.grounding.pe_csa_mm2)
                while len(sizes) < cores:
                    sizes.append(c.cable.csa_mm2)
                by_size: dict[float, int] = {}
                for sz in sizes:
                    if sz < _skun_min_csa_mm2:
                        continue
                    by_size[sz] = by_size.get(sz, 0) + 1
                for sz, count in by_size.items():
                    lines.append(
                        BomLine(
                            description=f"Cable lug (skun) {_fmt(sz)} mm² — {c.name}",
                            location=c.name,
                            qty=float(count * 2 * runs),
                            category=PartCategory.accessory,
                            price_key=f"{k_elec_price_key_prefix}accessory:lug-{_fmt(sz)}",
                        )
                    )

        # RCD, when the circuit requires one.
        if c.rcd.required:
            type_tag = _rcd_type(c.rcd.type) if c.rcd.type is not None else "-"
            rcd_poles = 4 if poles >= 3 else 2
            rcd_sku = match_rcd_sku(
                c.rcd.rating_ma,
                c.breaker.rating_a.amperes,
                parts,
                three_phase=poles >= 3,
                type=c.rcd.type,
                time_delayed=c.rcd.time_delayed,
            )
            frame_a = rcd_frame_rating_a(c.breaker.rating_a.amperes) if rcd_sku is None else None
            if rcd_sku is None:
                frame_text = (
                    f" {_fmt(frame_a)}A"
                    if frame_a is not None
                    else f" (ELR + shunt-trip on {_fmt(c.breaker.rating_a.amperes)}A MCCB)"
                )
                frame_key = (
                    f":{_fmt(frame_a)}A"
                    if frame_a is not None
                    else f":elr{_fmt(c.breaker.rating_a.amperes)}A"
                )
            else:
                frame_text = ""
                frame_key = ""
            type_desc = f" Type {_rcd_type(c.rcd.type)}" if c.rcd.type is not None else ""
            s_desc = " S" if c.rcd.time_delayed else ""
            s_key = "S" if c.rcd.time_delayed else ""
            lines.append(
                BomLine(
                    description=(
                        f"RCD {c.rcd.rating_ma} mA{type_desc}{s_desc} "
                        f"{rcd_poles}P{frame_text} — {c.name}"
                    ),
                    location=c.name,
                    qty=1.0,
                    category=PartCategory.rcd,
                    sku=rcd_sku,
                    price_key=(
                        rcd_sku
                        if rcd_sku is not None
                        else f"{k_elec_price_key_prefix}rcd:{c.rcd.rating_ma}:{type_tag}{s_key}:{rcd_poles}{frame_key}"
                    ),
                )
            )

    return lines


k_rcd_frame_ratings_a: list[float] = [16.0, 25.0, 40.0, 63.0, 80.0, 100.0, 125.0]
kRcdFrameRatingsA = k_rcd_frame_ratings_a


def rcd_frame_rating_a(breaker_a: float) -> float | None:
    """The smallest standard RCCB frame (A) >= breaker_a, or None above largest frame."""
    for f in k_rcd_frame_ratings_a:
        if f + 1e-9 >= breaker_a:
            return f
    return None


def _busbar_line(b: BusbarResult, pname: str, *, three_phase: bool) -> BomLine:
    n = b.parallel_bars
    if b.width_mm > 0 and b.thickness_mm > 0:
        if n > 1:
            spec = (
                f"{n} × ({_fmt(b.width_mm)}×{_fmt(b.thickness_mm)} mm) "
                f"({_fmt(b.csa_mm2)} mm²)"
            )
        else:
            spec = f"{_fmt(b.width_mm)}×{_fmt(b.thickness_mm)} mm ({_fmt(b.csa_mm2)} mm²)"
    else:
        spec = f"{_fmt(b.csa_mm2)} mm²"
    ph = "3φ" if three_phase else "1φ"
    bar_key = f"{n}x{_fmt(b.bar_csa_mm2)}" if n > 1 else _fmt(b.csa_mm2)
    return BomLine(
        description=f"Busbar set ({ph}) {spec} — {pname}",
        location=pname,
        qty=1.0,
        category=PartCategory.busbar,
        price_key=f"{k_elec_price_key_prefix}busbar:{3 if three_phase else 1}ph:{bar_key}",
    )


def _neutral_pe_lines(np: NeutralPeBars, pname: str) -> list[BomLine]:
    n_key = (
        f"{np.neutral_parallel_bars}x{_fmt(np.neutral_csa_mm2 / np.neutral_parallel_bars)}"
        if np.neutral_parallel_bars > 1
        else _fmt(np.neutral_csa_mm2)
    )
    pe_key = (
        f"{np.pe_parallel_bars}x{_fmt(np.pe_csa_mm2 / np.pe_parallel_bars)}"
        if np.pe_parallel_bars > 1
        else _fmt(np.pe_csa_mm2)
    )
    return [
        BomLine(
            description=f"Neutral bar {neutral_bar_spec(np)} — {pname}",
            location=pname,
            qty=1.0,
            category=PartCategory.busbar,
            price_key=f"{k_elec_price_key_prefix}neutral-bar:{n_key}",
        ),
        BomLine(
            description=f"PE / earth bar {pe_bar_spec(np)} — {pname}",
            location=pname,
            qty=1.0,
            category=PartCategory.busbar,
            price_key=f"{k_elec_price_key_prefix}pe-bar:{pe_key}",
        ),
    ]


@dual_kwargs
def build_bom(
    sys: ElectricalSystemResult,
    *,
    parts: Sequence[Part] = seed_catalog,
    required_icu_ka_by_panel_id: Mapping[str, float] | None = None,
    incomer_ka_by_panel_id: Mapping[str, float] | None = None,
    breaker_ka_by_circuit_id: Mapping[str, float] | None = None,
    enclosure_by_panel_id: Mapping[str, EnclosureResult] | None = None,
    extra_lines: Sequence[BomLine] = (),
) -> Bom:
    """Enumerate the whole system into a consolidated bill of materials."""
    req_icu = required_icu_ka_by_panel_id or {}
    inc_ka = incomer_ka_by_panel_id or {}
    bk_ka = breaker_ka_by_circuit_id or {}
    enc_map = enclosure_by_panel_id or {}

    flat: list[BomLine] = []
    for pid in sys.order:
        panel = sys.panels.get(pid)
        if panel is not None:
            flat.extend(
                _panel_lines(
                    panel,
                    parts,
                    min_breaking_ka=req_icu.get(pid),
                    incomer_ka=inc_ka.get(pid),
                    breaker_ka_by_circuit_id=bk_ka,
                    enclosure=enc_map.get(pid),
                )
            )
    flat.extend(extra_lines)
    return Bom(_consolidate(flat))


def fault_specified_ka(fault: FaultStudyResult) -> FaultSpecifiedKa:
    """The three breaking-capacity maps a BOM needs, read off one fault study."""
    def ok(v: float) -> bool:
        return math.isfinite(v) and v > 0.0

    return FaultSpecifiedKa(
        bus={
            pid: p.prospective_fault_ka
            for pid, p in fault.panels.items()
            if ok(p.prospective_fault_ka)
        },
        incomers={
            pid: p.incomer_ka
            for pid, p in fault.panels.items()
            if ok(p.incomer_ka)
        },
        breakers={
            cid: c.breaker_ka
            for cid, c in fault.circuits.items()
            if ok(c.breaker_ka)
        },
    )


@dual_kwargs
def build_panel_bom(
    panel: ElectricalPanelResult,
    *,
    parts: Sequence[Part] = seed_catalog,
    min_breaking_ka: float | None = None,
) -> list[BomLine]:
    """Build the (un-consolidated) bill for a single panel result."""
    return _panel_lines(panel, parts, min_breaking_ka=min_breaking_ka)


def _consolidate(lines: Sequence[BomLine]) -> list[BomLine]:
    """Merge identical lines, summing quantities and stripping location suffix."""
    by_key: dict[str, BomLine] = {}
    order: list[str] = []
    for line in lines:
        desc = _strip_suffix(line)
        if line.sku is None:
            key = f"{line.category.name}::{line.price_key or ''}::{desc}"
        elif line.category == PartCategory.cable:
            key = f"{line.sku}::{desc}"
        elif line.breaking_capacity_short:
            key = f"{line.sku}::kA-short::{desc}"
        elif line.device_substituted:
            key = f"{line.sku}::subst::{desc}"
        else:
            key = line.sku
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = BomLine(
                description=desc,
                qty=line.qty,
                category=line.category,
                sku=line.sku,
                runs=line.runs,
                price_key=line.price_key,
                breaking_capacity_short=line.breaking_capacity_short,
                device_substituted=line.device_substituted,
                legacy_price_key=line.legacy_price_key,
            )
            order.append(key)
        else:
            by_key[key] = existing.copy_with(
                qty=existing.qty + line.qty,
                runs=existing.runs + line.runs,
            )
    return [by_key[k] for k in order]


def _strip_suffix(line: BomLine) -> str:
    return split_bom_location(line.description, line.location).base.rstrip()


export_camel_aliases(globals())
