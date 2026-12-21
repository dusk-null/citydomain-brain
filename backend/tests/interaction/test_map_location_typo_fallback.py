"""Safe typo/narrowing fallback for MAP_LOCATION (e.g. a typo in the admin prefix).

Fallback results are real Provider results and are ALWAYS forced through explicit
candidate selection; the system never auto-flies to a guessed correction.
"""

from __future__ import annotations

import pytest

from tests.api.test_agent_chat import _chat
from tests.api.test_map_location_pending import ScriptedPlaces, _candidate
from tests.interaction.scenario_runner import event_data, task_count


def _setup(client, monkeypatch, resolver):
    container = client.app.state.container
    places = ScriptedPlaces(resolver)
    monkeypatch.setattr(container.amap, "search_places", places.search_places)
    monkeypatch.setattr(container.agent_chat, "map_location_intent", None)
    return container, places


@pytest.mark.parametrize("candidate_count", [1, 2])
def test_admin_prefix_typo_falls_back_to_provider_results_and_requires_confirmation(client, monkeypatch, candidate_count):
    def resolver(keyword):
        if keyword == "辉县的锦绣公馆":
            return [
                _candidate("锦绣公馆", province="河南省", city="新乡市", district="辉县市", lng=113.802001, lat=35.302001, place_id="poi_jinxiu_1"),
                _candidate("锦绣公馆东门", province="河南省", city="新乡市", district="辉县市", lng=113.803001, lat=35.303001, place_id="poi_jinxiu_2"),
            ][:candidate_count]
        return []

    container, places = _setup(client, monkeypatch, resolver)
    sid = f"map_typo_fallback_{candidate_count}"
    data = _chat(client, sessionId=sid, message="定位到回辉县的锦绣公馆", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION"
    assert data["taskCreated"] is None and not event_data(data, "map_fly_to")
    assert places.calls[0][0] == "回辉县的锦绣公馆"
    assert places.calls[1][0] == "辉县的锦绣公馆"
    choice = event_data(data, "map_choice_required")[0]
    assert choice["fallback"] is True
    assert choice["searchQuery"] == "辉县的锦绣公馆"
    assert len(choice["candidates"]) == candidate_count
    assert "可能行政区名称有误" in data["reply"]
    assert "辉县的锦绣公馆" in data["reply"]
    pending = container.agent_chat.sessions.get_active_map_pending(sid)
    assert pending is not None and pending["status"] == "PENDING"
    assert len(pending["candidateResults"]) == candidate_count
    assert task_count(container) == 0
    # Even a single fallback candidate needs explicit user selection; ordinal resolves it.
    chosen = _chat(client, sessionId=sid, message="1", dataMode="MOCK")
    fly = event_data(chosen, "map_fly_to")
    assert len(fly) == 1 and fly[0]["locationName"] == "锦绣公馆"
    assert fly[0]["placeId"] == "poi_jinxiu_1"
    assert chosen["taskCreated"] is None and task_count(container) == 0
    assert container.agent_chat.sessions.get_active_map_pending(sid) is None


def test_admin_prefix_typo_without_de_separator_also_falls_back(client, monkeypatch):
    def resolver(keyword):
        if keyword == "辉县的锦绣公馆":
            return [_candidate("锦绣公馆", province="河南省", city="新乡市", district="辉县市", place_id="poi_jinxiu_1")]
        return []

    _container, places = _setup(client, monkeypatch, resolver)
    data = _chat(client, sessionId="map_typo_no_de", message="定位到回辉县锦绣公馆", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION"
    assert any(item.get("type") == "map_choice_required" for item in data["uiEvents"])
    assert places.calls[0][0] == "回辉县锦绣公馆"
    assert any(call[0] == "辉县的锦绣公馆" for call in places.calls)
    assert not event_data(data, "map_fly_to")


def test_exact_original_provider_result_does_not_trigger_fallback(client, monkeypatch):
    def resolver(keyword):
        if keyword == "晴川市的清风公馆":
            return [_candidate("清风公馆", province="青川省", city="晴川市", district="东城区", place_id="poi_exact")]
        raise AssertionError(f"unexpected fallback search: {keyword}")

    container, places = _setup(client, monkeypatch, resolver)
    data = _chat(client, sessionId="map_typo_exact", message="定位到晴川市的清风公馆", dataMode="MOCK")
    assert event_data(data, "map_fly_to") and event_data(data, "map_fly_to")[0]["locationName"] == "清风公馆"
    assert [call[0] for call in places.calls] == ["晴川市的清风公馆"]
    assert data["taskCreated"] is None and task_count(container) == 0


def test_unrelated_not_found_does_not_trigger_unbounded_fallback(client, monkeypatch):
    calls = []
    _setup(client, monkeypatch, lambda keyword: (calls.append(keyword), [])[1])
    data = _chat(client, sessionId="map_typo_not_found", message="定位到完全不存在的地点zzzz", dataMode="MOCK")
    assert data["taskCreated"] is None and not event_data(data, "map_fly_to")
    assert any(str(item.get("code")) == "MAP_LOCATION_NOT_FOUND" for item in event_data(data, "error_card"))
    # No admin-like prefix / no “的” structure: only the original query is searched.
    assert len(calls) == 1
