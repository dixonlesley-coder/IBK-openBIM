"""The registry as outside agents see it (the opentakeoff MCP server's ``/api/mcp/tools``): the same tools,
validation, and canvas adapter as the in-app agent.
"""
from __future__ import annotations

import re

from agent_core.registry import Context, Registry

PREFIX = "model_"

# The workflow stage of each app tool, for staged exposure (setup / measure / revise / handoff; the MCP server opens a
# stage with open_tool_stage). Everything not named under measure/revise/handoff is setup: reading, orienting, and the
# project's own setup, which does write (a sheet's scale, the project's name and info, pages, documents, bid terms, the
# company library). Setup is not read-only; the MCP server's stage descriptions say so.
_MEASURE = re.compile(r"(^propose_(takeoff|candidates|symbol_count|line|wall|ceiling|count)|_takeoff$|^trace_|^detect_|"
                      r"^symbol_sweep|^derive_|^floor_model|^process_floor|^combine_candidates|^count_|^measure_|"
                      r"^run_takeoff|^place_|^sweep_|_sweep$|^one_click|^propose_floor|^find_doors$)")
_REVISE = re.compile(r"(^revise_|^withdraw_|^correct_|^edit_|^delete_|^set_|^split_|^duplicate_|^add_condition|"
                     r"^propose_(condition|price|quantity|coverage|estimate|shape|spec|library|inbox)|^log_correction|"
                     r"^annotate|^mark_|^link_|^scope_|^create_rfi|^resolve_rfi|^raise_decision|^apply_|^record_|"
                     r"^accept_|^reject_|^review_|^keep_|^draft_|^move_condition)")
_HANDOFF = re.compile(r"(^export_|^build_estimate|^estimate_summary|^send_|_summary$|^rfi_(email|package)|^priced_|"
                      r"^bid_|^compare_takeoffs|^verify_takeoff|^draft_rfqs$)")   # RFQs go out with the hand-off (trade round
# 2026-11-21: two fresh agents opened "handoff" for the vendor RFQs, didn't find draft_rfqs in "revise" and gave up)


# Named stages that the patterns get wrong, matching the open-source server's table (mcp/app/oscompat.js STAGE). A sheet's
# scale comes before any measuring, so set_scale is setup like the open-source server's (live 2026-11-27: under "set_" it
# sat in "revise", unlisted at the start, and an agent told the person it had no way to scale a sheet). A takeoff names its
# conditions as it measures, and the trade rollups are measurements.
_STAGE = {
    # before anything is measured: a sheet's scale, the project's own information and templates, and the company's setup
    # by chat (library files, a bid invite in the Inbox) - none of it is an "edit", whatever the name starts with
    "set_scale": "setup", "read_printed_scale": "setup", "confirm_printed_scales": "setup", "set_project_info": "setup", "set_project_library": "setup",
    "draft_company_setup": "setup", "draft_library_assemblies": "setup", "keep_library_file": "setup",
    "propose_library_assistance": "setup", "propose_inbox_action": "setup", "review_saved_workflow": "setup",
    # read-only, whatever the name starts with: what is drawn and where takeoffs overlap is read before any edit
    # (review 2026-12-03: scope_duplicates sat in "revise" beside the edits)
    "scope_duplicates": "setup",
    # a takeoff names its conditions as it measures, corrects and checks its own proposals (propose -> verify -> revise
    # or withdraw, the measuring tools' own instructions) and sets a typical unit's multiplier or a roll's setup
    "add_condition": "measure", "duplicate_condition": "measure", "set_multiplier": "measure", "set_roll_setup": "measure",
    "revise_proposal": "measure", "withdraw_proposal": "measure", "verify_takeoff": "measure",
    "correct_accepted_shapes": "measure",
    "electrical_rollup": "measure", "plumbing_rollup": "measure",
    # the estimate edits are checked against the summary as they are made
    "estimate_summary": "revise",
    # what goes out to the GC and the vendors goes with the hand-off
    "draft_proposal_email": "handoff", "draft_po": "handoff",
    # iSystem Engineered MEP & Bidirectional IFC4
    "mep_get_summary": "setup", "mep_list_issues": "setup", "mep_list_clashes": "setup",
    "mep_get_panel_schedule": "setup", "mep_get_equipment_schedule": "setup", "mep_get_bom": "setup",
    "mep_get_riser_layout": "setup", "mep_get_electrical_sld": "setup",
    "mep_propose_building_levels": "setup", "mep_import_mechx": "setup", "mep_import_ifc": "setup",
    "mep_propose_rooms": "measure", "mep_propose_network_runs": "measure",
    "mep_propose_electrical_panels": "measure", "mep_propose_from_takeoff": "measure",
    "mep_propose_from_plan_vectors": "measure", "mep_solve": "measure", "mep_sync_electrical_duties": "measure",
    "mep_propose_elevation_offset": "revise",
    "mep_propose_bom_to_estimate": "handoff", "mep_export_ifc": "handoff", "mep_export_calc_report": "handoff",
    # Unified 3D BIM pipeline
    "bim_detect_levels": "setup", "bim_align_sheets": "setup",
    "bim_build_3d": "measure",
    "bim_export_unified_ifc": "handoff",
    # Comprehensive software control tools
    "list_sheets": "setup", "delete_sheets": "setup", "rename_sheet": "setup", "void_sheet": "setup",
    "list_voided_sheets": "setup", "check_document_removal": "setup", "remove_document": "setup",
    "restore_document": "setup", "unsplit_document": "setup",
    "rotate_sheet_pages": "setup", "reorder_sheet_pages": "setup", "delete_sheet_pages": "setup",
    "extract_sheet_pages": "setup", "merge_sheet_pdfs": "setup", "insert_sheet_pages": "setup",
    "rebuild_plan_index": "setup", "reread_plan_index": "setup", "stop_plan_index": "setup",
    "rematch_addendum": "setup", "delete_addendum": "setup", "preview_slip_sheet": "setup",
    "apply_slip_sheet": "revise",
    "set_project_status": "setup", "set_bid_date": "setup", "set_project_owner": "setup",
    "set_takeoff_mode": "setup", "set_project_address": "setup", "set_gc_contact": "setup",
    "get_project_readiness": "setup", "get_project_digest": "setup", "get_project_capabilities": "setup",
    "set_project_work_packages": "setup", "toggle_project_suite": "setup",
    "get_project_ai_settings": "setup", "set_project_ai_settings": "setup",
    "get_dashboard": "setup", "list_company_suites": "setup", "set_company_suites": "setup",
    "list_trade_catalog": "setup", "list_project_templates": "setup", "save_project_template": "setup",
    "delete_project_template": "setup", "list_condition_library": "setup",
    "save_condition_library_entry": "setup", "update_condition_library_entry": "setup",
    "delete_condition_library_entry": "setup", "read_costbook": "setup", "update_costbook_entry": "setup",
    "delete_costbook_entry": "setup", "bulk_adjust_costbook": "setup", "list_contacts_directory": "setup",
    "add_contact_person": "setup", "update_contact_person": "setup", "delete_contact_person": "setup",
    "update_company_settings": "setup", "get_ai_provider_status": "setup", "configure_ai_provider": "setup",
    "get_cloud_backup_status": "setup", "update_cloud_backup_settings": "setup", "run_cloud_backup": "setup",
    "get_ai_takeoff_scope": "setup", "list_ai_takeoff_runs": "setup", "get_ai_takeoff_run": "setup",
    "stop_ai_takeoff_run": "setup", "start_ai_takeoff": "measure",
    "get_rebar_details": "setup", "save_rebar_details": "revise", "extract_rebar_details": "measure",
    "auto_count_rebar": "measure", "sync_rebar_to_canvas": "measure",
    "get_bim_model": "setup", "save_bim_model": "revise", "set_bim_sheet_alignment": "setup",
    "update_bim_element": "revise", "delete_bim_element": "revise", "accept_bim_proposals": "revise",
    "mep_straighten_runs": "measure", "mep_auto_place_terminals": "measure",
    "mep_duplicate_floor": "measure", "mep_export_mechx": "handoff",
    "list_overlaps": "setup", "list_canvas_revisions": "setup", "list_bid_snapshots": "setup",
    "get_estimate_provenance": "setup", "get_estimate_diff": "revise", "get_estimating_rules": "setup",
    "list_corrections": "setup", "list_project_changes": "setup", "get_client_readiness": "handoff",
    "get_proposal_layout": "handoff", "save_proposal_layout": "handoff",
    "accept_bid": "handoff", "create_share_link": "handoff", "create_accept_link": "handoff",
    "export_boq": "handoff", "export_rooms": "handoff", "export_bid_summary": "handoff",
    "export_purchase_orders": "handoff",
    "list_change_orders": "handoff", "create_change_order": "handoff", "get_change_order": "handoff",
    "update_change_order": "handoff", "set_change_order_status": "handoff",
    "list_purchase_orders": "handoff", "get_purchase_order": "handoff",
    "update_purchase_order": "handoff", "set_purchase_order_status": "handoff",
}


def stage_of(name: str) -> str:
    if name in _STAGE:
        return _STAGE[name]
    if _HANDOFF.search(name):
        return "handoff"
    if _MEASURE.search(name):
        return "measure"
    if _REVISE.search(name):
        return "revise"
    return "setup"


def _registry(project_id, token="", base_url="", approved=False, **ctx) -> Registry:
    c = Context(project_id=project_id, token=token, base_url=base_url, approved=approved, **ctx)
    return Registry(c)


def catalog(project_id: str | None = None, **ctx) -> list[dict]:
    reg = _registry(project_id, **ctx)
    out = [{"name": n, "description": s["description"], "input_schema": s["input_schema"], "source": "app",
            "stage": stage_of(n)} for n, s in reg.local.items()]
    for e in reg.models.values():
        schema = {"type": "object", "properties": {
            **(e.input_schema.get("properties") or {}),
            "confirmed": {"type": "boolean", "description": f"true once the person agreed to the price ({e.price_text()})"}},
            "required": list(e.input_schema.get("required") or [])}
        out.append({"name": (PREFIX + e.name) if e.name in reg.local else e.name, "description":
                    f"{e.title} ({e.kind}; classes: {', '.join(e.classes) or 'any'}; {e.price_text()}; "
                    f"{'in My models' if e.access == 'use' else 'not added: ask the account owner to add it'}). "
                    + e.description, "input_schema": schema, "source": "ai_model", "price": e.price_text(),
                    "access": e.access, "origin": "ai"})
    return out


def run(name: str, args: dict | None, project_id: str | None = None, **ctx) -> dict:
    """{"json": ..., "is_error"?} for an app tool or a model entry."""
    args = dict(args or {})
    probe = _registry(project_id, **ctx)
    wanted = name[len(PREFIX):] if name.startswith(PREFIX) and name[len(PREFIX):] in probe.models else name
    if wanted in probe.models and not (wanted == name and name in probe.local):
        confirmed = args.pop("confirmed", False) is True
        reg = _registry(project_id, approved=confirmed, **ctx)
        res = reg.execute("run_model", {"model": wanted, "input": args, "confirmed": confirmed})
    else:
        res = probe.execute(name, args)
    return {k: v for k, v in res.items() if not k.startswith("_")}
