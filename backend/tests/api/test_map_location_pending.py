"""Multi-turn map-location disambiguation with server-authoritative pending interactions."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.agent.map_location_intent import PendingLocationFollowupOutput, validate_followup_output
from app.application.agent_dto import AgentChatRequest
from app.application.agent_session_service import AgentSessionService
from app.domain.map_location import MapLocationFollowupDecision, PlaceCandidate
from app.infrastructure.sqlite_store import SqliteStore
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84
from tests.api.test_agent_chat import _chat, _fake_district
from tests.conftest import make_settings

PROVINCE = "青川省"
CITY = "云州市"
DISTRICT = "玄州县"
TOWN = "青石镇"
VILLAGE = "白石村"


def _events(data, event_type):
    return [event for event in data.get("uiEvents", []) if event.get("type") == event_type]


def _candidate(name, *, district=DISTRICT, city=CITY, province=PROVINCE, lng=113.810001, lat=35.210001, place_id=None):
    return PlaceCandidate(
        name=name,
        formatted_address=f"{province}{city}{district}{name}",
        longitude=lng,
        latitude=lat,
        coordinate_system="GCJ02",
        provider="AMAP",
        data_source="AMAP_POI_TEXT",
        province=province,
        city=city,
        district=district,
        place_id=place_id or f"poi_{name}",
    )


def _town_candidates():
    return [
        _candidate(f"{DISTRICT}{TOWN}人民政府", place_id="poi_town_gov"),
        _candidate(f"{DISTRICT}{TOWN}中心小学", lng=113.811001, lat=35.211001, place_id="poi_town_school"),
    ]


def _village_candidate():
    return _candidate(VILLAGE, lng=113.812345, lat=35.212345, place_id="poi_village")


class ScriptedPlaces:
    def __init__(self, resolver):
        self.resolver = resolver
        self.calls: list[tuple[str, str | None]] = []

    def search_places(self, keyword, *, city=None, limit=5):
        self.calls.append((keyword, city))
        return list(self.resolver(keyword) or [])[: max(1, int(limit or 5))]


def _setup(client, monkeypatch, resolver):
    container = client.app.state.container
    places = ScriptedPlaces(resolver)
    monkeypatch.setattr(container.amap, "search_places", places.search_places)
    monkeypatch.setattr(container.agent_chat, "map_location_intent", None)
    return container, places


def _first_ambiguous(client, monkeypatch, sid, resolver=None):
    if resolver is None:
        def resolver(keyword):
            if VILLAGE in keyword:
                return [_village_candidate()]
            if TOWN in keyword:
                return _town_candidates()
            return []
    container, places = _setup(client, monkeypatch, resolver)
    data = _chat(client, sessionId=sid, message=f"定位到{DISTRICT}{TOWN}", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION" and _events(data, "map_choice_required")
    assert not _events(data, "map_fly_to") and data["taskCreated"] is None
    return container, places, data


def _latest(container, sid):
    return container.agent_chat.sessions.get_latest_map_pending(sid)


def _active(container, sid):
    return container.agent_chat.sessions.get_active_map_pending(sid)


def _pending_interaction(data):
    return data.get("pendingInteraction") or (_events(data, "map_choice_required")[0]["data"].get("pendingInteraction") if _events(data, "map_choice_required") else None)


def test_first_ambiguous_persists_server_pending_and_returns_no_map_fly_or_task(client, monkeypatch):
    sid = "pending_first_ambiguous"
    container, places, data = _first_ambiguous(client, monkeypatch, sid)
    pending = _latest(container, sid)
    assert pending is not None and pending["status"] == "PENDING"
    assert pending["interactionType"] == "MAP_LOCATION_DISAMBIGUATION"
    assert pending["sessionId"] == sid
    assert pending["originalQuery"] == f"{DISTRICT}{TOWN}"
    assert pending["normalizedQuery"]
    assert pending["parentLocation"]["province"] == PROVINCE
    assert pending["parentLocation"]["city"] == CITY
    assert pending["parentLocation"]["district"] == DISTRICT
    assert pending["targetLocation"] == f"{PROVINCE}{CITY}{DISTRICT}{TOWN}"
    assert pending["candidateResults"] and len(pending["candidateResults"]) == 2
    assert pending["candidateResults"][0]["provider"] == "AMAP"
    assert pending["candidateResults"][0]["placeId"]
    assert pending["expiresAtEpoch"] > pending["createdAtEpoch"]
    assert pending["claimId"] is None and pending["interactionId"].startswith("pi_")
    event_data = _events(data, "map_choice_required")[0]["data"]
    assert event_data["interactionId"] == pending["interactionId"]
    assert event_data["pendingInteraction"]["status"] == "PENDING"
    assert event_data["targetLocation"] == pending["targetLocation"]
    assert _pending_interaction(data)["interactionId"] == pending["interactionId"]
    assert places.calls == [(f"{DISTRICT}{TOWN}", None)]
    assert container.store.list_tasks() == []
    # first-round ambiguous response did not accidentally write an analysis draft region/task
    assert data["regionResolved"] is None and data["taskCreated"] is None


@pytest.mark.parametrize(
    "followup,expected_suffix",
    [
        (VILLAGE, f"{TOWN}{VILLAGE}"),
        (f"{TOWN}{VILLAGE}", f"{TOWN}{VILLAGE}"),
        (f"{DISTRICT}{TOWN}{VILLAGE}", f"{TOWN}{VILLAGE}"),
        (f"{PROVINCE}{CITY}{DISTRICT}{TOWN}{VILLAGE}", f"{TOWN}{VILLAGE}"),
    ],
)
def test_followup_fragment_inherits_parent_admin_and_resolves_unique_provider_result(client, monkeypatch, followup, expected_suffix):
    sid = f"pending_followup_{abs(hash(followup))}"

    def resolver(keyword):
        if TOWN in keyword and VILLAGE not in keyword:
            return _town_candidates()
        if VILLAGE in keyword:
            return [_village_candidate()]
        return []

    container, places, _first = _first_ambiguous(client, monkeypatch, sid, resolver)
    first_pending = _latest(container, sid)
    data = _chat(client, sessionId=sid, message=followup, dataMode="MOCK")
    expected_query = f"{PROVINCE}{CITY}{DISTRICT}{expected_suffix}"
    assert places.calls[-1][0] == expected_query
    fly = _events(data, "map_fly_to")
    assert len(fly) == 1 and fly[0]["data"]["locationName"] == VILLAGE
    assert fly[0]["data"]["locationSource"] == "MAP_POI" and fly[0]["data"]["provider"] == "AMAP"
    expected_wgs = gcj02_to_wgs84(113.812345, 35.212345)
    assert fly[0]["data"]["longitude"] == pytest.approx(expected_wgs[0], abs=1e-6)
    assert fly[0]["data"]["latitude"] == pytest.approx(expected_wgs[1], abs=1e-6)
    assert fly[0]["data"]["placeId"] == "poi_village"
    assert data["taskCreated"] is None and data["regionResolved"] is None
    assert container.store.list_tasks() == []
    latest = _latest(container, sid)
    assert latest["interactionId"] == first_pending["interactionId"]
    assert latest["status"] == "RESOLVED" and latest["resolvedCandidate"]["locationName"] == VILLAGE
    assert latest["resolvedCandidate"]["placeId"] == "poi_village"
    assert latest["claimId"] is None and _active(container, sid) is None
    assert data["pendingInteraction"]["status"] == "RESOLVED"
    assert data["parseSource"] == "MAP_LOCATION" and data["supported"] is True


def test_continuous_three_supplements_admin_district_town_village_and_cleanup(client, monkeypatch):
    sid = "pending_chain"

    def resolver(keyword):
        if keyword == CITY:
            return [
                _candidate(f"{CITY}第一中学", district="临江县", lng=113.820001, lat=35.220001),
                _candidate(f"{CITY}第二中学", district="青川县", lng=113.830001, lat=35.230001),
            ]
        if keyword.endswith("临江县"):
            return [
                _candidate("临江县人民政府", district="临江县", lng=113.821001, lat=35.221001),
                _candidate("临江县人民医院", district="临江县", lng=113.822001, lat=35.222001),
            ]
        if keyword.endswith("青石镇"):
            return [
                _candidate("临江县青石镇人民政府", district="临江县", lng=113.823001, lat=35.223001),
                _candidate("临江县青石镇中心小学", district="临江县", lng=113.824001, lat=35.224001),
            ]
        if VILLAGE in keyword:
            return [_village_candidate()]
        return []

    container, places = _setup(client, monkeypatch, resolver)
    first = _chat(client, sessionId=sid, message=f"定位到{CITY}", dataMode="MOCK")
    assert _events(first, "map_choice_required")
    pending1 = _latest(container, sid)
    assert pending1["parentLocation"]["city"] == CITY and "district" not in pending1["parentLocation"]
    assert pending1["localParts"] == []
    second = _chat(client, sessionId=sid, message="临江县", dataMode="MOCK")
    assert _events(second, "map_choice_required") and _latest(container, sid)["status"] == "PENDING"
    pending2 = _latest(container, sid)
    assert places.calls[-1][0] == f"{PROVINCE}{CITY}临江县"
    assert pending2["parentLocation"]["district"] == "临江县"
    assert pending2["localParts"] == []
    third = _chat(client, sessionId=sid, message=TOWN, dataMode="MOCK")
    assert _events(third, "map_choice_required") and _latest(container, sid)["status"] == "PENDING"
    assert places.calls[-1][0] == f"{PROVINCE}{CITY}临江县{TOWN}"
    assert _latest(container, sid)["localParts"] == [TOWN]
    fourth = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert places.calls[-1][0] == f"{PROVINCE}{CITY}临江县{TOWN}{VILLAGE}"
    assert len(_events(fourth, "map_fly_to")) == 1 and _latest(container, sid)["status"] == "RESOLVED"
    assert _active(container, sid) is None and container.store.list_tasks() == []
    assert len(places.calls) == 4


@pytest.mark.parametrize(
    "correction,expected_fragment_in_query",
    [
        ("不是镇政府，是白石村", f"{TOWN}{VILLAGE}"),
        ("说错了，应该是白石村", f"{TOWN}{VILLAGE}"),
        ("不是青石镇，是白石村", f"{DISTRICT}{VILLAGE}"),
    ],
)
def test_user_correction_keeps_unrejected_parent_context_and_searches_corrected_entity(client, monkeypatch, correction, expected_fragment_in_query):
    sid = f"pending_correction_{abs(hash(correction))}"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    data = _chat(client, sessionId=sid, message=correction, dataMode="MOCK")
    assert len(_events(data, "map_fly_to")) == 1
    assert _latest(container, sid)["status"] == "RESOLVED"
    keyword = places.calls[-1][0]
    assert VILLAGE in keyword and "镇政府" not in keyword
    assert expected_fragment_in_query in keyword
    if "不是青石镇" in correction:
        assert TOWN not in keyword
    else:
        assert TOWN in keyword
    assert container.store.list_tasks() == []


def test_cancel_pending_clears_without_search_map_fly_or_task(client, monkeypatch):
    sid = "pending_cancel"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    before_calls = len(places.calls)
    data = _chat(client, sessionId=sid, message="算了，取消", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION" and data["supported"] is True
    assert "取消" in data["reply"] and data["taskCreated"] is None
    assert len(places.calls) == before_calls
    assert not _events(data, "map_fly_to")
    assert _events(data, "map_pending_cancelled")
    pending = _latest(container, sid)
    assert pending["status"] == "CANCELLED" and pending["cancelledReason"] == "USER_CANCELLED"
    assert _active(container, sid) is None and data["pendingInteraction"]["status"] == "CANCELLED"
    # After cancellation, a village fragment cannot resurrect the old pending request.
    late = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert not _events(late, "map_fly_to") and len(places.calls) == before_calls
    assert _latest(container, sid)["status"] == "CANCELLED"


def test_new_analysis_request_supersedes_pending_without_using_it_as_location_supplement(client, monkeypatch):
    sid = "pending_new_analysis"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    _fake_district(container)
    before_calls = len(places.calls)
    data = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert data["parseSource"] != "MAP_LOCATION" and data["canConfirm"] is True
    assert data["regionResolved"]["name"] == "南山区" and data["taskCreated"] is None
    assert not _events(data, "map_fly_to") and len(places.calls) == before_calls
    pending = _latest(container, sid)
    assert pending["status"] == "CANCELLED" and pending["cancelledReason"] == "SUPERSEDED_BY_NEW_ANALYSIS"
    assert _active(container, sid) is None


def test_real_gps_request_supersedes_pending_and_uses_browser_location(client, monkeypatch):
    sid = "pending_real_gps"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    before_calls = len(places.calls)
    data = _chat(
        client,
        sessionId=sid,
        message="重新定位我真实的当前位置",
        dataMode="MOCK",
        userLocation={"longitude": 114.0576, "latitude": 35.301, "accuracy": 22},
        requireBrowserGps=True,
    )
    fly = _events(data, "map_fly_to")
    assert len(fly) == 1 and fly[0]["data"]["locationSource"] == "BROWSER_GPS"
    assert fly[0]["data"]["locationName"] == "我的真实位置"
    assert len(places.calls) == before_calls and data["taskCreated"] is None
    pending = _latest(container, sid)
    assert pending["status"] == "CANCELLED" and pending["cancelledReason"] == "SUPERSEDED_BY_BROWSER_GPS"
    assert _active(container, sid) is None


def test_new_explicit_map_location_request_supersedes_pending_and_does_not_append_old_context(client, monkeypatch):
    sid = "pending_new_map"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    data = _chat(client, sessionId=sid, message=f"定位到{VILLAGE}", dataMode="MOCK")
    fly = _events(data, "map_fly_to")
    assert len(fly) == 1 and fly[0]["data"]["locationName"] == VILLAGE
    assert places.calls[-1][0] == VILLAGE
    assert _latest(container, sid)["status"] == "CANCELLED"
    assert _latest(container, sid)["cancelledReason"] == "SUPERSEDED_BY_NEW_MAP_LOCATION"
    assert _active(container, sid) is None and data["taskCreated"] is None


def test_unrelated_smalltalk_does_not_consume_pending_or_call_provider(client, monkeypatch):
    sid = "pending_unrelated_chat"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    before = len(places.calls)
    data = _chat(client, sessionId=sid, message="你好", dataMode="MOCK")
    assert data["parseSource"] == "SMALL_TALK" and len(places.calls) == before
    assert not _events(data, "map_fly_to") and data["taskCreated"] is None
    assert _latest(container, sid)["status"] == "PENDING" and _active(container, sid) is not None
    # Pending state survives normal conversation/session finalization which saves the draft.
    draft = container.agent_chat.sessions.get_draft(sid)
    container.agent_chat.sessions.save_session(sid, draft, [], "你好", pending_confirmation=None)
    assert _active(container, sid)["status"] == "PENDING"


def test_expired_pending_is_marked_and_cannot_be_consumed(client, monkeypatch):
    sid = "pending_expired"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    def make_expired(session):
        for rec in (session.get("pendingInteractions") or {}).values():
            if rec.get("status") == "PENDING":
                rec["expiresAtEpoch"] = time.time() - 5
                rec["expiresAt"] = "2000-01-01T00:00:00Z"
    container.store.mutate_agent_session(sid, make_expired)
    before_calls = len(places.calls)
    data = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert len(places.calls) == before_calls
    assert not _events(data, "map_fly_to") and data["taskCreated"] is None
    assert "过期" in data["reply"]
    pending = _latest(container, sid)
    assert pending["status"] == "EXPIRED" and _active(container, sid) is None
    assert data["pendingInteraction"]["status"] == "EXPIRED"


def test_pending_interactions_are_isolated_between_sessions(client, monkeypatch):
    container, places, _ = _first_ambiguous(client, monkeypatch, "pending_iso_a")
    other = container.agent_chat.sessions.get_session("pending_iso_b")
    assert not (other.get("pendingInteractions") or {})
    data = _chat(client, sessionId="pending_iso_b", message=VILLAGE, dataMode="MOCK")
    # B has no pending context: it must not search using A's parent admin or produce a map fly.
    assert not _events(data, "map_fly_to") and data["taskCreated"] is None
    assert len(places.calls) == 1
    pending_a = _latest(container, "pending_iso_a")
    assert pending_a["status"] == "PENDING" and pending_a["parentLocation"]["district"] == DISTRICT
    b_session = container.agent_chat.sessions.get_session("pending_iso_b")
    assert not (b_session.get("pendingInteractions") or {})
    # B can create its own pending without touching A.
    b_town = "青云县松溪镇"
    def b_resolver(keyword):
        return [
            _candidate(f"{b_town}人民政府", province="东川省", city="江城市", district="青云县"),
            _candidate(f"{b_town}中心小学", province="东川省", city="江江市", district="青云县"),
        ]
    places.resolver = b_resolver
    b_first = _chat(client, sessionId="pending_iso_b", message=f"定位到{b_town}", dataMode="MOCK")
    assert _events(b_first, "map_choice_required")
    assert _latest(container, "pending_iso_a")["interactionId"] == pending_a["interactionId"]
    assert _latest(container, "pending_iso_b")["interactionId"] != pending_a["interactionId"]


def test_concurrent_same_session_followup_is_claimed_once_and_other_request_is_busy(client, monkeypatch):
    sid = "pending_concurrent"
    entered = threading.Event()
    release = threading.Event()
    search_count = {"followup": 0}
    holder = {"container": None}
    state = {"enabled": False}

    def resolver(keyword):
        if VILLAGE in keyword:
            search_count["followup"] += 1
            if state["enabled"]:
                entered.set()
                release.wait(8)
            return [_village_candidate()]
        if TOWN in keyword:
            return _town_candidates()
        return []

    container, places, _ = _first_ambiguous(client, monkeypatch, sid, resolver)
    holder["container"] = container
    state["enabled"] = True
    result_a = {}

    def call_a():
        result_a["data"] = container.agent_chat.chat(AgentChatRequest(sessionId=sid, message=VILLAGE, dataMode="MOCK"))

    thread = threading.Thread(target=call_a, daemon=True)
    thread.start()
    assert entered.wait(5), "first follow-up did not reach provider"
    busy = client.post("/api/v1/agent/chat", json={"sessionId": sid, "message": VILLAGE, "dataMode": "MOCK"}).json()["data"]
    assert busy["parseSource"] == "MAP_LOCATION" and busy["supported"] is True
    assert "正在" in busy["reply"] or "稍后" in busy["reply"]
    assert busy["taskCreated"] is None and not _events(busy, "map_fly_to")
    assert busy["pendingInteraction"]["status"] == "PENDING"
    assert search_count["followup"] == 1
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive() and result_a.get("data")
    data_a = result_a["data"]
    assert _events(data_a, "map_fly_to") and data_a["taskCreated"] is None
    assert search_count["followup"] == 1
    assert _latest(container, sid)["status"] == "RESOLVED"
    assert _active(container, sid) is None
    assert container.store.list_tasks() == []


def test_search_failure_preserves_pending_and_previous_context_so_user_can_retry(client, monkeypatch):
    sid = "pending_failure"
    mode = {"value": "empty"}
    town = _town_candidates()
    village = _village_candidate()

    def resolver(keyword):
        if VILLAGE in keyword:
            if mode["value"] == "empty":
                return []
            if mode["value"] == "raise":
                raise RuntimeError("provider temporarily unavailable")
            return [village]
        if TOWN in keyword:
            return town
        return []

    container, places, _ = _first_ambiguous(client, monkeypatch, sid, resolver)
    original = _latest(container, sid)
    first_fail = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert not _events(first_fail, "map_fly_to") and first_fail["taskCreated"] is None
    retained = _latest(container, sid)
    assert retained["status"] == "PENDING" and retained["lastError"] == "NOT_FOUND"
    assert retained["targetLocation"] == original["targetLocation"]
    assert retained["candidateResults"] == original["candidateResults"]
    assert retained["claimId"] is None and retained["interactionId"] == original["interactionId"]
    mode["value"] = "raise"
    second_fail = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert not _events(second_fail, "map_fly_to")
    retained2 = _latest(container, sid)
    assert retained2["status"] == "PENDING" and str(retained2["lastError"]).startswith("SEARCH_EXCEPTION")
    assert retained2["targetLocation"] == original["targetLocation"]
    mode["value"] = "ok"
    success = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert len(_events(success, "map_fly_to")) == 1 and success["taskCreated"] is None
    assert _latest(container, sid)["status"] == "RESOLVED"
    assert _latest(container, sid)["resolvedCandidate"]["locationName"] == VILLAGE
    assert container.store.list_tasks() == []


def test_ambiguous_followup_updates_pending_candidates_without_map_fly_then_next_refinement_resolves(client, monkeypatch):
    sid = "pending_reambiguous"

    def resolver(keyword):
        if keyword.endswith(VILLAGE):
            return [
                _candidate(VILLAGE, place_id="poi_v_old"),
                _candidate(f"{VILLAGE}新村", place_id="poi_v_new", lng=113.813001, lat=35.213001),
            ]
        if f"{VILLAGE}东" in keyword:
            return [_candidate(f"{VILLAGE}东", place_id="poi_v_east", lng=113.814001, lat=35.214001)]
        if TOWN in keyword:
            return _town_candidates()
        return []

    container, places, _ = _first_ambiguous(client, monkeypatch, sid, resolver)
    first = _latest(container, sid)
    ambiguous = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert _events(ambiguous, "map_choice_required") and not _events(ambiguous, "map_fly_to")
    updated = _latest(container, sid)
    assert updated["status"] == "PENDING" and updated["interactionId"] == first["interactionId"]
    assert updated["attempts"] == 2 and updated["version"] >= 2 and updated["claimId"] is None
    assert updated["targetLocation"].endswith(f"{TOWN}{VILLAGE}")
    assert [item["placeId"] for item in updated["candidateResults"]] == ["poi_v_old", "poi_v_new"]
    assert updated["expiresAtEpoch"] >= first["expiresAtEpoch"]
    resolved = _chat(client, sessionId=sid, message=f"{TOWN}{VILLAGE}东", dataMode="MOCK")
    fly = _events(resolved, "map_fly_to")
    assert len(fly) == 1 and fly[0]["data"]["locationName"] == f"{VILLAGE}东"
    assert _latest(container, sid)["status"] == "RESOLVED" and _active(container, sid) is None
    assert places.calls[-1][0].endswith(f"{TOWN}{VILLAGE}东")
    assert container.store.list_tasks() == []


@pytest.mark.parametrize("selection", ["1", "第一个", "选择第1个", "玄州县青石镇人民政府", "定位到玄州县青石镇人民政府"])
def test_user_can_explicitly_select_a_server_pending_candidate_by_ordinal_or_exact_name(client, monkeypatch, selection):
    sid = f"pending_select_{abs(hash(selection))}"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    before_calls = len(places.calls)
    data = _chat(client, sessionId=sid, message=selection, dataMode="MOCK")
    fly = _events(data, "map_fly_to")
    assert len(fly) == 1 and fly[0]["data"]["locationName"] == f"{DISTRICT}{TOWN}人民政府"
    assert fly[0]["data"]["placeId"] == "poi_town_gov"
    # Candidate selection uses the server-stored provider result, never a client payload / new provider guess.
    assert len(places.calls) == before_calls
    pending = _latest(container, sid)
    assert pending["status"] == "RESOLVED" and pending["resolvedCandidate"]["placeId"] == "poi_town_gov"
    assert _active(container, sid) is None and data["taskCreated"] is None
    assert container.store.list_tasks() == []


def test_original_admin_possessive_is_normalized_without_duplicating_local_town(client, monkeypatch):
    sid = "pending_possessive"
    def resolver(keyword):
        if VILLAGE in keyword:
            return [_village_candidate()]
        if TOWN in keyword:
            return _town_candidates()
        return []
    container, places = _setup(client, monkeypatch, resolver)
    first = _chat(client, sessionId=sid, message=f"定位到{DISTRICT}的{TOWN}", dataMode="MOCK")
    assert _events(first, "map_choice_required")
    pending = _latest(container, sid)
    assert pending["localParts"] == [TOWN]
    assert pending["targetLocation"] == f"{PROVINCE}{CITY}{DISTRICT}{TOWN}"
    data = _chat(client, sessionId=sid, message=VILLAGE, dataMode="MOCK")
    assert places.calls[-1][0] == f"{PROVINCE}{CITY}{DISTRICT}{TOWN}{VILLAGE}"
    assert places.calls[-1][0].count(TOWN) == 1
    assert len(_events(data, "map_fly_to")) == 1


def test_restricted_followup_classifier_requires_verbatim_place_and_supports_correction(client, monkeypatch):
    valid = PendingLocationFollowupOutput(relation="CORRECTION", locationQuery=VILLAGE)
    decision = validate_followup_output(valid, f"不是那个，我要{VILLAGE}")
    assert decision.relation == "CORRECTION" and decision.query == VILLAGE
    invented = validate_followup_output(PendingLocationFollowupOutput(relation="SUPPLEMENT", locationQuery="不存在村"), VILLAGE)
    assert invented.relation == "OTHER"
    cancel = validate_followup_output(PendingLocationFollowupOutput(relation="CANCEL", locationQuery="随便写"), "算了")
    assert cancel.relation == "CANCEL" and cancel.query == ""

    class Classifier:
        available = True
        def classify_followup(self, message, pending):
            return MapLocationFollowupDecision(relation="CORRECTION", query=VILLAGE)
        def classify(self, message):
            return None

    sid = "pending_classifier"
    container, places, _ = _first_ambiguous(client, monkeypatch, sid)
    monkeypatch.setattr(container.agent_chat, "map_location_intent", Classifier())
    data = _chat(client, sessionId=sid, message=f"嗯，换{VILLAGE}", dataMode="MOCK")
    assert len(_events(data, "map_fly_to")) == 1
    pending = _latest(container, sid)
    assert pending["status"] == "RESOLVED" and pending["supplements"][-1] == VILLAGE
    assert TOWN in places.calls[-1][0]


def test_sqlite_pending_persists_and_atomic_claim_allows_only_one_instance(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'pending-location.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store_a = SqliteStore(settings.database_url)
    store_b = SqliteStore(settings.database_url)
    service_a = AgentSessionService(store_a)
    service_b = AgentSessionService(store_b)
    sid = "pending_sqlite_two_instances"
    candidates = [
        {
            "locationName": "测试镇人民政府",
            "formattedAddress": "测试省测试市测试县测试镇",
            "province": "测试省",
            "city": "测试市",
            "district": "测试县",
            "longitude": 113.8,
            "latitude": 35.2,
            "provider": "AMAP",
            "dataSource": "AMAP_POI_TEXT",
            "coordinateSystem": "WGS84",
            "placeId": "test_sqlite_place",
        }
    ]
    created = service_a.create_map_pending(sid, original_query="测试县的测试镇", command_query="测试县的测试镇", candidates=candidates, ttl_seconds=60)
    # second independent SQLite store/instance sees the same persisted PENDING state
    seen = service_b.get_active_map_pending(sid)
    assert seen and seen["interactionId"] == created["interactionId"] and seen["status"] == "PENDING"
    barrier = threading.Barrier(2)

    def claim(label):
        barrier.wait(timeout=10)
        service = service_a if label == "claim_a" else service_b
        return service.claim_map_pending(sid, interaction_id=created["interactionId"], claim_id=label)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["claim_a", "claim_b"]))
    assert sum(1 for result in results if result.ok) == 1
    loser = next(result for result in results if not result.ok)
    assert loser.code == "PENDING_BUSY"
    winner = next(result for result in results if result.ok)
    winner_claim = winner.pending["claimId"]
    winner_service = service_a if winner_claim == "claim_a" else service_b
    resolved = winner_service.resolve_map_pending(
        sid,
        interaction_id=created["interactionId"],
        claim_id=winner_claim,
        selected_candidate=candidates[0],
        fragment="某个村",
        relation="SUPPLEMENT",
    )
    assert resolved and resolved["status"] == "RESOLVED"
    assert service_a.get_active_map_pending(sid) is None
    assert service_b.get_latest_map_pending(sid)["status"] == "RESOLVED"
    # SQLite row is updated in place; no parallel pending store was introduced.
    persisted = store_a.get_agent_session(sid)
    assert persisted["pendingInteractions"][created["interactionId"]]["status"] == "RESOLVED"
