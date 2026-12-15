"""Tool effects are descriptive contracts, never proof of authorization.

Model arguments describe what a call may attempt. Domain routes remain the
authority for access, revisions and manager delegation. Later policy checks
can consume this metadata without relying on the legacy rendering ``kind``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any


class Effect(str, Enum):
    READ = "read"
    CHANGE_TARGET = "change_target"
    PROPOSE = "propose"
    WITHDRAW_PROPOSAL = "withdraw_proposal"
    MUTATE = "mutate"
    CORRECT_ACCEPTED = "correct_accepted"
    DESTRUCTIVE = "destructive"
    PAID_WORK = "paid_work"
    EXPORT = "export"
    FEEDBACK = "feedback"


class Authority(str, Enum):
    SEAT = "authenticated_seat"
    PROJECT = "project_actor"
    OWN_PROPOSAL = "own_pending_proposal"
    MANAGER_DELEGATION = "active_manager_delegation"
    EXPLICIT_ACTION = "explicit_action_authority"


class Coverage(str, Enum):
    STATE = "state_snapshot"
    FILTERED = "filtered_or_capped"
    REGION = "requested_region"
    SEARCH = "search_with_unsearched_or_withheld"
    OPERATION = "operation_result"


@dataclass(frozen=True)
class ConditionalEffect:
    argument: str
    effects: frozenset[Effect]
    prerequisites: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolEffects:
    effects: frozenset[Effect]
    authority: Authority = Authority.PROJECT
    prerequisites: tuple[str, ...] = ("project_access",)
    coverage: Coverage = Coverage.OPERATION
    conditional: tuple[ConditionalEffect, ...] = ()

    def resolve(self, args: dict[str, Any] | None = None) -> ToolEffects:
        """Resolve potential effects; boolean flags are not authorization."""
        effects = set(self.effects)
        requirements = list(self.prerequisites)
        for rule in self.conditional:
            if (args or {}).get(rule.argument) is True:
                effects.update(rule.effects)
                requirements.extend(rule.prerequisites)
        return replace(self, effects=frozenset(effects),
                       prerequisites=tuple(dict.fromkeys(requirements)), conditional=())

    @property
    def changes_domain(self) -> bool:
        return bool(self.effects & {Effect.PROPOSE, Effect.WITHDRAW_PROPOSAL,
                                   Effect.MUTATE, Effect.CORRECT_ACCEPTED,
                                   Effect.DESTRUCTIVE, Effect.PAID_WORK, Effect.FEEDBACK})

    def as_dict(self) -> dict[str, Any]:
        return {"effects": sorted(e.value for e in self.effects),
                "authority": self.authority.value,
                "prerequisites": list(self.prerequisites),
                "coverage": self.coverage.value,
                "conditional": [{"argument": r.argument,
                                 "effects": sorted(e.value for e in r.effects),
                                 "prerequisites": list(r.prerequisites)} for r in self.conditional]}


R = Effect.READ
M = Effect.MUTATE
P = Effect.PROPOSE
CONTRACTS: dict[str, ToolEffects] = {}


def _group(names: str, *effects: Effect, authority: Authority = Authority.PROJECT,
           prerequisites: tuple[str, ...] = ("project_access",),
           coverage: Coverage = Coverage.OPERATION,
           conditional: tuple[ConditionalEffect, ...] = ()) -> None:
    for name in names.split():
        if name in CONTRACTS:
            raise ValueError(f"duplicate tool effect contract: {name}")
        CONTRACTS[name] = ToolEffects(frozenset(effects), authority, prerequisites, coverage, conditional)


_group("get_project_model list_alternates list_rfis list_decisions get_project_library "
       "parse_status estimate_summary scope_duplicates preview_estimate_template get_estimate_proposals", R,
       coverage=Coverage.STATE)
_group("get_annotations get_plan_index get_sheet_graph resolve_tag list_sheet_revisions compare_sheets list_annotations verify_takeoff", R,
       coverage=Coverage.FILTERED)
_group("get_agent_operation", R, coverage=Coverage.OPERATION)
# the project record's answers (project_record/answers.py): reads of the linked record
_group("lookup_mark room_facts door_facts get_record search_record schedule_facts count_facts sheet_facts project_facts "
       "spec_facts", R, coverage=Coverage.FILTERED)
_group("project_status project_review", R, coverage=Coverage.STATE)
# a proposed record correction: a review card only; a person's session confirms it (POST /record/correct refuses agents)
_group("correct_record", R, P, prerequisites=("project_edit_access", "explicit_correction_request"))
_group("find_saved_workflows get_workflow_memory review_saved_workflow", R,
       prerequisites=("project_edit_access", "current_personal_seat", "learning_consent", "learning_agent_enabled"),
       coverage=Coverage.FILTERED)
_group("read_project_notes read_project_records", R, coverage=Coverage.FILTERED)
_group("read_project_info", R, prerequisites=("project_access", "source_sheet"), coverage=Coverage.FILTERED)
_group("fill_project_info", R, M, prerequisites=("project_access", "source_sheet"))
_group("set_project_info set_proposal_warranty", R, M)
_group("rename_project", R, M, prerequisites=("project_edit_access",))
_group("get_estimate_review_context read_review_evidence", R, coverage=Coverage.FILTERED)
_group("propose_estimate_review", R, P, prerequisites=("project_edit_access", "current_review_revision", "exact_record_evidence"))
_group("read_library_assistance", R, authority=Authority.SEAT, prerequisites=("active_company_admin", "private_request_owner", "library_revision"))
_group("propose_library_assistance", R, P, authority=Authority.SEAT, prerequisites=("active_company_admin", "private_request_owner", "library_revision", "validated_draft"))
_group("read_library_intake", R, authority=Authority.SEAT, prerequisites=("active_company_admin", "intake_owner"))
_group("add_attachments_to_library", R, P, authority=Authority.SEAT, prerequisites=("active_company_admin",))
_group("preview_library_import draft_library_assemblies keep_library_file", R, P, authority=Authority.SEAT,
       prerequisites=("active_company_admin", "intake_owner", "validated_draft"))
_group("get_spec_index get_spec_sections get_spec_coverage", R, coverage=Coverage.FILTERED)
_group("read_spec_clause read_spec_section quote_spec_clause get_spec_instructions read_spec_instruction", R, prerequisites=("project_access","source_revision"),coverage=Coverage.FILTERED)
_group("search_specifications", R, prerequisites=("project_access","source_revision"),coverage=Coverage.SEARCH)
_group("get_spec_requirements read_spec_requirement", R, prerequisites=("project_access","source_revision"),coverage=Coverage.FILTERED)
_group("propose_spec_requirement", R,P, prerequisites=("project_access","source_revision","work_package_context"),coverage=Coverage.OPERATION)
_group("index_specification", R,M, prerequisites=("project_access","source_revision","local_parser_runtime"),coverage=Coverage.OPERATION)
_group("process_floor_sheet", R, M, prerequisites=("project_edit_access", "source_sheet", "physical_scale"), coverage=Coverage.OPERATION)
_group("preview_takeoff_sheets", R, coverage=Coverage.STATE)
_group("get_candidate get_candidate_image get_candidates_image", R, prerequisites=("project_access", "actor_scoped_candidate", "source_revision", "calibration_dependencies"), coverage=Coverage.REGION)
_group("combine_candidates", R, prerequisites=("project_access", "actor_scoped_candidate", "source_revision", "calibration_dependencies"))
_group("list_candidates", R, prerequisites=("project_access", "actor_scoped_candidate", "source_revision"), coverage=Coverage.FILTERED)
_group("propose_candidates", R, P, prerequisites=("project_access", "actor_scoped_candidate", "source_revision", "calibration_dependencies", "compatible_condition"))
_group("read_sheet_text verify_drawing_evidence find_text read_drawn_doors read_printed_scale get_sheet_image get_sheet_vectors trace_room one_click "
       "get_wall_model read_room_finish_schedule", R,
       prerequisites=("project_access", "source_sheet"), coverage=Coverage.REGION)
_group("search_drawings symbol_sweep reconcile_rooms query_table read_drawing_links find_schedule name_sheets sheet_references compare_takeoffs schedule_plan_match", R, coverage=Coverage.SEARCH)
_group("read_costbook_records discover_tools takeoff_method list_projects list_library resolve_materials draft_company_setup", R, authority=Authority.SEAT,
       prerequisites=("authenticated_seat",), coverage=Coverage.FILTERED)
_group("list_inbox read_inbox_message search_job_mail read_mail_quote", R, authority=Authority.SEAT, prerequisites=("authenticated_seat",), coverage=Coverage.FILTERED)
# reads the action an Inbox message offers; running it is the person's click in the Inbox (inbox_actions.execute)
_group("propose_inbox_action", R, authority=Authority.SEAT, prerequisites=("authenticated_seat",))
_group("open_project", R, Effect.CHANGE_TARGET, authority=Authority.SEAT,
       prerequisites=("authenticated_seat", "target_project_access"), coverage=Coverage.STATE)
_group("create_project", R, M, Effect.CHANGE_TARGET, authority=Authority.SEAT,
       prerequisites=("authenticated_seat", "project_creation_permission"))

_propose = (ConditionalEffect("propose", frozenset({P}), ("existing_condition",)),)
_group("detect_rooms trace_line", R, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "source_sheet"), conditional=_propose)
# the systems tracer: list and picture are reads; measure issues candidate IDs only (propose_candidates writes)
_group("list_systems get_systems_image list_system_stops read_riser_diagram", R, prerequisites=("project_access", "source_sheet"), coverage=Coverage.REGION)
_group("measure_systems", R, coverage=Coverage.SEARCH, prerequisites=("project_access", "source_sheet", "physical_scale"))
_group("floor_model_start", R, coverage=Coverage.STATE,
       prerequisites=("project_access", "source_sheet", "physical_scale", "floor_model_service"))
_group("open_sheet", R, Effect.CHANGE_TARGET, coverage=Coverage.STATE, prerequisites=("project_access", "source_sheet"))
# stitched sheets (stitch_tools.py): a working-surface change on the canvas, never a quantity; align is refused while
# takeoff lives on the stitch
_group("stitch_sheets align_stitch", R, M, coverage=Coverage.OPERATION, prerequisites=("project_edit_access", "source_sheet"))
_group("floor_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "physical_scale", "floor_model_service", "compatible_condition"))
_group("wall_finish_takeoff painter_trim_takeoff ceiling_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("trade_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("doors_windows_takeoff find_doors move_condition_trade", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("framing_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("run_takeoff", R, P, M, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("takeoff", R, P, M, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("roof_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("count_takeoff", R, P, coverage=Coverage.OPERATION,
       prerequisites=("project_access", "source_sheet", "compatible_condition"))
_group("floor_model_status", R, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "own_floor_model_job", "source_revision", "calibration_dependencies"))
_group("floor_model_click", R, coverage=Coverage.REGION,
       prerequisites=("project_access", "own_floor_model_job", "source_revision", "calibration_dependencies"))
# the trade suites (trade_suites_api.py): figure from shapes already taken off; propose:true writes pending build-up rows
_group("roof_accessories siding_takeoff soffit_fascia_takeoff glazing_takeoff ceiling_grid electrical_rollup plumbing_rollup concrete_card masonry_card earthwork_takeoff",
       R, P, coverage=Coverage.OPERATION, prerequisites=("project_access", "existing_condition"))
_group("derive_base", R, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "source_floor_shapes", "physical_scale"), conditional=_propose)
_group("derive_transitions", R, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "source_conditions", "physical_scale"), conditional=_propose)
_group("propose_missed_items", R, P, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "source_sheet", "existing_condition", "overlay_verification"))
_group("set_condition_height", R, P, coverage=Coverage.OPERATION, prerequisites=("project_access", "existing_condition"))
_group("propose_takeoff propose_symbol_count", R, P, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "source_sheet", "existing_condition", "overlay_verification"))
_group("elevation_wall_area", R, P, coverage=Coverage.REGION,
       prerequisites=("project_access", "source_sheet", "physical_scale", "existing_condition", "overlay_verification"))
_group("trace_open_area", R, coverage=Coverage.REGION,
       prerequisites=("project_access", "source_sheet", "physical_scale"), conditional=_propose)
_group("detect_pours", R, coverage=Coverage.REGION,
       prerequisites=("project_access", "source_sheet", "physical_scale"), conditional=_propose)
_group("propose_floor_from_walls", R, P, coverage=Coverage.REGION,
       prerequisites=("project_access", "source_sheet", "physical_scale", "existing_condition", "overlay_verification"))
# reads the plan's printed finish codes; apply:true moves pending proposals onto the condition their tag box names
_group("plan_finishes", R, coverage=Coverage.SEARCH, prerequisites=("project_access", "source_sheet"),
       conditional=(ConditionalEffect("apply", frozenset({P}), ("own_pending_proposal", "existing_condition")),))
_group("revise_proposal", R, P, authority=Authority.OWN_PROPOSAL,
       prerequisites=("project_access", "own_pending_proposal", "overlay_verification"))
_group("withdraw_proposal withdraw_condition_edit", R, Effect.WITHDRAW_PROPOSAL,
       authority=Authority.OWN_PROPOSAL, prerequisites=("project_access", "own_pending_proposal"))
_group("correct_accepted_shapes", R, Effect.CORRECT_ACCEPTED,
       authority=Authority.MANAGER_DELEGATION,
       prerequisites=("project_access", "annotations_revision", "active_manager_delegation",
                      "source_evidence", "protected_seals", "overlay_verification"))
# keep / delete / dismiss the shapes the PERSON named: one exact approval card, their click is the authority (shape_review.py)
_group("propose_shape_review", R, M, Effect.DESTRUCTIVE, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "annotations_revision", "approved_shape_review", "protected_seals"))
_group("propose_condition_edit", R, P,
       prerequisites=("project_access", "existing_condition", "source_evidence"))
_group("set_scale", R, P, prerequisites=("project_access",))
_group("confirm_printed_scales", R, P, prerequisites=("project_access",))   # set unconfirmed; the person confirms (ISSUE-06)
_group("raise_decision", R, P, M,
       prerequisites=("project_access", "estimate_revision", "source_evidence"))

_group("add_condition duplicate_condition split_condition set_multiplier annotate link_annotation edit_annotation "
       "mark_verdict set_project_library record_addendum", R, M)
_group("set_alternate log_correction create_rfi resolve_rfi add_bid_terms set_bid_terms", R, M,
       prerequisites=("project_access", "estimate_revision"))
CONTRACTS["log_correction"] = replace(CONTRACTS["log_correction"], effects=frozenset({R, M, Effect.FEEDBACK}))
_group("link_sheet_revision", R, P,
       prerequisites=("project_access", "source_revision_pair"))
_group("set_estimating_rule", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "explicit_setup_request"))
_group("set_roll_setup", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "existing_condition", "explicit_setup_request"))
_group("delete_verdict", R, M,
       prerequisites=("project_access", "own_agent_verdict", "protected_seals"))
_group("scope_merge delete_rfi", R, M, Effect.DESTRUCTIVE,
       authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "explicit_action_authority"))
CONTRACTS["delete_rfi"] = replace(CONTRACTS["delete_rfi"],
                                prerequisites=("project_access", "estimate_revision", "approved_exact_rfi_deletion"))
_group("build_estimate", R, M,
       prerequisites=("project_access", "estimate_revision", "accepted_quantities"))
# the canvas's Send to estimate: accepted shapes only; a submitted bid answers 423 unless the estimator confirmed
_group("send_takeoff_to_estimate", R, M,
       prerequisites=("project_access", "estimate_revision", "accepted_quantities", "unlocked_or_confirmed_bid"))
# drafts only: sending an RFQ is the person's click (POST /rfq/send refuses the assistant)
_group("draft_rfqs", R, M, prerequisites=("project_access", "estimate_revision"))
# drafts only, too: the proposal email waits on the Bid tab and draft POs on the Purchasing panel; the send routes
# (POST /proposal/send, /purchase-orders/{id}/send) refuse the assistant
_group("draft_proposal_email draft_po", R, M, prerequisites=("project_access",))
_group("propose_price_edit", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "approved_price_preview"))
# a quantity the person stated, onto its estimate line or as a typed line: the same exact-approval contract as a price
_group("propose_quantity_edit", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "approved_quantity_preview"))
# every price / pack / waste stated in one message, one approval for all of them (agent_runtime/estimate_changes.py)
_group("propose_estimate_changes", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "approved_price_preview"))
# a manufacturer's published coverage onto a line or price-list item: read back from the saved lookup, exact approval
_group("propose_coverage_edit", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "approved_coverage_preview"))
# the metered manufacturer search: spends AI credits, writes nothing (the candidates are saved for the approval card)
_group("find_manufacturer_coverage", R, Effect.PAID_WORK, coverage=Coverage.SEARCH,
       prerequisites=("project_access", "cost_budget"))
_group("apply_estimate_template", R, M, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "estimate_revision", "approved_template_preview"))
_group("add_attachments_to_project", M,
       prerequisites=("project_access", "validated_turn_attachments"))
_group("start_parse", R, coverage=Coverage.STATE,
       conditional=(ConditionalEffect("confirmed", frozenset({M, Effect.PAID_WORK}),
                                      ("paid_work_authority", "parser_enabled", "cost_budget")),))
_group("export_bidsheet export_condition_report export_proposal export_takeoff export_dxf export_marked_set", R, Effect.EXPORT,
       prerequisites=("project_access", "source_revision"))
_group("rfi_email rfi_package", R, coverage=Coverage.FILTERED)

# iSystem Engineered MEP & Bidirectional IFC4 tools (mep_mcp_tools.py)
_group("mep_get_summary mep_get_panel_schedule mep_get_equipment_schedule mep_get_riser_layout mep_get_electrical_sld",
       R, coverage=Coverage.STATE)
_group("mep_list_issues mep_list_clashes mep_get_bom", R, coverage=Coverage.FILTERED)
_group("mep_propose_building_levels mep_propose_rooms mep_propose_network_runs mep_propose_elevation_offset "
       "mep_propose_electrical_panels mep_propose_from_takeoff mep_propose_from_plan_vectors "
       "mep_propose_bom_to_estimate mep_sync_electrical_duties mep_import_ifc",
       R, P, coverage=Coverage.OPERATION, prerequisites=("project_access", "project_edit_access"))
_group("mep_solve mep_import_mechx", R, M, coverage=Coverage.OPERATION, prerequisites=("project_access",))
_group("mep_export_ifc mep_export_calc_report", R, Effect.EXPORT, prerequisites=("project_access",))
_group("bim_detect_levels bim_align_sheets", R, M, coverage=Coverage.OPERATION, prerequisites=("project_access", "project_edit_access"))
_group("bim_build_3d", R, P, coverage=Coverage.OPERATION, prerequisites=("project_access", "project_edit_access"))
_group("bim_export_unified_ifc", R, Effect.EXPORT, prerequisites=("project_access",))

# Comprehensive software control tools (software_control_tools.py)
_group("list_sheets list_voided_sheets check_document_removal preview_slip_sheet "
       "get_project_readiness get_project_digest get_project_capabilities get_project_ai_settings "
       "list_overlaps get_ai_takeoff_scope list_ai_takeoff_runs get_ai_takeoff_run "
       "list_canvas_revisions list_bid_snapshots get_estimate_provenance get_estimate_diff "
       "get_estimating_rules list_corrections list_project_changes get_client_readiness "
       "get_proposal_layout get_rebar_details get_bim_model list_change_orders get_change_order "
       "list_purchase_orders get_purchase_order list_issues get_project_contacts",
       R, coverage=Coverage.STATE)
_group("get_dashboard list_company_suites list_trade_catalog list_project_templates "
       "list_condition_library read_costbook list_contacts_directory get_ai_provider_status "
       "get_cloud_backup_status",
       R, authority=Authority.SEAT, prerequisites=("authenticated_seat",), coverage=Coverage.STATE)
_group("export_boq export_rooms export_bid_summary mep_export_mechx export_purchase_orders",
       R, Effect.EXPORT, prerequisites=("project_access",))
_group("rename_sheet void_sheet restore_document unsplit_document rotate_sheet_pages "
       "reorder_sheet_pages extract_sheet_pages merge_sheet_pdfs insert_sheet_pages "
       "rebuild_plan_index reread_plan_index stop_plan_index rematch_addendum apply_slip_sheet "
       "set_project_status set_bid_date set_project_owner set_takeoff_mode set_project_address "
       "set_gc_contact accept_bid create_share_link set_project_work_packages toggle_project_suite "
       "set_project_ai_settings review_overlap start_ai_takeoff stop_ai_takeoff_run "
       "restore_canvas_revision save_bid_snapshot set_scope_measure set_container_rounding "
       "set_attic_stock reprice_bid save_proposal_layout create_accept_link save_rebar_details "
       "extract_rebar_details auto_count_rebar sync_rebar_to_canvas save_bim_model "
       "set_bim_sheet_alignment update_bim_element accept_bim_proposals mep_straighten_runs "
       "mep_auto_place_terminals mep_duplicate_floor create_change_order update_change_order "
       "set_change_order_status update_purchase_order set_purchase_order_status answer_decision "
       "promote_decision_to_rfi update_issue add_project_material update_project_material "
       "apply_project_template",
       R, M, prerequisites=("project_access",))
_group("delete_sheets remove_document delete_sheet_pages delete_addendum remove_condition "
       "delete_canvas_revision delete_bid_snapshot delete_bim_element delete_decision "
       "delete_project_material",
       R, M, Effect.DESTRUCTIVE, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("project_access", "explicit_action_authority"))
_group("set_company_suites save_project_template save_condition_library_entry "
       "update_condition_library_entry update_costbook_entry bulk_adjust_costbook "
       "add_contact_person update_contact_person update_company_settings configure_ai_provider "
       "update_cloud_backup_settings run_cloud_backup",
       R, M, authority=Authority.SEAT, prerequisites=("authenticated_seat",))
_group("delete_project_template delete_condition_library_entry delete_costbook_entry "
       "delete_contact_person",
       R, M, Effect.DESTRUCTIVE, authority=Authority.EXPLICIT_ACTION,
       prerequisites=("authenticated_seat", "explicit_action_authority"))


def bind_contracts(specs: list[dict]) -> None:
    """Require complete coverage so new tools cannot inherit a read default."""
    names = {s["name"] for s in specs}
    if names != CONTRACTS.keys():
        raise ValueError(f"tool effects mismatch: missing={sorted(names - CONTRACTS.keys())}, "
                         f"stale={sorted(CONTRACTS.keys() - names)}")
    for spec in specs:
        spec["effects"] = CONTRACTS[spec["name"]].as_dict()


def effects_for(name: str, args: dict | None = None) -> ToolEffects:
    """Unknown tool names fail closed rather than being labeled read-only."""
    if name == "start_parse" and (args or {}).get("mode") == "index":
        return ToolEffects(frozenset({R, M}), prerequisites=("project_access", "source_documents"), coverage=Coverage.SEARCH)
    return CONTRACTS[name].resolve(args)
