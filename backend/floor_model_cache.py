"""Persistent SQLite cache for AI vision floor/room inference. Never accepts quantities."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid

from fastapi import HTTPException
import config
import store
from canvas_export import _parse_key
from agent_runtime.candidates import snapshot

ACTIVE = {'submitting', 'queued', 'running', 'submission_unknown'}


def settings():
    """('ai_features', 'rooms', enabled) when AI vision room detection is ready."""
    try:
        import ai_features
        import floor_model
        enabled = bool(ai_features.vision_available()) and floor_model.configured()
    except Exception:  # noqa: BLE001
        enabled = False
    return ('ai_features', 'rooms', enabled) if enabled else ('', '', False)


@contextmanager
def database():
    path = Path(config.WORKSPACE_DIR) / '.floor_model.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    import sqlite_guard
    sqlite_guard.ensure_sound(path, what="The floor model cache", consequence=(
        "Floor model results are worked out again when asked for."))
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA busy_timeout=30000')
        db.execute('''CREATE TABLE IF NOT EXISTS floor_jobs (
          cache_key TEXT PRIMARY KEY, project_id TEXT NOT NULL, sheet_id TEXT NOT NULL,
          source_hash TEXT NOT NULL, ppf REAL NOT NULL, endpoint_hash TEXT NOT NULL,
          state TEXT NOT NULL, created REAL NOT NULL, allowance REAL NOT NULL,
          remote_id TEXT, upload_hash TEXT, result TEXT, message TEXT NOT NULL DEFAULT '')''')
        yield db
    finally:
        db.close()


def source_context(pid, sheet, annotations):
    dep = snapshot(pid, sheet, annotations)
    if not dep['upp'] or not math.isfinite(dep['upp']) or dep['upp'] <= 0:
        raise HTTPException(422, 'Confirm the source sheet scale before floor processing')
    if dep.get('calibration', {}).get('confirmation') != 'confirmed':
        raise HTTPException(422, 'Explicitly confirm this source sheet scale before floor processing')
    if dep.get('calibration', {}).get('support') != 'uniform_sheet':
        raise HTTPException(422, 'Floor processing requires one uniform sheet scale; split mixed-scale regions first')
    from agent_runtime.calibration import require_supported
    require_supported(dep, 'floor_area')
    if dep['rotation']:
        raise HTTPException(422, 'Rotated source pages require review before floor processing')
    return dep, 1 / (2 * dep['upp'])


def identity(pid, sheet, ann):
    base, model_name, enabled = settings()
    if not enabled:
        raise HTTPException(503, 'Floor model is not configured (sign in with Google or Claude in Settings)')
    dep, ppf = source_context(pid, sheet, ann)
    revision = os.getenv("OTP_FLOOR_MODEL_CACHE_REVISION", "")
    endpoint = hashlib.sha256((f"{base}/{model_name}" + ("\0" + revision if revision else "")).encode()).hexdigest()
    name, page = _parse_key(sheet)
    key = hashlib.sha256(json.dumps([pid, f'{name}#{page+1}', dep['source_hash'], ppf, endpoint]).encode()).hexdigest()
    return key, dep, ppf, endpoint


def public(row):
    out = {k: row[k] for k in ('sheet_id', 'state', 'created', 'allowance', 'message')}
    if row['state'] in ACTIVE:
        out['elapsed_seconds'] = max(0, int(time.time() - row['created']))
    out['cache_key'] = row['cache_key']
    out['remote_id'] = row['remote_id']
    if row['state'] == 'done':
        data = json.loads(row['result'])
        out['room_count'] = len(data.get('rooms', {}).get('features', []))
    out['allowance_is_vendor_charge'] = False
    return out


def submit(pid, sheet, ann):
    key, dep, ppf, endpoint = identity(pid, sheet, ann)
    now = time.time()
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT * FROM floor_jobs WHERE cache_key=?', (key,)).fetchone()
        if old:
            db.commit()
            return public(old)
        db.execute(
            'INSERT INTO floor_jobs(cache_key,project_id,sheet_id,source_hash,ppf,endpoint_hash,state,created,allowance) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (key, pid, sheet, dep['source_hash'], ppf, endpoint, 'submitting', now, 0.0),
        )
        db.commit()

    try:
        from floor_model import detect_rooms_vision, page_pdf
        name, page = _parse_key(sheet)
        path = store.PROJECTS_DIR / pid / 'source' / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != dep['source_hash']:
            raise ValueError('source changed')
        pdf = page_pdf(path, page)
        upload_hash = hashlib.sha256(pdf).hexdigest()
        update(key, upload_hash=upload_hash)
        fc = detect_rooms_vision(path, page, ppf)
        remote_id = f"vis_{uuid.uuid4().hex[:12]}"
        payload = {
            "id": remote_id,
            "status": "done",
            "sheet": {"sha256": upload_hash, "ppf": ppf, "rotation": 0, "page": 0},
            "rooms": fc,
        }
        update(key, state='done', remote_id=remote_id, result=json.dumps(payload),
               message='Rooms ready for source review; none accepted')
    except Exception as exc:  # noqa: BLE001
        update(key, state='failed', message=f'Floor vision processing failed: {exc}')
        if isinstance(exc, HTTPException):
            raise
    return get(pid, sheet, ann, refresh=False)


def update(key, *, expected_states=None, **values):
    assert values and set(values) <= {'state', 'remote_id', 'upload_hash', 'result', 'message'}
    with database() as db:
        suffix = ' AND state IN (' + ','.join('?' for _ in expected_states) + ')' if expected_states else ''
        db.execute('UPDATE floor_jobs SET ' + ','.join(k + '=?' for k in values) + ' WHERE cache_key=?' + suffix,
                   (*values.values(), key, *(expected_states or [])))


def get(pid, sheet, ann, refresh=True):
    key, dep, ppf, _ = identity(pid, sheet, ann)
    with database() as db:
        row = db.execute('SELECT * FROM floor_jobs WHERE cache_key=? AND project_id=?', (key, pid)).fetchone()
    if not row:
        return {'sheet_id': sheet, 'state': 'not_started', 'message': 'Process this sheet once to enable model room takeoffs'}
    return public(row)


def room(pid, sheet, seed, ann):
    key, _, _, _ = identity(pid, sheet, ann)
    status_row = get(pid, sheet, ann)
    if status_row['state'] != 'done':
        raise HTTPException(409, 'Floor model sheet is ' + status_row['state'] + '; process/refresh sheet status first. No fallback ran.')
    with database() as db:
        row = db.execute('SELECT * FROM floor_jobs WHERE cache_key=? AND project_id=?', (key, pid)).fetchone()
    from shapely.geometry import shape, Point, Polygon
    matches = []
    for feature in json.loads(row['result'])['rooms']['features']:
        try:
            geom = shape(feature['geometry'])
            if (isinstance(geom, Polygon) and geom.is_valid and not geom.is_empty
                    and all(math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1 for x, y in geom.exterior.coords)
                    and geom.covers(Point(*seed))):
                matches.append((geom.area, str(feature.get('id', 'unknown')), geom))
        except (ValueError, KeyError, TypeError):
            continue
    if not matches:
        return {'status': 'no_room', 'sheet': sheet, 'seed_norm': seed, 'engine': 'claude_gemini_rooms',
                'note': 'No model room at this point. Review or measure manually.'}
    _, feature_id, geom = min(matches, key=lambda r: r[0])
    out = {'status': 'ok', 'sheet': sheet, 'seed_norm': seed, 'engine': 'claude_gemini_rooms',
           'verts_norm': [list(p) for p in list(geom.exterior.coords)[:-1]],
           'vertex_count': len(geom.exterior.coords) - 1,
           'note': f"Vision cached job {row['remote_id']}, room {feature_id}; check room separation, wall faces and doorways before acceptance.",
           'coverage': {'analyzed_fraction': 1, 'scope': 'room under selected point in processed sheet'}}
    if geom.interiors:
        out['holes_norm'] = [[list(p) for p in ring.coords] for ring in geom.interiors]
    return out
