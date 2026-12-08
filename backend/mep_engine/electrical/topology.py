"""Pure feeder-topology normalization for electrical projects.

Ported verbatim from packages/mechx_engine/lib/electrical/topology.dart.
"""
from __future__ import annotations

from .model import ElectricalCircuit, ElectricalPanel, PanelSource


def sanitize_feeder_topology(panels: list[ElectricalPanel]) -> list[ElectricalPanel]:
    """Normalize feeder circuit topology across a panel list.

    Identity-preserving: returns the same list instance if nothing changes, and
    reuses unchanged panel instances within modified lists. Idempotent.
    """
    if not panels:
        return panels

    panel_by_id: dict[str, ElectricalPanel] = {p.id: p for p in panels}

    # Rule 1: Remove feeder circuits with invalid targets.
    live_feeders_by_target: dict[str, list[ElectricalCircuit]] = {}
    any_circuits_removed = False

    for panel in panels:
        cleaned_circuits: list[ElectricalCircuit] = []
        for circuit in panel.circuits:
            target_panel_id = circuit.feeds_panel_id
            if target_panel_id is not None and len(target_panel_id) > 0:
                if target_panel_id in panel_by_id:
                    cleaned_circuits.append(circuit)
                    live_feeders_by_target.setdefault(target_panel_id, []).append(circuit)
            elif target_panel_id is None:
                cleaned_circuits.append(circuit)
            # else target_panel_id == '' -> drop circuit (rule 1)

        if len(cleaned_circuits) != len(panel.circuits):
            panel_by_id[panel.id] = panel.copy_with(circuits=cleaned_circuits)
            any_circuits_removed = True

    # Rule 2 & 3: Repair back-pointers.
    any_changed = False
    result_panels: list[ElectricalPanel] = []

    for original_panel in panels:
        panel = panel_by_id[original_panel.id]
        feeding_circuits = live_feeders_by_target.get(panel.id, [])
        has_single_feeder = len(feeding_circuits) == 1
        single_feeder_id = feeding_circuits[0].id if has_single_feeder else None

        back_pointer_is_valid = False
        if panel.fed_by_circuit_id is not None:
            for current_panel in panel_by_id.values():
                for circuit in current_panel.circuits:
                    if circuit.id == panel.fed_by_circuit_id and circuit.feeds_panel_id == panel.id:
                        back_pointer_is_valid = True
                        break
                if back_pointer_is_valid:
                    break

        if panel.fed_by_circuit_id is not None and not back_pointer_is_valid:
            panel = panel.copy_with(
                source_type=PanelSource.utility,
                clear_fed_by_circuit_id=True,
            )
            any_changed = True

        if has_single_feeder and panel.fed_by_circuit_id != single_feeder_id:
            panel = panel.copy_with(
                source_type=PanelSource.feeder,
                fed_by_circuit_id=single_feeder_id,
            )
            any_changed = True

        result_panels.append(panel)

    if not any_changed and not any_circuits_removed:
        return panels

    return result_panels


sanitizeFeederTopology = sanitize_feeder_topology
