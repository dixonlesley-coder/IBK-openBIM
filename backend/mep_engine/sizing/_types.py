"""Shared sizing types, enums, and dual snake_case/camelCase helpers.

Ported from packages/mechx_engine/lib/sizing/network_sizing.dart (shared types
extracted here to eliminate circular imports across sizing submodules; re-exported
unconditionally by network_sizing.py and sizing/__init__.py).
"""
from __future__ import annotations

import functools
import inspect
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, TypeVar

from ..units import Diameter, FlowRate, Length, Velocity

T = TypeVar("T")

_CAMEL_TO_SNAKE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_TO_SNAKE_2 = re.compile(r"([a-z0-9])([A-Z])")


def _to_camel(name: str) -> str:
    if "_" not in name or name.startswith("_"):
        return name
    parts = name.split("_")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:] if p)


def _to_snake(name: str) -> str:
    if name.startswith("_"):
        return name
    s1 = _CAMEL_TO_SNAKE_1.sub(r"\1_\2", name)
    return _CAMEL_TO_SNAKE_2.sub(r"\1_\2", s1).lower()


def dual_kwargs(fn: Callable[..., T]) -> Callable[..., T]:
    """Allow callers to pass either snake_case or camelCase keyword arguments."""
    if getattr(fn, "_is_dual_kwargs", False):
        return fn
    try:
        sig = inspect.signature(fn)
    except (ValueError, TypeError):
        return fn

    param_names = [
        p.name
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ]
    has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if has_var_kw or not param_names:
        return fn

    alias_map: dict[str, str] = {}
    param_set = set(param_names)
    for pname in param_names:
        camel = _to_camel(pname)
        if camel != pname and camel not in param_set:
            alias_map[camel] = pname
        snake = _to_snake(pname)
        if snake != pname and snake not in param_set:
            alias_map[snake] = pname

    if not alias_map:
        return fn

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        if kwargs:
            translated = {alias_map.get(k, k): v for k, v in kwargs.items()}
            return fn(*args, **translated)
        return fn(*args)

    wrapper._is_dual_kwargs = True  # type: ignore[attr-defined]
    return wrapper


def dual_dataclass(cls: type[T] | None = None, *, frozen: bool = True) -> Any:
    """Dataclass decorator exposing both snake_case and camelCase fields, kwargs, and methods."""

    def wrap(target: type[T]) -> type[T]:
        # Wrap existing methods with dual_kwargs before dataclass creation
        for attr_name, attr_val in list(target.__dict__.items()):
            if attr_name.startswith("_"):
                continue
            if isinstance(attr_val, staticmethod):
                setattr(target, attr_name, staticmethod(dual_kwargs(attr_val.__func__)))
            elif isinstance(attr_val, classmethod):
                setattr(target, attr_name, classmethod(dual_kwargs(attr_val.__func__)))
            elif callable(attr_val):
                setattr(target, attr_name, dual_kwargs(attr_val))

        dcls = dataclass(target, frozen=frozen)

        field_names = list(dcls.__dataclass_fields__.keys())
        field_set = set(field_names)
        non_field_attrs = [
            (attr_name, attr_val)
            for attr_name, attr_val in list(dcls.__dict__.items())
            if not attr_name.startswith("_") and attr_name not in field_set
        ]
        init_alias_map: dict[str, str] = {}
        for fname in field_names:
            camel = _to_camel(fname)
            if camel != fname and camel not in field_set:
                init_alias_map[camel] = fname
                if not hasattr(dcls, camel):
                    setattr(dcls, camel, property(lambda self, _f=fname: getattr(self, _f)))
            snake = _to_snake(fname)
            if snake != fname and snake not in field_set:
                init_alias_map[snake] = fname
                if not hasattr(dcls, snake):
                    setattr(dcls, snake, property(lambda self, _f=fname: getattr(self, _f)))

        # Add camelCase / snake_case aliases for public properties & methods
        for attr_name, attr_val in non_field_attrs:
            for alias in (_to_camel(attr_name), _to_snake(attr_name)):
                if alias != attr_name and alias not in field_set and not hasattr(dcls, alias):
                    setattr(dcls, alias, attr_val)

        if init_alias_map:
            orig_init = dcls.__init__

            @functools.wraps(orig_init)
            def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
                if kwargs:
                    kwargs = {init_alias_map.get(k, k): v for k, v in kwargs.items()}
                orig_init(self, *args, **kwargs)

            dcls.__init__ = __init__  # type: ignore[method-assign]

        return dcls

    if cls is None:
        return wrap
    return wrap(cls)


def export_camel_aliases(namespace: dict[str, Any]) -> None:
    """Populate matching camelCase / snake_case aliases for module-level functions & constants."""
    skip = {"T", "Any", "Callable", "TypeVar", "Enum", "dataclass", "field"}
    items = list(namespace.items())
    for name, val in items:
        if name.startswith("_") or name in skip:
            continue
        if isinstance(val, type):
            continue
        for alias in (_to_camel(name), _to_snake(name)):
            if alias != name and alias not in namespace:
                namespace[alias] = val


# Default drainage fixture units assumed at a sanitary terminal that has no
# assigned fixture type (approx. a lavatory-plus). // VERIFY against SNI 8153.
k_default_leaf_dfu: float = 2.0
kDefaultLeafDfu: float = 2.0

# Round 21 — fire velocity cap (m/s), matched to fire_standpipe.kMaxFireVelocityMps.
_DEFAULT_MAX_FIRE_VELOCITY_MPS: float = 6.0


def _default_pvc_material() -> Any:
    try:
        from ..standards.sni import PipeMaterial
        return PipeMaterial.pvc
    except ImportError:
        return "pvc"


class DartStrEnum(str, Enum):
    """(str, Enum) base with Dart-parity 0-based .index property."""

    @property
    def index(self) -> int:  # type: ignore[override]
        return list(type(self)).index(self)


class DuctShape(DartStrEnum):
    """Duct cross-section shape used for air services."""
    round = "round"
    rectangular = "rectangular"


class DuctSizingMethod(DartStrEnum):
    """Duct sizing method used for air services."""
    velocity = "velocity"
    equalFriction = "equalFriction"


_K_MIN_SPRINKLER_PIPE_DIAMETER_MM: float = 25.0
_K_MIN_RISER_DIAMETER_MM: float = 100.0
_K_MIN_CLASS_II_RISER_DIAMETER_MM: float = 50.0
_K_MIN_HYDRANT_BRANCH_DIAMETER_MM: float = 65.0
_K_MIN_HOSE_STATION_BRANCH_DIAMETER_MM: float = 40.0


@dual_kwargs
def fire_minimum_diameter(
    edge: Any,
    *,
    hose_station: bool = False,
    standpipe: bool = False,
) -> Diameter | None:
    """Code-minimum pipe diameter for a FIRE edge, or None for any other service."""
    svc = str(getattr(edge.service, "value", edge.service))
    kind = str(getattr(edge.kind, "value", edge.kind))
    if svc == "fireSprinkler" and not standpipe:
        return Diameter.mm(_K_MIN_SPRINKLER_PIPE_DIAMETER_MM)
    if svc in ("fireHydrant", "fireSprinkler"):
        if kind == "riser":
            return Diameter.mm(
                _K_MIN_CLASS_II_RISER_DIAMETER_MM if hose_station else _K_MIN_RISER_DIAMETER_MM
            )
        return Diameter.mm(
            _K_MIN_HOSE_STATION_BRANCH_DIAMETER_MM
            if hose_station
            else _K_MIN_HYDRANT_BRANCH_DIAMETER_MM
        )
    return None


@dual_dataclass
class SizingContext:
    """Design parameters shared across a sizing run."""
    max_supply_velocity: Velocity = Velocity(2.0)
    max_fire_velocity: Velocity = Velocity(_DEFAULT_MAX_FIRE_VELOCITY_MPS)
    max_duct_velocity: Velocity = Velocity(5.0)
    drainage_slope: float = 0.01  # m/m
    drainage_fill_ratio: float = 0.5
    drainage_manning_n: float = 0.010
    pipe_material: Any = field(default_factory=_default_pvc_material)
    duct_shape: DuctShape = DuctShape.round
    duct_method: DuctSizingMethod = DuctSizingMethod.velocity
    duct_equal_friction_pa: float = 1.0
    duct_aspect_ratio: float = 1.5
    system_head_static: Length | None = None
    system_resistance_k: float | None = None
    air_system_resistance_k: float | None = None
    hose_station_edge_ids: frozenset[str] | set[str] = field(default_factory=frozenset)
    standpipe_edge_ids: frozenset[str] | set[str] = field(default_factory=frozenset)

    def fire_minimum_for(self, edge: Any) -> Diameter | None:
        """The code-minimum diameter of fire edge in this context, or None for non-fire."""
        return fire_minimum_diameter(
            edge,
            hose_station=(edge.id in self.hose_station_edge_ids),
            standpipe=(edge.id in self.standpipe_edge_ids),
        )

    def with_standpipe_edges(self, ids: set[str] | frozenset[str]) -> SizingContext:
        return self._copy(self.hose_station_edge_ids, set(ids))

    def with_hose_station_edges(self, ids: set[str] | frozenset[str]) -> SizingContext:
        return self._copy(set(ids), self.standpipe_edge_ids)

    def _copy(
        self,
        hose: set[str] | frozenset[str],
        standpipe: set[str] | frozenset[str],
    ) -> SizingContext:
        return SizingContext(
            max_supply_velocity=self.max_supply_velocity,
            max_fire_velocity=self.max_fire_velocity,
            max_duct_velocity=self.max_duct_velocity,
            drainage_slope=self.drainage_slope,
            drainage_fill_ratio=self.drainage_fill_ratio,
            drainage_manning_n=self.drainage_manning_n,
            pipe_material=self.pipe_material,
            duct_shape=self.duct_shape,
            duct_method=self.duct_method,
            duct_equal_friction_pa=self.duct_equal_friction_pa,
            duct_aspect_ratio=self.duct_aspect_ratio,
            system_head_static=self.system_head_static,
            system_resistance_k=self.system_resistance_k,
            air_system_resistance_k=self.air_system_resistance_k,
            hose_station_edge_ids=hose,
            standpipe_edge_ids=standpipe,
        )


@dual_dataclass
class EdgeSizing:
    """Sizing outcome for one edge."""
    edge_id: str
    service: Any
    flow: FlowRate
    diameter: Diameter
    velocity: Velocity
    width: Length | None = None
    height: Length | None = None
    over_capacity: bool = False
    stack_raised_for_branch: bool = False
    flow_from_id: str | None = None
    self_cleansing_ok: bool = True
    loop_unbalanced: bool = False
    demand_curve_extrapolated: bool = False
    below_code_minimum: bool = False

    @property
    def is_rectangular(self) -> bool:
        return self.width is not None and self.height is not None

    def with_flow_from(self, from_id: str | None) -> EdgeSizing:
        return EdgeSizing(
            edge_id=self.edge_id,
            service=self.service,
            flow=self.flow,
            diameter=self.diameter,
            velocity=self.velocity,
            width=self.width,
            height=self.height,
            over_capacity=self.over_capacity,
            stack_raised_for_branch=self.stack_raised_for_branch,
            flow_from_id=from_id,
            self_cleansing_ok=self.self_cleansing_ok,
            loop_unbalanced=self.loop_unbalanced,
            demand_curve_extrapolated=self.demand_curve_extrapolated,
            below_code_minimum=self.below_code_minimum,
        )

    def with_bore(
        self,
        d: Diameter,
        v: Velocity,
        *,
        over_capacity: bool | None = None,
        flow: FlowRate | None = None,
    ) -> EdgeSizing:
        return EdgeSizing(
            edge_id=self.edge_id,
            service=self.service,
            flow=flow if flow is not None else self.flow,
            diameter=d,
            velocity=v,
            width=self.width,
            height=self.height,
            over_capacity=self.over_capacity if over_capacity is None else over_capacity,
            stack_raised_for_branch=self.stack_raised_for_branch,
            flow_from_id=self.flow_from_id,
            self_cleansing_ok=self.self_cleansing_ok,
            loop_unbalanced=self.loop_unbalanced,
            demand_curve_extrapolated=self.demand_curve_extrapolated,
            below_code_minimum=self.below_code_minimum,
        )

    def with_loop_unbalanced(self, value: bool) -> EdgeSizing:
        return EdgeSizing(
            edge_id=self.edge_id,
            service=self.service,
            flow=self.flow,
            diameter=self.diameter,
            velocity=self.velocity,
            width=self.width,
            height=self.height,
            over_capacity=self.over_capacity,
            stack_raised_for_branch=self.stack_raised_for_branch,
            flow_from_id=self.flow_from_id,
            self_cleansing_ok=self.self_cleansing_ok,
            loop_unbalanced=value,
            demand_curve_extrapolated=self.demand_curve_extrapolated,
            below_code_minimum=self.below_code_minimum,
        )

    def with_demand_curve_extrapolated(self, value: bool) -> EdgeSizing:
        return EdgeSizing(
            edge_id=self.edge_id,
            service=self.service,
            flow=self.flow,
            diameter=self.diameter,
            velocity=self.velocity,
            width=self.width,
            height=self.height,
            over_capacity=self.over_capacity,
            stack_raised_for_branch=self.stack_raised_for_branch,
            flow_from_id=self.flow_from_id,
            self_cleansing_ok=self.self_cleansing_ok,
            loop_unbalanced=self.loop_unbalanced,
            demand_curve_extrapolated=value,
            below_code_minimum=self.below_code_minimum,
        )

    def with_gravity_flags(
        self,
        *,
        raised: bool | None = None,
        below_minimum: bool | None = None,
    ) -> EdgeSizing:
        return EdgeSizing(
            edge_id=self.edge_id,
            service=self.service,
            flow=self.flow,
            diameter=self.diameter,
            velocity=self.velocity,
            width=self.width,
            height=self.height,
            over_capacity=self.over_capacity,
            stack_raised_for_branch=(
                self.stack_raised_for_branch if raised is None else raised
            ),
            flow_from_id=self.flow_from_id,
            self_cleansing_ok=self.self_cleansing_ok,
            loop_unbalanced=self.loop_unbalanced,
            demand_curve_extrapolated=self.demand_curve_extrapolated,
            below_code_minimum=(
                self.below_code_minimum if below_minimum is None else below_minimum
            ),
        )


@dual_kwargs
def same_bent_pipe_legs(
    a: Any,
    b: Any,
    sa: EdgeSizing | None,
    sb: EdgeSizing | None,
) -> bool:
    """Round L fix — true when two legs of a bend chain are the same pipe on paper."""
    a_dn = sa.diameter.in_millimeters if sa is not None else None
    b_dn = sb.diameter.in_millimeters if sb is not None else None
    a_w = sa.width.in_millimeters if (sa is not None and sa.width is not None) else None
    b_w = sb.width.in_millimeters if (sb is not None and sb.width is not None) else None
    a_h = sa.height.in_millimeters if (sa is not None and sa.height is not None) else None
    b_h = sb.height.in_millimeters if (sb is not None and sb.height is not None) else None
    return (
        a.pipe_product == b.pipe_product
        and a.duct_product == b.duct_product
        and a.size_override == b.size_override
        and a_dn == b_dn
        and a_w == b_w
        and a_h == b_h
    )


export_camel_aliases(globals())
