"""State consistency, confirmation snapshot binding, robustness and full interaction chain."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from tests.api.test_agent_chat import _chat, _fake_district
from tests.api.test_map_location_pending import _first_ambiguous
from tests.conftest import wait_task
from tests.interaction.scenario_runner import ConversationScenario, event_data, task_count


def _context_from_draft(draft: dict, *, region_id: str) -> dict:
    return {
        "regionId": region_id,
        "parameters": {
            name: {"value": item.get("value"), "source": item.get("source")}
            for name, item in (draft.get("parameters") or {}).items()
        },
    }


def test_confirmation_context_must_match_server_draft_snapshot(client):
    s = ConversationScenario(client=client, session_id="state_confirm_snapshot")
    first = s.prepare_region_buffer(2000)
    token = first["confirmationToken"]
    region_id = first["regionResolved"]["regionId"]
    changed = s.chat(
        confirm=True,
        confirmationToken=token,
        context={
            "regionId": region_id,
            "parameters": {"newFacilityCount": {"value": 9, "source": "USER_EXPLICIT"}},
        },
    )
    assert changed["taskCreated"] is None and changed["supported"] is False
    assert any(item.get("code") == "CONFIRMATION_STALE" for item in event_data(changed, "error_card"))
    assert task_count(s.container) == 0
    assert s.server_token() == token  # rejected attempt did not consume or rotate the snapshot
    matching = _context_from_draft(first["draft"], region_id=region_id)
    confirmed = s.chat(confirm=True, confirmationToken=token, context=matching)
    assert confirmed["taskCreated"] is not None and confirmed["parseSource"] == "CONFIRMATION"
    final = wait_task(client, confirmed["taskCreated"]["taskId"])
    assert final["status"] == "COMPLETED"
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == first["parameters"]["newFacilityCount"]["effectiveValue"]


def test_confirm_boolean_with_edit_is_rejected_and_does_not_modify_or_consume_old_token(client):
    s = ConversationScenario(client=client, session_id="state_confirm_edit_conflict")
    first = s.prepare_region_buffer(2000)
    draft_before = s.draft()
    token = first["confirmationToken"]
    conflict = s.chat("1km吧", confirm=True, confirmationToken=token)
    assert conflict["supported"] is False and conflict["taskCreated"] is None
    assert any(item.get("code") == "CONFIRMATION_STALE" for item in event_data(conflict, "error_card"))
    assert s.draft() == draft_before and s.server_token() == token
    assert task_count(s.container) == 0
    # Separate edit -> new preview/token; old token invalid; explicit confirm remains a separate turn.
    edited = s.chat("1km吧")
    assert edited["taskCreated"] is None and edited["canConfirm"] is True
    assert edited["confirmationToken"] != token and edited["regionResolved"]["radiusMeters"] == 1000.0
    old = s.confirm(token)
    assert old["taskCreated"] is None and task_count(s.container) == 0
    new = s.confirm(edited["confirmationToken"])
    assert new["taskCreated"] is not None and task_count(s.container) == 1


def test_confirm_suffix_after_edit_applies_edit_only_and_requires_next_confirm(client):
    s = ConversationScenario(client=client, session_id="state_edit_then_explicit_confirm_text")
    first = s.prepare_region_buffer(2000)
    token = first["confirmationToken"]
    edited = s.chat("服务半径改成1000米并确认")
    assert edited["parseSource"] == "DRAFT_UPDATE" and edited["taskCreated"] is None
    assert edited["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert edited["confirmationToken"] != token and task_count(s.container) == 0
    assert s.server_token() == edited["confirmationToken"]


def test_legacy_parse_draft_write_revokes_old_confirmation_token(client):
    s = ConversationScenario(client=client, session_id="state_legacy_draft_write")
    first = s.prepare_region_buffer(2000)
    token = first["confirmationToken"]
    modified = dict(s.draft())
    params = dict(modified.get("parameters") or {})
    params["serviceThresholdMeters"] = {"value": 1000.0, "source": "USER_EXPLICIT"}
    modified["parameters"] = params
    s.container.agent_chat.sessions.save_draft(s.session_id, modified)
    assert s.server_token() is None
    stale = s.confirm(token)
    assert stale["taskCreated"] is None and task_count(s.container) == 0


def test_expired_location_pending_does_not_hijack_followups_of_new_analysis_draft(client, monkeypatch):
    container, _places, _first = _first_ambiguous(client, monkeypatch, "state_expired_then_new_analysis")
    sid = "state_expired_then_new_analysis"

    def expire(session):
        for rec in (session.get("pendingInteractions") or {}).values():
            if rec.get("status") == "PENDING":
                rec["expiresAtEpoch"] = time.time() - 5

    container.store.mutate_agent_session(sid, expire)
    _fake_district(container)
    s = ConversationScenario(client=client, session_id=sid)
    new_draft = s.chat("分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert new_draft["canConfirm"] is True and new_draft["taskCreated"] is None
    old_pending = s.container.agent_chat.sessions.get_latest_map_pending(sid)
    assert old_pending["status"] == "EXPIRED"
    updated = s.chat("三家")
    assert updated["parseSource"] == "DRAFT_UPDATE"
    assert updated["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert updated["taskCreated"] is None
    assert not any(item.get("code") == "MAP_LOCATION_PENDING_EXPIRED" for item in event_data(updated, "error_card"))
    assert s.container.agent_chat.sessions.get_latest_map_pending(sid)["status"] == "EXPIRED"


def test_slow_provider_search_can_complete_after_its_claim_lease_expired(client, monkeypatch):
    container, _places, _first = _first_ambiguous(client, monkeypatch, "state_slow_provider_claim")
    sid = "state_slow_provider_claim"
    service = container.agent_chat.sessions
    pending = service.get_latest_map_pending(sid)
    claim_id = "claim_slow_provider"
    claim = service.claim_map_pending(sid, interaction_id=pending["interactionId"], claim_id=claim_id, claim_ttl_seconds=1)
    assert claim.ok
    later = datetime.now(UTC) + timedelta(seconds=10)
    updated = service.update_map_pending_from_search(
        sid,
        interaction_id=pending["interactionId"],
        claim_id=claim_id,
        fragment="再补充一个村",
        candidates=pending["candidateResults"],
        correction=False,
        command_query="测试延续",
        relation="SUPPLEMENT",
        now=later,
    )
    assert updated is not None and updated["attempts"] == 2
    assert updated["status"] == "PENDING"
    # No competing request took over; the same slow search's completion was fenced safely.
    assert updated["claimId"] is None


def test_explicit_reposition_command_during_pending_is_new_map_location_not_browser_gps(client, monkeypatch):
    container, _places, first = _first_ambiguous(client, monkeypatch, "state_pending_reposition")
    sid = "state_pending_reposition"
    old_id = first["pendingInteraction"]["interactionId"]
    data = _chat(client, sessionId=sid, message="重新定位到玄州县青石镇", dataMode="MOCK")
    assert data["parseSource"] == "MAP_LOCATION"
    events = data.get("uiEvents") or []
    assert not any(event.get("type") == "map_fly_to" and (event.get("data") or {}).get("locationSource") == "BROWSER_GPS" for event in events)
    assert not any((event.get("data") or {}).get("locationSource") == "BROWSER_GPS" for event in events)
    old = (container.agent_chat.sessions.get_session(sid).get("pendingInteractions") or {}).get(old_id) or {}
    assert old.get("status") == "CANCELLED"
    assert old.get("cancelledReason") == "SUPERSEDED_BY_NEW_MAP_LOCATION"
    assert task_count(container) == 0


def test_full_location_to_edit_to_confirm_to_task_result_chain(client, monkeypatch):
    sid = "state_full_chain"
    container, _places, first_map = _first_ambiguous(client, monkeypatch, sid)
    s = ConversationScenario(client=client, session_id=sid)
    resolved_map = s.chat("白石村")
    fly = event_data(resolved_map, "map_fly_to")
    assert len(fly) == 1 and resolved_map["taskCreated"] is None
    fly_data = fly[0]
    location_context = {
        "coordinates": {"longitude": fly_data["longitude"], "latitude": fly_data["latitude"]},
        "coordinateSystem": "WGS84",
        "source": "MAP_POI",
        "name": fly_data["locationName"],
        "timestamp": int(time.time() * 1000),
        "accuracy": None,
        "placeId": fly_data.get("placeId"),
        "requestId": 1,
    }
    analysis = s.chat("分析当前位置2km内药店", locationContext=location_context)
    assert analysis["canConfirm"] is True and analysis["taskCreated"] is None
    assert analysis["regionResolved"]["regionType"] == "ADDRESS_BUFFER"
    assert analysis["regionResolved"]["radiusMeters"] == 2000.0
    assert analysis["regionResolved"]["locationSource"] == "MAP_POI"
    assert analysis["regionResolved"]["locationName"] == fly_data["locationName"]
    centroid = analysis["regionResolved"]["centroid"]
    assert centroid == [fly_data["longitude"], fly_data["latitude"]] or centroid == [
        round(fly_data["longitude"], 8),
        round(fly_data["latitude"], 8),
    ]
    assert task_count(container) == 0
    token0 = analysis["confirmationToken"]
    resized = s.chat("1km吧")
    assert resized["taskCreated"] is None and resized["regionResolved"]["radiusMeters"] == 1000.0
    assert resized["regionResolved"]["locationName"] == fly_data["locationName"]
    assert resized["confirmationToken"] != token0
    # Old token after both edits is invalid; new preview authorizes exactly one task.
    threshold = s.chat("服务半径改成1000米")
    counted = s.chat("数量2")
    assert task_count(container) == 0
    token = counted["confirmationToken"]
    assert token not in {token0, resized["confirmationToken"], threshold["confirmationToken"]}
    stale = s.confirm(token0)
    assert stale["taskCreated"] is None and task_count(container) == 0
    confirmed = s.confirm(token)
    task = confirmed["taskCreated"]
    assert task is not None and task_count(container) == 1
    final = wait_task(client, task["taskId"], timeout=45)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert final["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert final.get("regionId") in (None, counted["regionResolved"]["regionId"])
    candidates = client.get(f"/api/v1/tasks/{task['taskId']}/candidates").json()["data"]
    result = client.get(f"/api/v1/tasks/{task['taskId']}/result").json()["data"]
    # Requested count=2, but this synthetic buffer may have no unmet positive-weight
    # demand/candidates. The business suggestion must reconcile to 0 whenever MCLP selects
    # nothing; requested budget and actual candidate pool stay separately disclosed.
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert candidates["candidateCount"] == len(candidates["items"])
    assert candidates["selectedCandidateIds"] == result["selectedCandidateIds"]
    assert result["optimization"]["selectedCandidateIds"] == result["selectedCandidateIds"]
    assert result["optimization"]["status"] in ("NO_UNMET_DEMAND", "NO_CANDIDATES", "NO_COVERAGE_GAIN")
    selected_count = len(result["selectedCandidateIds"])
    assert selected_count == 0 == candidates["selectedCount"] == candidates["selectedFacilityCount"] == result["selectedFacilityCount"]
    assert result["optimization"]["k"] == 2 and result["optimization"]["selectedCount"] == 0
    assert candidates["requestedFacilityCount"] == 2 == result["optimization"]["requestedFacilityCount"]
    assert candidates["selectionShortfall"] == 2 == result["optimization"]["selectionShortfall"]
    assert result["suggestedFacilityCount"] == 0 == candidates["suggestedFacilityCount"]
    assert result["suggestedFacilityCountSource"] == "RECONCILED_NO_SELECTED_FACILITY"
    assert result["candidateCount"] == candidates["candidateCount"]
    assert len(candidates["items"]) == result["candidateCount"] == result["optimization"]["candidateCount"]
    assert "业务建议新增数量为 0 家" in result["summary"]
    assert f"候选点池 {len(candidates['items'])} 个" in result["summary"]
    assert "实际选中0个" in result["summary"]


def test_candidate_pool_requested_budget_selected_and_business_suggestion_when_solution_exists(client):
    s = ConversationScenario(client=client, session_id="state_count_consistent_solution")
    _fake_district(s.container)
    first = s.chat("分析深圳市南山区药店覆盖，推荐 2 家，服务半径 1000 米")
    assert first["canConfirm"] is True
    confirmed = s.confirm(first["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None
    final = wait_task(client, task["taskId"])
    assert final["status"] == "COMPLETED", final.get("error")
    result = client.get(f"/api/v1/tasks/{task['taskId']}/result").json()["data"]
    candidates = client.get(f"/api/v1/tasks/{task['taskId']}/candidates").json()["data"]
    assert result["optimization"]["status"] in ("OPTIMAL", "FEASIBLE", "TIMEOUT")
    assert len(result["selectedCandidateIds"]) == 2
    assert candidates["selectedCandidateIds"] == result["selectedCandidateIds"] == result["optimization"]["selectedCandidateIds"]
    assert candidates["requestedFacilityCount"] == 2 == result["optimization"]["requestedFacilityCount"]
    assert candidates["selectedCount"] == candidates["selectedFacilityCount"] == result["selectedFacilityCount"] == 2
    assert result["optimization"]["selectedCount"] == 2 and result["optimization"]["k"] == 2
    assert candidates["selectionShortfall"] == 0
    assert candidates["candidateCount"] == result["candidateCount"] == len(candidates["items"])
    assert len(candidates["items"]) >= 2
    assert result["suggestedFacilityCount"] == 2
    assert "业务建议" not in result["summary"] or "业务建议新增数量为 0 家" not in result["summary"]
