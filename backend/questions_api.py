"""Decisions API — cited multiple-choice questions for the estimator / PM.

The first APIRouter in the app (deps.py was extracted for exactly this): the
endpoints live here so the feature is one file to read, and main.py carries a
single include line.

    GET    /api/projects/{id}/questions            list (+ counts)
    POST   /api/projects/{id}/questions            raise (or update, same title = same id)
    PATCH  /api/projects/{id}/questions/{qid}      answer {choice, note} / re-open {choice: ""}
    DELETE /api/projects/{id}/questions/{qid}
    GET    /api/projects/{id}/questions/export.md  QUESTIONS-<date>.md in the skill's shape

Pencil semantics, the propose_takeoff rule: the MCP agent may RAISE a question
(stamped reviewed:false, source "agent") but only a person answers one — an
agent principal gets 403 on answer. A person's own session token through the MCP
(SPLINE_SESSION) IS that person, so it can answer.

Never a gate: a raise/answer re-projects the model (so it survives a reparse)
but changes no scope status, price, or readiness state.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import Body, APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse

import store
from project_lock import project_write_lock
from deps import ModelWriteBody, model_base_rev, actor_fields, acting_name, current_user, is_assistant_turn, require_auth

router = APIRouter()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_agent(u: dict) -> bool:
    return u.get("role") in ("agent", "service")


def _is_external_agent(u: dict) -> bool:
    return _is_agent(u) and not is_assistant_turn(u)


def _model_or_bootstrap(project_id: str, by: str = "", *, persist: bool = True):
    """Questions can be raised before any parse (a canvas-only takeoff has
    questions too) — bootstrap a bare model the way inclusions/exclusions do."""
    from modules.estimator_guide import pipeline
    from modules.estimator_guide.model import WorksheetModel

    with project_write_lock(project_id):
        if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
            raise HTTPException(status_code=404, detail="project not found")
        model = pipeline.load_model(project_id)
        if model is None:
            model = WorksheetModel(project_id=project_id)
            if persist:
                pipeline.save_model(project_id, model, by=by)
        return model


def _payload(model) -> dict:
    from modules.estimator_guide import questions as Q

    if model is None:
        # the decision log was written but no estimate model could be projected (live 2026-10-25, a team workspace on the
        # collaboration store: AttributeError 'NoneType' ... 'questions' failed floor_takeoff after the floor model ran)
        raise HTTPException(status_code=409, detail="The project's estimate model is unavailable; the decision was recorded "
                                                   "and appears once the model loads.")

    qs = Q.ordered(model)
    return {
        "rev": model.rev,   # the estimate revision this read reflects
        "questions": [Q.summarize(q) for q in qs],
        "counts": {
            "total": len(qs),
            "open": sum(1 for q in qs if q.status == "open"),
            "decided": sum(1 for q in qs if q.status == "decided"),
            "unreviewed": sum(1 for q in qs if not q.reviewed),
            "changed_from_carried": sum(1 for q in qs if q.status == "decided" and q.choice != q.carried),
        },
    }


@router.get("/api/projects/{project_id}/questions")
def list_questions(project_id: str, _: None = Depends(require_auth)) -> dict:
    from modules.estimator_guide import pipeline

    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    model = pipeline.load_model(project_id)
    if model is None:
        return {"rev": 0, "questions": [], "counts": {"total": 0, "open": 0, "decided": 0, "unreviewed": 0, "changed_from_carried": 0}}
    return _payload(model)


class RaiseBody(ModelWriteBody):
    title: str
    context: str = ""
    options: list = []
    citations: list = []
    recommended: str = ""
    carried: str = ""
    audience: str = "estimator"
    rank: int = 0
    relates_to: dict = {}
    rfi_id: str = ""


@router.post("/api/projects/{project_id}/questions")
def raise_question(project_id: str, body: RaiseBody, request: Request,
                   _: None = Depends(require_auth)) -> dict:
    return raise_questions(project_id, [body], request)


def _procedure_key(rel) -> tuple | None:
    """A takeoff run's question is the same question when it is about the same sheet, from the same procedure, for the
    same condition (its first option): a re-run whose LF moved re-words the title but asks nothing new."""
    rel = rel or {}
    procs, sheets = list(rel.get("procedures") or []), list(rel.get("sheets") or [])
    conds = list(rel.get("option_conditions") or [])
    if not procs or not sheets or not conds or not conds[0]:
        return None
    return (tuple(sorted(procs)), tuple(sorted(sheets)), conds[0])


def _same_question(model, fields: dict) -> str | None:
    """The id of an open question this one repeats (walls re-run 2026-12-04: each run must not raise fresh copies)."""
    key = _procedure_key(fields.get("relates_to"))
    if key is None or model is None:
        return None
    for q in getattr(model, "questions", None) or []:
        if getattr(q, "status", "open") == "open" and _procedure_key(getattr(q, "relates_to", None)) == key:
            return q.id
    return None


def clear_stale_floor_questions(project_id: str, sheet_id: str, request: Request) -> int:
    """Delete unreviewed, open, unanswered ``Floor finish for ...`` draft questions for ``sheet_id``.

    Called at the start of ``_raise_floor_decisions`` when ``floor_takeoff`` re-runs a sheet so old
    pre-fix/superseded draft questions never pile up beside the new run's output. Never touches
    decided, answered, reviewed, non-floor-finish, or other-sheet questions.
    """
    import page_tools
    from modules.estimator_guide import pipeline

    target_key = page_tools.parse_key(str(sheet_id or "").strip())
    if not target_key[0]:
        return 0

    def _matches_sheet(q) -> bool:
        rel = getattr(q, "relates_to", None) or {}
        if isinstance(rel, dict) and rel.get("sheet_id"):
            if page_tools.parse_key(str(rel["sheet_id"])) == target_key:
                return True
        for cit in (getattr(q, "citations", None) or []):
            sid = getattr(cit, "sheet_id", None) or (cit.get("sheet_id") if isinstance(cit, dict) else "")
            if sid and page_tools.parse_key(str(sid)) == target_key:
                return True
        for opt in (getattr(q, "options", None) or []):
            cits = getattr(opt, "citations", None) if not isinstance(opt, dict) else opt.get("citations")
            for cit in (cits or []):
                sid = getattr(cit, "sheet_id", None) or (cit.get("sheet_id") if isinstance(cit, dict) else "")
                if sid and page_tools.parse_key(str(sid)) == target_key:
                    return True
        return False

    with project_write_lock(project_id):
        model = pipeline.load_model(project_id)
        if model is None:
            return 0
        records = []
        for q in (getattr(model, "questions", None) or []):
            if getattr(q, "status", "open") != "open":
                continue
            if getattr(q, "reviewed", False):
                continue
            if str(getattr(q, "choice", "") or "").strip():
                continue
            if not str(getattr(q, "title", "") or "").startswith("Floor finish for "):
                continue
            if _matches_sheet(q):
                records.append({"target": "question_delete", "id": q.id})
        if not records:
            return 0
        u = current_user(request)
        pipeline.record_and_project(project_id, records, actor=actor_fields(u))
        return len(records)


def raise_questions(project_id: str, bodies: list[RaiseBody], request: Request) -> dict:
    """Publish related questions together, including one pending initial model.

    A floor takeoff may discover several choices before any estimate exists.
    Saving each separately would propose the same model bootstrap repeatedly.
    """
    from modules.estimator_guide import pipeline
    from modules.estimator_guide import questions as Q
    from modules.estimator_guide.model import question_id

    with project_write_lock(project_id):
        u = current_user(request)
        model = _model_or_bootstrap(project_id, by=acting_name(u), persist=False)
        records, warnings = [], []
        for body in bodies:
            try:
                fields, notes = Q.validate_raise(body.model_dump())
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            warnings.extend(notes)
            fields.update({"source": "agent" if _is_agent(u) else "manual",
                           "raised_by": u.get("name", ""), "raised_at": _now(),
                           "reviewed": not _is_agent(u)})
            records.append({"target": "question_raise", "id": _same_question(model, fields) or question_id(fields["title"]),
                            "fields": fields})
        # An agent's collaboration save stays pending. Pass the initial model
        # through instead of trying to reload an unaccepted bootstrap.
        model = pipeline.record_and_project(project_id, records, actor=actor_fields(u),
            base_rev=model_base_rev(request, bodies[0]) if bodies else None, initial_model=model)
        out = _payload(model)
        qid = records[-1]["id"] if records else None
        out["question"] = next((q for q in out["questions"] if q["id"] == qid), None)
        out["warnings"] = warnings
        return out


class AnswerBody(ModelWriteBody):
    choice: str | None = None     # option key; "" re-opens; None leaves the choice alone (note-only save)
    note: str | None = None


def _extract_structural_option_specs(rel: Any) -> dict[str, Any] | None:
    """Unwrap structural discrepancy ``option_specs`` from either plain-dict or projected ``dict[str, list[str]]``."""
    if not isinstance(rel, dict):
        return None
    kind = rel.get("kind")
    is_struct = (
        kind == "structural_discrepancy"
        or (isinstance(kind, list) and "structural_discrepancy" in kind)
        or bool(rel.get("structural_discrepancy"))
    )
    if not is_struct:
        return None

    import json as _json

    for key in ("option_specs", "option_specs_json"):
        raw = rel.get(key)
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, list) and raw:
            raw = raw[0]
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = _json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return None


def _apply_question_side_effects(
    project_id: str,
    question_obj: Any,
    choice: str | None,
) -> dict[str, Any] | None:
    """Apply automatic side effects when a question is answered or re-opened.

    For structural discrepancy questions carrying ``relates_to.option_specs``
    (or its ledger-projected ``option_specs_json: [json_str]`` form), delegates
    to ``rebar_details.apply_structural_discrepancy_choice`` so the chosen
    specification (or ``question_obj.carried`` when re-opened with ``""``) is
    reflected in ``structural_rebar.json``.
    """
    if choice is None:
        return None
    rel = getattr(question_obj, "relates_to", None)
    option_specs = _extract_structural_option_specs(rel)
    if option_specs:
        effective_choice = (
            str(choice or "").strip().upper()
            or str(getattr(question_obj, "carried", "") or "").strip().upper()
        )
        if effective_choice and effective_choice in option_specs:
            try:
                import rebar_details
                return rebar_details.apply_structural_discrepancy_choice(
                    project_id, rel, effective_choice
                )
            except Exception as exc:
                logging.getLogger("spline.questions_api").warning(
                    "Failed to apply structural discrepancy choice %r for project %s: %s",
                    effective_choice,
                    project_id,
                    exc,
                )
    return None


@router.patch("/api/projects/{project_id}/questions/{qid}")
def answer_question(project_id: str, qid: str, body: AnswerBody, request: Request,
                    _: None = Depends(require_auth)) -> dict:
    from modules.estimator_guide import pipeline

    with project_write_lock(project_id):
        u = current_user(request)
        if _is_external_agent(u):
            raise HTTPException(status_code=403, detail="the estimator answers a decision — an agent can raise one, not answer it")
        model = _model_or_bootstrap(project_id, by=acting_name(u))
        q = next((x for x in model.questions if x.id == qid), None)
        if q is None:
            raise HTTPException(status_code=404, detail="question not found")
        fields: dict = {"by": u.get("name", ""), "at": _now()}
        if body.choice is not None:
            c = body.choice.strip().upper()
            if c and c not in {o.key for o in q.options}:
                raise HTTPException(status_code=400, detail=f"choice must be one of {[o.key for o in q.options]} (or empty to re-open)")
            fields["choice"] = c
        if body.note is not None:
            fields["note"] = body.note
        model = pipeline.record_and_project(project_id, {"target": "question_answer", "id": qid, "fields": fields}, actor=actor_fields(u), base_rev=model_base_rev(request, body), initial_model=model)
        applied = _apply_question_side_effects(project_id, q, body.choice)
        out = _payload(model)
        out["question"] = next((x for x in out["questions"] if x["id"] == qid), None)
        if applied:
            out["structural_applied"] = applied
        return out


@router.delete("/api/projects/{project_id}/questions/{qid}")
def delete_question(project_id: str, qid: str, request: Request, body: ModelWriteBody | None = Body(None),
                    _: None = Depends(require_auth)) -> dict:
    from modules.estimator_guide import pipeline

    with project_write_lock(project_id):
        u = current_user(request)
        model = _model_or_bootstrap(project_id, by=acting_name(u))
        q = next((x for x in model.questions if x.id == qid), None)
        if q is None:
            raise HTTPException(status_code=404, detail="question not found")
        if _is_external_agent(u) and (q.source != "agent" or q.status != "open"):
            raise HTTPException(status_code=403, detail="an agent may withdraw only its own unanswered question")
        model = pipeline.record_and_project(project_id, {"target": "question_delete", "id": qid, "fields": {}}, actor=actor_fields(u), base_rev=model_base_rev(request, body), initial_model=model)
        return _payload(model)


class SendAsRfiBody(ModelWriteBody):
    recipient: str = "gc"         # gc | architect | owner


@router.post("/api/projects/{project_id}/questions/{qid}/rfi")
def send_as_rfi(project_id: str, qid: str, request: Request, body: SendAsRfiBody | None = Body(None),
                _: None = Depends(require_auth)) -> dict:
    """"Send as RFI": a PERSON turns a Decision into an RFI draft to the GC or architect (2026-10-21: nothing becomes an
    RFI on its own). The question's words, its cited references and our carried option as the assumption fill the
    RFI; the two link both ways. Emailing it stays a separate click (the RFI email dialog, a draft by default).
    Idempotent: a question already sent as an RFI returns that RFI."""
    from modules.estimator_guide import pipeline
    from modules.estimator_guide.model import rfi_id

    body = body or SendAsRfiBody()
    with project_write_lock(project_id):
        u = current_user(request)
        if _is_external_agent(u):
            raise HTTPException(status_code=403, detail="a person sends a decision as an RFI; the assistant can only suggest it")
        model = _model_or_bootstrap(project_id, by=acting_name(u))
        q = next((x for x in model.questions if x.id == qid), None)
        if q is None:
            raise HTTPException(status_code=404, detail="question not found")
        if q.rfi_id and any(r.id == q.rfi_id for r in model.rfis):
            return {"rfi_id": q.rfi_id, "created": False, **_payload(model)}
        refs = []
        for c in list(q.citations) + [c for o in q.options for c in o.citations]:
            ref = " · ".join(x for x in (c.sheet_label, c.ref) if x) or c.sheet_id
            if ref and ref not in refs:
                refs.append(ref)
        carried = next((o for o in q.options if o.key == q.carried), None)
        lines = [q.context] if q.context else []
        if q.options:
            lines.append("Options we see: " + "; ".join(f"{o.key}) {o.label}" for o in q.options) + ".")
        relates = {k: list(v) for k, v in (q.relates_to or {}).items() if k == "scope_items" and v}
        if refs:
            relates["spec_lines"] = refs
        rid = rfi_id(q.title)
        fields = {"title": q.title, "rationale": "\n\n".join(lines), "priority": "high", "source": "decision",
                  "relates_to": relates,
                  "suggested_recipient": body.recipient if body.recipient in ("gc", "architect", "owner") else "gc",
                  "alternative": f"We carry: {carried.label}" if carried else "", "question_id": qid}
        model = pipeline.record_and_project(project_id, [
            {"target": "rfi_create", "id": rid, "fields": fields},
            {"target": "question_link_rfi", "id": qid, "fields": {"rfi_id": rid}},
        ], actor=actor_fields(u), base_rev=model_base_rev(request, body), initial_model=model)
        return {"rfi_id": rid, "created": True, **_payload(model)}


@router.get("/api/projects/{project_id}/questions/export.md")
def export_questions_md(project_id: str, _: None = Depends(require_auth)) -> PlainTextResponse:
    from modules.estimator_guide import pipeline
    from modules.estimator_guide import questions as Q

    if not store.is_safe_id(project_id) or store.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    model = pipeline.load_model(project_id)
    rec = store.get_project(project_id) or {}
    if model is None:
        raise HTTPException(status_code=404, detail="no decisions yet")
    md = Q.to_markdown(model, job=rec.get("name", ""))
    fname = f"QUESTIONS-{datetime.now().strftime('%Y-%m-%d')}.md"
    return PlainTextResponse(md, media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})
