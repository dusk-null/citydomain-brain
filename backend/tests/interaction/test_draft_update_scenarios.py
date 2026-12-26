"""Scenario D: context-aware draft edits, GIS recomputation, token rotation and confirmation."""

from __future__ import annotations

import math

import pytest

from tests.conftest import wait_task
from tests.interaction.scenario_runner import ConversationScenario, event_data, task_count


def _scenario(client, name: str) -> ConversationScenario:
    return ConversationScenario(client=client, session_id=name)


def _radius_draft(scenario: ConversationScenario, radius: float = 2000.0):
    data = scenario.prepare_region_buffer(radius)
    assert data["canConfirm"] is True and data["taskCreated"] is None
    assert data["regionResolved"]["radiusMeters"] == pytest.approx(radius)
    assert data["confirmationToken"]
    return data


@pytest.mark.parametrize(
    "message,expected_radius",
    [("1km吧", 1000.0), ("分析1公里吧", 1000.0), ("分析一下3km吧", 3000.0), ("500米", 500.0), ("3000米", 3000.0), ("把分析范围改成1500米", 1500.0)],
)
def test_bare_or_explicit_analysis_range_edit_rebuffers_region_and_rotates_token(client, message, expected_radius):
    s = _scenario(client, f"scenario_d_radius_{abs(hash(message))}")
    first = _radius_draft(s)
    old_region = first["regionResolved"]
    old_token = first["confirmationToken"]
    old_area = old_region["areaSquareMeters"]
    old_geometry = old_region["geometry"]
    threshold_before = first["parameters"]["serviceThresholdMeters"]["effectiveValue"]
    old_tasks = task_count(s.container)

    edited = s.chat(message)
    assert edited["parseSource"] == "DRAFT_UPDATE" and edited["canConfirm"] is True
    assert edited["taskCreated"] is None and task_count(s.container) == old_tasks
    region = edited["regionResolved"]
    assert region["regionId"] != old_region["regionId"]
    assert region["radiusMeters"] == pytest.approx(expected_radius)
    assert region["regionType"] == "ADDRESS_BUFFER"
    assert region["centroid"] == pytest.approx(old_region["centroid"])
    assert region["geometry"] != old_geometry
    assert (region["areaSquareMeters"] / old_area) == pytest.approx((expected_radius / 2000.0) ** 2, rel=2e-3)
    assert region["areaSquareMeters"] == pytest.approx(math.pi * expected_radius**2, rel=0.01)
    # Changing the analysis range must not silently change the pharmacy service threshold.
    assert edited["parameters"]["serviceThresholdMeters"]["effectiveValue"] == threshold_before
    # The old immutable region is still in the store (old tokens bind it, never mutate it).
    assert s.container.region_service.get_region(old_region["regionId"]).radiusMeters == pytest.approx(2000.0)
    # Token rotates and is bound to new region/params; old token can never confirm.
    new_token = edited["confirmationToken"]
    assert new_token and new_token != old_token
    assert s.server_token() == new_token
    assert s.draft()["regionId"] == region["regionId"]
    assert s.draft()["regionResolved"]["radiusMeters"] == pytest.approx(expected_radius)
    stale = s.confirm(old_token)
    assert stale["taskCreated"] is None and task_count(s.container) == old_tasks
    assert any(item.get("code") == "CONFIRMATION_INVALID" for item in event_data(stale, "error_card"))
    # Unchanged draft can still be confirmed with the fresh token.
    confirmed = s.confirm(new_token)
    assert confirmed["taskCreated"] is not None
    assert confirmed["parseSource"] == "CONFIRMATION"
    final = wait_task(client, confirmed["taskCreated"]["taskId"])
    assert final["status"] == "COMPLETED"


@pytest.mark.parametrize("message,expected", [("服务半径改成1000米", 1000.0), ("覆盖阈值调整为500米", 500.0), ("把半径改成1500米", 1500.0)])
def test_explicit_service_radius_edit_changes_only_threshold_not_polygon(client, message, expected):
    s = _scenario(client, f"scenario_d_service_{abs(hash(message))}")
    first = _radius_draft(s)
    old_region = first["regionResolved"]
    old_token = first["confirmationToken"]
    old_count = first["parameters"]["newFacilityCount"]["effectiveValue"]
    edited = s.chat(message)
    assert edited["parseSource"] == "DRAFT_UPDATE" and edited["canConfirm"] is True
    assert edited["taskCreated"] is None and task_count(s.container) == 0
    assert edited["regionResolved"]["regionId"] == old_region["regionId"]
    assert edited["regionResolved"]["geometry"] == old_region["geometry"]
    assert edited["regionResolved"]["areaSquareMeters"] == old_region["areaSquareMeters"]
    assert edited["regionResolved"]["radiusMeters"] == pytest.approx(2000.0)
    assert edited["parameters"]["serviceThresholdMeters"]["effectiveValue"] == pytest.approx(expected)
    # Count AUTO may be recalculated only when the threshold change affects AUTO estimate;
    # explicit count is preserved by governance.
    if first["parameters"]["newFacilityCount"]["source"] != "AUTO_ESTIMATED":
        assert edited["parameters"]["newFacilityCount"]["effectiveValue"] == old_count
    assert edited["confirmationToken"] and edited["confirmationToken"] != old_token
    assert s.server_token() == edited["confirmationToken"]
    stale = s.confirm(old_token)
    assert stale["taskCreated"] is None and task_count(s.container) == 0


@pytest.mark.parametrize("message,expected_source", [("数量3", "LLM_PARSED"), ("数量0", "LLM_PARSED"), ("三家", "LLM_PARSED"), ("改成只分析现状", "LLM_PARSED")])
def test_count_updates_override_auto_or_explicit_without_changing_region(client, message, expected_source):
    s = _scenario(client, f"scenario_d_count_{abs(hash(message))}")
    first = _radius_draft(s)
    old_region_id = first["regionResolved"]["regionId"]
    old_token = first["confirmationToken"]
    edited = s.chat(message)
    assert edited["parseSource"] == "DRAFT_UPDATE" and edited["taskCreated"] is None
    assert edited["regionResolved"]["regionId"] == old_region_id
    expected_count = 3 if message in ("数量3", "三家") else 0
    assert edited["parameters"]["newFacilityCount"]["effectiveValue"] == expected_count
    assert edited["parameters"]["newFacilityCount"]["source"] == expected_source
    assert edited["confirmationToken"] != old_token
    # A previous explicit/LLM count can be overridden by a later bare count.
    if expected_count != 0:
        zero = s.chat("数量0")
        assert zero["parameters"]["newFacilityCount"]["effectiveValue"] == 0
        assert zero["regionResolved"]["regionId"] == old_region_id
        assert zero["taskCreated"] is None
        three = s.chat("三家")
        assert three["parameters"]["newFacilityCount"]["effectiveValue"] == 3
        assert three["taskCreated"] is None


def test_zero_and_bare_number_override_even_when_previous_source_is_explicit(client):
    s = _scenario(client, "scenario_d_zero_explicit")
    _radius_draft(s)
    explicit = s.chat("数量3")
    assert explicit["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    zero = s.chat("0")
    assert zero["parseSource"] == "DRAFT_UPDATE"
    assert zero["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert zero["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert zero["taskCreated"] is None
    back = s.chat("三家")
    assert back["parameters"]["newFacilityCount"]["effectiveValue"] == 3


def test_combined_and_continuous_multi_parameter_edits_are_retained_with_token_rotation(client):
    s = _scenario(client, "scenario_d_continuous")
    _radius_draft(s)
    tokens = {s.last["confirmationToken"]}
    combined = s.chat("同时把半径和数量改成1000米和3家")
    assert combined["canConfirm"] is True and combined["taskCreated"] is None
    assert combined["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert combined["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert combined["regionResolved"]["radiusMeters"] == pytest.approx(2000.0)
    assert combined["confirmationToken"] not in tokens
    tokens.add(combined["confirmationToken"])
    second = s.chat("1km吧，新增2家")
    assert second["taskCreated"] is None
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert second["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert second["regionResolved"]["radiusMeters"] == pytest.approx(1000.0)
    assert second["confirmationToken"] not in tokens
    tokens.add(second["confirmationToken"])
    third = s.chat("500米")
    assert third["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert third["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert third["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert third["confirmationToken"] not in tokens
    tokens.add(third["confirmationToken"])
    final = s.chat("服务半径改成1500米")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert final["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1500.0
    assert final["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert final["confirmationToken"] not in tokens
    assert task_count(s.container) == 0


def test_missing_edit_value_preserves_last_good_draft_and_token(client):
    s = _scenario(client, "scenario_d_missing_value")
    _radius_draft(s)
    before = s.draft()
    token = s.server_token()
    response = s.chat("修改服务半径")
    assert response["supported"] is False and response["taskCreated"] is None
    assert any(item.get("code") == "DRAFT_UPDATE_VALUE_REQUIRED" for item in event_data(response, "error_card"))
    assert s.draft() == before and s.server_token() == token
    assert task_count(s.container) == 0
    # The user can still retry with a value (server context/token was not destroyed).
    fixed = s.chat("服务半径改成1000米")
    assert fixed["parseSource"] == "DRAFT_UPDATE" and fixed["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert fixed["taskCreated"] is None


def test_cancel_draft_is_atomic_and_old_token_invalid(client):
    s = _scenario(client, "scenario_d_cancel")
    first = _radius_draft(s)
    token = first["confirmationToken"]
    cancelled = s.chat("取消修改")
    assert cancelled["supported"] is True and cancelled["parseSource"] == "DRAFT_CANCELLED"
    assert cancelled["taskCreated"] is None and cancelled["canConfirm"] is False
    assert event_data(cancelled, "draft_cancelled")
    session = s.session()
    assert session.get("draft") == {} and session.get("pendingConfirmation") is None
    stale = s.confirm(token)
    assert stale["taskCreated"] is None and task_count(s.container) == 0
    assert any(item.get("code") in ("CONFIRMATION_REQUIRED", "CONFIRMATION_INVALID") for item in event_data(stale, "error_card"))


def test_edit_then_confirmation_creates_task_from_latest_region_and_parameters(client):
    s = _scenario(client, "scenario_d_edit_confirm")
    _radius_draft(s)
    s.chat("1km吧")
    s.chat("服务半径改成1000米")
    edited = s.chat("数量2")
    assert edited["taskCreated"] is None and edited["canConfirm"] is True
    region_id = edited["regionResolved"]["regionId"]
    token = edited["confirmationToken"]
    confirmed = s.confirm(token)
    task = confirmed["taskCreated"]
    assert task is not None and task["taskId"].startswith("task_")
    assert task_count(s.container) == 1
    final = wait_task(client, task["taskId"])
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert final["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    if final.get("regionId") is not None:
        assert final["regionId"] == region_id
    task_detail = client.get(f"/api/v1/tasks/{task['taskId']}").json()["data"]
    assert task_detail["status"] == "COMPLETED"
    # Re-confirming the same consumed token cannot create a second task.
    again = s.confirm(token)
    assert again["taskCreated"] is None and task_count(s.container) == 1


def test_geocode_is_not_called_when_resizing_existing_buffer(client):
    s = _scenario(client, "scenario_d_no_provider")
    calls = s.prepare_geocode()
    first = s.prepare_region_buffer(2000)
    assert first["taskCreated"] is None
    before = len(calls)
    s.chat("1km吧")
    assert len(calls) == before
    assert task_count(s.container) == 0
