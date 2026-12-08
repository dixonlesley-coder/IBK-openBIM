"""Pure electrical connectivity and layout placement detector.

Ported verbatim from packages/mechx_engine/lib/electrical/connectivity.dart.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..standards.profile import _DartStrEnum
from .model import ElectricalPanel, ElectricalProject


class ElectricalConnectivityDefectKind(_DartStrEnum):
    """What kind of electrical connectivity problem a panel has."""
    unfedPanel = "unfedPanel"


@dataclass(frozen=True, init=False, slots=True)
class ElectricalConnectivityDefect:
    """One detected electrical connectivity defect: offending panel_id and kind."""
    panel_id: str
    kind: ElectricalConnectivityDefectKind

    def __init__(
        self,
        panel_id: str | None = None,
        kind: ElectricalConnectivityDefectKind | None = None,
        *,
        panelId: str | None = None,
    ) -> None:
        pid = panelId if panelId is not None else panel_id
        if pid is None or kind is None:
            raise TypeError("ElectricalConnectivityDefect requires panel_id and kind")
        object.__setattr__(self, "panel_id", str(pid))
        object.__setattr__(self, "kind", ElectricalConnectivityDefectKind(kind))

    @property
    def panelId(self) -> str:
        return self.panel_id

    @property
    def is_unfed_panel(self) -> bool:
        return self.kind is ElectricalConnectivityDefectKind.unfedPanel

    @property
    def isUnfedPanel(self) -> bool:
        return self.is_unfed_panel


def unfed_panels_of(project: ElectricalProject) -> list[ElectricalPanel]:
    """The un-fed boards of project in list order (not referenced by any circuit.feeds_panel_id)."""
    fed: set[str] = {
        c.feeds_panel_id
        for p in project.panels
        for c in p.circuits
        if c.feeds_panel_id is not None and len(c.feeds_panel_id) > 0
    }
    return [p for p in project.panels if p.id not in fed]


unfedPanelsOf = unfed_panels_of


def service_entrance_panel_ids(project: ElectricalProject) -> set[str]:
    """Legitimate SERVICE ROOTS among the un-fed boards (E-1, rules 0-3)."""
    unfed = unfed_panels_of(project)
    if not unfed:
        return set()
    genset_declared = project.sources is not None and getattr(project.sources, "generator", None) is not None
    legit: set[str] = set()
    for p in unfed:
        if p.service_entrance is True:
            legit.add(p.id)
    if unfed[0].service_entrance is None:
        legit.add(unfed[0].id)

    units = project.transformer_units
    sections = units if (units is not None and units >= 1) else (2 if project.dual_transformer else 1)
    for p in unfed:
        if len(legit) >= sections:
            break
        if p.id in legit or p.service_entrance is False:
            continue
        if p.essential and genset_declared:
            continue
        legit.add(p.id)

    if genset_declared:
        for p in unfed:
            if p.essential:
                legit.add(p.id)

    if not legit:
        legit.add(unfed[0].id)
    return legit


serviceEntrancePanelIds = service_entrance_panel_ids


def study_service_root_ids(project: ElectricalProject) -> set[str]:
    """Service roots counted by the supply study: every un-fed board not explicitly service_entrance == False."""
    unfed = unfed_panels_of(project)
    if not unfed:
        return set()
    out: set[str] = {p.id for p in unfed if p.service_entrance is not False}
    if not out:
        out.add(unfed[0].id)
    return out


studyServiceRootIds = study_service_root_ids


def electrical_connectivity_defects(project: ElectricalProject) -> list[ElectricalConnectivityDefect]:
    """Detect every unconnected sub-panel in project, sorted by panel_id."""
    if len(project.panels) <= 1:
        return []
    legit = service_entrance_panel_ids(project)
    defects: list[ElectricalConnectivityDefect] = []
    for p in unfed_panels_of(project):
        if p.id in legit:
            continue
        defects.append(
            ElectricalConnectivityDefect(
                panel_id=p.id,
                kind=ElectricalConnectivityDefectKind.unfedPanel,
            )
        )
    defects.sort(key=lambda d: d.panel_id)
    return defects


electricalConnectivityDefects = electrical_connectivity_defects


@dataclass(frozen=True, init=False, slots=True)
class ElectricalPlacementDefect:
    """One board's placement gaps on the electrical layouts."""
    panel_id: str
    panel_unplaced: bool
    unplaced_load_count: int

    def __init__(
        self,
        panel_id: str | None = None,
        panel_unplaced: bool | None = None,
        unplaced_load_count: int | None = None,
        *,
        panelId: str | None = None,
        panelUnplaced: bool | None = None,
        unplacedLoadCount: int | None = None,
    ) -> None:
        pid = panelId if panelId is not None else panel_id
        pu = panelUnplaced if panelUnplaced is not None else panel_unplaced
        ulc = unplacedLoadCount if unplacedLoadCount is not None else unplaced_load_count
        if pid is None or pu is None or ulc is None:
            raise TypeError("ElectricalPlacementDefect missing required arguments")
        object.__setattr__(self, "panel_id", str(pid))
        object.__setattr__(self, "panel_unplaced", bool(pu))
        object.__setattr__(self, "unplaced_load_count", int(ulc))

    @property
    def panelId(self) -> str:
        return self.panel_id

    @property
    def panelUnplaced(self) -> bool:
        return self.panel_unplaced

    @property
    def unplacedLoadCount(self) -> int:
        return self.unplaced_load_count

    def __str__(self) -> str:
        return (
            f"ElectricalPlacementDefect({self.panel_id}, "
            f"panelUnplaced: {str(self.panel_unplaced).lower()}, loads: {self.unplaced_load_count})"
        )


def electrical_placement_defects(project: ElectricalProject) -> list[ElectricalPlacementDefect]:
    """Every board with something not yet placed on an electrical layout, once layout work has started."""
    any_placed = any(
        p.layout_pos is not None
        or any(c.feeds_panel_id is None and c.load_pos is not None for c in p.circuits)
        for p in project.panels
    )
    if not any_placed:
        return []
    out: list[ElectricalPlacementDefect] = []
    for p in project.panels:
        loads = sum(1 for c in p.circuits if c.feeds_panel_id is None and c.load_pos is None)
        unplaced = p.layout_pos is None
        if unplaced or loads > 0:
            out.append(
                ElectricalPlacementDefect(
                    panel_id=p.id,
                    panel_unplaced=unplaced,
                    unplaced_load_count=loads,
                )
            )
    out.sort(key=lambda d: d.panel_id)
    return out


electricalPlacementDefects = electrical_placement_defects
