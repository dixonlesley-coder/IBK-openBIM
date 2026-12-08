"""Sub-panel presets — convenience data for auto-populating a newly dropped sub-panel.

Ported verbatim from packages/mechx_engine/lib/electrical/panel_templates.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .headroom import HeadroomSpec
from .load_kind import LoadKind


@dataclass(frozen=True, init=False, slots=True)
class PanelTemplateCircuit:
    """One canned circuit in an ElectricalPanelTemplate."""
    kind: LoadKind
    name: str
    load_w: float
    motor_kw: float | None
    phases: int | None

    def __init__(
        self,
        kind: LoadKind,
        name: str,
        load_w: float | None = None,
        motor_kw: float | None = None,
        phases: int | None = None,
        *,
        loadW: float | None = None,
        motorKw: float | None = None,
    ) -> None:
        lw = loadW if loadW is not None else load_w
        mkw = motorKw if motorKw is not None else motor_kw
        if lw is None:
            raise TypeError("PanelTemplateCircuit requires load_w / loadW")
        object.__setattr__(self, "kind", LoadKind(kind))
        object.__setattr__(self, "name", str(name))
        object.__setattr__(self, "load_w", float(lw))
        object.__setattr__(self, "motor_kw", float(mkw) if mkw is not None else None)
        object.__setattr__(self, "phases", int(phases) if phases is not None else None)

    @property
    def loadW(self) -> float:
        return self.load_w

    @property
    def motorKw(self) -> float | None:
        return self.motor_kw


@dataclass(frozen=True, init=False, slots=True)
class ElectricalPanelTemplate:
    """A named preset for a sub-panel — typical circuit list + suggested HeadroomSpec."""
    id: str
    label: str
    circuits: list[PanelTemplateCircuit]
    headroom: HeadroomSpec | None

    def __init__(
        self,
        id: str,
        label: str,
        circuits: Sequence[PanelTemplateCircuit],
        headroom: HeadroomSpec | None = None,
    ) -> None:
        object.__setattr__(self, "id", str(id))
        object.__setattr__(self, "label", str(label))
        object.__setattr__(self, "circuits", list(circuits))
        object.__setattr__(self, "headroom", headroom)


_DEFAULT_TEMPLATE_HEADROOM = HeadroomSpec(spare_percentage=20.0, spare_ways=2)

_LIGHTING_TEMPLATE = ElectricalPanelTemplate(
    id="lighting",
    label="Lighting panel",
    circuits=[
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 1", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 2", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 3", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 4", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — utility", load_w=2000.0),
    ],
    headroom=_DEFAULT_TEMPLATE_HEADROOM,
)

_POWER_TEMPLATE = ElectricalPanelTemplate(
    id="power",
    label="Power panel",
    circuits=[
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 1", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 2", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 3", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 4", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.hvac, name="Air-con", load_w=2500.0, phases=1),
    ],
    headroom=_DEFAULT_TEMPLATE_HEADROOM,
)

_MIXED_TEMPLATE = ElectricalPanelTemplate(
    id="mixed",
    label="Mixed panel",
    circuits=[
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 1", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.lighting, name="Lighting — zone 2", load_w=1200.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 1", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.socket, name="Sockets — zone 2", load_w=2000.0),
        PanelTemplateCircuit(kind=LoadKind.hvac, name="Air-con", load_w=2500.0, phases=1),
    ],
    headroom=_DEFAULT_TEMPLATE_HEADROOM,
)

k_panel_templates: list[ElectricalPanelTemplate] = [
    _LIGHTING_TEMPLATE,
    _POWER_TEMPLATE,
    _MIXED_TEMPLATE,
]
kPanelTemplates = k_panel_templates


def panel_template_by_id(template_id: str) -> ElectricalPanelTemplate | None:
    """Look up a built-in template by id. Returns None for unknown id."""
    for t in k_panel_templates:
        if t.id == template_id:
            return t
    return None


panelTemplateById = panel_template_by_id
