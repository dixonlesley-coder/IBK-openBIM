"""Admission, replay and provenance tests; HTTP fakes do not certify model accuracy."""
import hashlib
import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
import floor_model_cache as f


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(f.config,'WORKSPACE_DIR',tmp_path)
    import ai_features
    monkeypatch.setattr(ai_features,'vision_available',lambda:True)
    monkeypatch.setenv('OTP_FLOOR_MODEL_SHEET_ALLOWANCE_USD','1')
    monkeypatch.setenv('OTP_FLOOR_MODEL_BUDGET_USD','2')
    monkeypatch.setattr(f,'source_context',lambda p,s,a:({'source_hash':'original','upp':.05,'rotation':0},10))
    return tmp_path


def insert(pid='p',sheet='plan.pdf#1',state='queued',upload='upload',result=None):
    key,dep,ppf,endpoint=f.identity(pid,sheet,{})
    with f.database() as db:
        db.execute('INSERT INTO floor_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
         (key,pid,sheet,dep['source_hash'],ppf,endpoint,state,f.time.time(),1,'sh_test',upload,json.dumps(result)if result else None,''))
    return key


def result(features=None):
    return {'id':'sh_test','status':'done','sheet':{'sha256':'upload','ppf':10,'rotation':0,'page':0},'rooms':{'features':features or []}}


def test_cache_is_project_source_scale_and_endpoint_bound(setup,monkeypatch):
    a=f.identity('p','plan.pdf',{})[0];assert a==f.identity('p','plan.pdf#1',{})[0]
    assert a!=f.identity('other','plan.pdf',{})[0]
    monkeypatch.setattr(f,'source_context',lambda *args:({'source_hash':'new'},10));assert a!=f.identity('p','plan.pdf',{})[0]


def test_done_replay_never_calls_vision(setup,monkeypatch):
    insert(state='done',result=result())
    import floor_model
    monkeypatch.setattr(floor_model,'detect_rooms_vision',lambda *a,**k:pytest.fail('replay ran vision'))
    assert f.submit('p','plan.pdf#1',{})['state']=='done'


def test_uncertain_submission_is_never_reposted(setup,monkeypatch):
    insert(state='submission_unknown')
    import floor_model
    monkeypatch.setattr(floor_model,'detect_rooms_vision',lambda *a,**k:pytest.fail('uncertain job resubmitted'))
    assert f.submit('p','plan.pdf#1',{})['state']=='submission_unknown'


def test_provider_status_recovery_does_not_repeat_post(setup,monkeypatch):
    key=insert()
    assert f.get('p','plan.pdf#1',{})['state']=='queued'
    f.update(key,state='done',result=json.dumps(result()))
    assert f.get('p','plan.pdf#1',{})['state']=='done'


def test_cached_room_does_not_use_exterior_face_fallback(setup):
    insert(state='done',result=result());assert f.room('p','plan.pdf#1',[.2,.2],{})['status']=='no_room'


def test_holes_are_preserved_for_candidate_withholding(setup):
    geometry={'type':'Polygon','coordinates':[[[0,0],[1,0],[1,1],[0,1],[0,0]],[[.4,.4],[.6,.4],[.6,.6],[.4,.6],[.4,.4]]]}
    insert(state='done',result=result([{'geometry':geometry}]))
    r=f.room('p','plan.pdf#1',[.2,.2],{});assert r['engine']=='claude_gemini_rooms' and len(r['holes_norm'])==1


def test_submission_runs_vision_once_and_replays_cached(setup,monkeypatch):
    import floor_model
    import pdf_fixtures
    source=setup/'projects'/'p'/'source';source.mkdir(parents=True)
    path=source/'plan.pdf'
    pdf=pdf_fixtures.open()
    for text in ['FIRST','SECOND','THIRD']:
        p=pdf.new_page();p.insert_text((30,30),text)
    pdf.save(path)
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(f.store,'PROJECTS_DIR',setup/'projects')
    monkeypatch.setattr(f,'source_context',lambda *a:({'source_hash':sha},10))
    calls=[]
    def fake_vision(p_path,page,ppf):
        calls.append((p_path.name,page,ppf))
        return {'type':'FeatureCollection','features':[]}
    monkeypatch.setattr(floor_model,'detect_rooms_vision',fake_vision)
    assert f.submit('p','plan.pdf#2',{})['state']=='done'
    assert f.submit('p','plan.pdf#2',{})['state']=='done'
    assert calls==[('plan.pdf',1,10)]


def test_floor_processing_requires_edit_permission(monkeypatch):
    import floor_model_api as api
    monkeypatch.setattr(api,'can_access',lambda p,u,n:n=='read')
    monkeypatch.setattr(api,'is_read_only',lambda u:False)
    monkeypatch.setattr(f,'submit',lambda *a:pytest.fail('unauthorized work'))
    with pytest.raises(HTTPException)as e:api.process('p',api.SheetRequest(sheet_id='plan.pdf'),user={'role':'estimator'})
    assert e.value.status_code==403


def test_floor_results_require_project_read_permission(monkeypatch):
    import floor_model_api as api
    monkeypatch.setattr(api,'can_access',lambda *a:False)
    with pytest.raises(HTTPException)as e:api.authorized('p',user={})
    assert e.value.status_code==403


def test_vision_failure_marks_failed_and_never_replays(setup,monkeypatch):
    import floor_model
    import pdf_fixtures
    source=setup/'projects'/'p'/'source';source.mkdir(parents=True);path=source/'plan.pdf'
    pdf=pdf_fixtures.open();pdf.new_page();pdf.save(path)
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(f.store,'PROJECTS_DIR',setup/'projects')
    monkeypatch.setattr(f,'source_context',lambda *a:({'source_hash':sha},10))
    calls=[]
    def boom(*a,**k):
        calls.append(1)
        raise TimeoutError('test')
    monkeypatch.setattr(floor_model,'detect_rooms_vision',boom)
    assert f.submit('p','plan.pdf',{})['state']=='failed'
    assert f.submit('p','plan.pdf',{})['state']=='failed'
    assert len(calls)==1


def test_concurrent_submissions_run_vision_only_once(setup,monkeypatch):
    import concurrent.futures,threading
    import floor_model
    import pdf_fixtures
    source=setup/'projects'/'p'/'source';source.mkdir(parents=True);path=source/'plan.pdf'
    pdf=pdf_fixtures.open();pdf.new_page();pdf.save(path)
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(f.store,'PROJECTS_DIR',setup/'projects')
    monkeypatch.setattr(f,'source_context',lambda *a:({'source_hash':sha},10))
    started=threading.Event();release=threading.Event();calls=[]
    def slow_vision(*a,**k):
        calls.append(1);started.set();assert release.wait(5)
        return {'type':'FeatureCollection','features':[]}
    monkeypatch.setattr(floor_model,'detect_rooms_vision',slow_vision)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2)as pool:
        first=pool.submit(f.submit,'p','plan.pdf',{})
        assert started.wait(5)
        second=pool.submit(f.submit,'p','plan.pdf',{})
        assert second.result(timeout=5)['state']=='submitting'
        release.set();assert first.result(timeout=5)['state']=='done'
    assert len(calls)==1


def test_late_update_cannot_overwrite_completed_cache(setup,monkeypatch):
    key=insert(state='done',result=result())
    f.update(key,state='running',expected_states=('submitting',))
    assert f.get('p','plan.pdf#1',{})['state']=='done'


@pytest.mark.parametrize('confirmation',['unconfirmed','legacy_unrecorded'])
def test_paid_processing_requires_explicit_scale_confirmation(monkeypatch,confirmation):
    monkeypatch.setattr(f,'snapshot',lambda *a:{'upp':.05,'rotation':0,'calibration':{'support':'uniform_sheet','confirmation':confirmation}})
    with pytest.raises(HTTPException)as e:f.source_context('p','plan.pdf',{})
    assert e.value.status_code==422 and 'confirm' in e.value.detail.lower()


def test_operator_model_revision_invalidates_cached_geometry(setup,monkeypatch):
    before=f.identity('p','plan.pdf',{})[0]
    monkeypatch.setenv('OTP_FLOOR_MODEL_CACHE_REVISION','new-weights')
    assert before!=f.identity('p','plan.pdf',{})[0]


def test_status_tool_preserves_sheet_and_job_wire_contracts():
    import agent_tools
    from jsonschema import validate
    spec = agent_tools.BY_NAME["floor_model_status"]
    names = [tool["name"] for tool in agent_tools.TOOLS]
    assert names.count("floor_model_status") == 1
    for args, expected in [
        ({"sheet_id": "plan.pdf#2"}, ("/api/projects/p/floor-model", {"sheet_id": "plan.pdf#2"}, None)),
        ({"job_id": "sh_1"}, ("/api/projects/p/canvas/floor-model/sh_1", {}, None)),
    ]:
        validate(args, spec["input_schema"])
        assert agent_tools._build(spec, "p", args) == expected
    validate({}, spec["input_schema"])
    for args in ({}, {"sheet_id": "plan.pdf", "job_id": "sh_1"}):
        with pytest.raises(agent_tools.ToolError):
            agent_tools._build(spec, "p", args)


def test_a_rotated_page_points_at_its_floor_model_job_instead_of_refusing(monkeypatch):
    import floor_model_api as api
    import floor_model as hosted
    monkeypatch.setattr(f, 'settings', lambda: ('ai_features', 'rooms', True))

    def rotated(*a):
        raise HTTPException(422, 'Rotated source pages require review before floor processing')
    monkeypatch.setattr(f, 'get', rotated)
    monkeypatch.setattr(api, 'annotations', lambda pid: {hosted.JOBS_KEY: {'sh_9': {'sheet_id': 'plan.pdf#5', 'created': 1,
                                                                                   'published': True}}})
    monkeypatch.setattr(hosted, 'configured', lambda: True)
    out = api.status('p', sheet_id='plan.pdf#5', user={'role': 'estimator'})
    assert out['state'] == 'hosted_job' and out['job_id'] == 'sh_9'
    monkeypatch.setattr(api, 'annotations', lambda pid: {})
    assert api.status('p', sheet_id='plan.pdf#5', user={'role': 'estimator'})['state'] == 'not_started'
