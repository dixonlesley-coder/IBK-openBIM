"""Field report 2026-12-05: the canvas Scale menu showed 3/32" = 1'-0" while AI takeoff said the sheet had no confirmed
scale. The run's check counts any entry of the sheet that carries a scale (page one registered both bare and as "#1"
included). And the drawing models offered in the app reflect active AI readiness
(GET /api/ai/added-models). Fictional fixtures only."""
import pytest
from fastapi.testclient import TestClient

import config
import floor_auto
import main
import store


def test_a_scale_on_either_key_of_page_one_counts(monkeypatch):
    monkeypatch.setattr(store, "get_project", lambda pid: {"id": pid})
    ann = {"sheets": [{"sheet_id": "set.pdf#1"}, {"sheet_id": "set.pdf", "units_per_px": 0.074}, {"sheet_id": "set.pdf#7"},
                      {"sheet_id": "set.pdf#7", "units_per_px": 0.074,
                       "scale_origin": {"via": "standard_select", "confirmed": True}}]}
    monkeypatch.setattr(main, "_read_annotations", lambda pid: ann)
    assert floor_auto.scale_missing("p1", "set.pdf#1") is False
    assert floor_auto.scale_missing("p1", "set.pdf") is False
    assert floor_auto.scale_missing("p1", "set.pdf#7") is False
    assert floor_auto.scale_missing("p1", "set.pdf#8") is True


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    return TestClient(main.app)


@pytest.mark.parametrize("ready", [False, True])
def test_added_models_follow_ai_vision_readiness(client, monkeypatch, ready):
    import ai_features
    monkeypatch.setattr(ai_features, "vision_available", lambda: ready)
    got = client.get("/api/ai/added-models")
    assert got.status_code == 200
    assert got.json()["added"] == {
        "doors": ready, "walls": ready, "windows": ready,
        "rooms": ready, "views": ready, "price_list": ready,
    }
    assert got.json()["vision_ready"] is ready
