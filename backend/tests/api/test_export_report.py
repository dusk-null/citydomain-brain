"""任务报告导出接口测试：Markdown / Word(.docx) / PDF / JSON 下载。"""

from __future__ import annotations

import io
import json

from tests.conftest import create_task, draw_region, wait_task


def _completed_task(client) -> str:
    rid = draw_region(client)
    tid = create_task(client, rid, data_mode="MOCK")
    final = wait_task(client, tid, timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    return tid


def test_export_markdown_report_download(client):
    tid = _completed_task(client)
    resp = client.get(f"/api/v1/tasks/{tid}/export?format=md")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/markdown")
    assert "attachment" in resp.headers["content-disposition"]
    assert f"{tid}-report.md" in resp.headers["content-disposition"]
    body = resp.text
    assert "# 城域智脑分析报告" in body and "## 摘要" in body
    assert f"任务 ID：{tid}" in body
    assert "## 限制与披露" in body


def test_export_default_format_is_markdown(client):
    tid = _completed_task(client)
    resp = client.get(f"/api/v1/tasks/{tid}/export")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/markdown")


def test_export_docx_report_is_valid_word_document(client):
    from docx import Document

    tid = _completed_task(client)
    resp = client.get(f"/api/v1/tasks/{tid}/export?format=docx")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert f"{tid}-report.docx" in resp.headers["content-disposition"]
    assert resp.content[:4] == b"PK\x03\x04"
    document = Document(io.BytesIO(resp.content))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "城域智脑分析报告" in text and "摘要" in text and tid in text
    assert any(style.name == "List Bullet" for style in [paragraph.style for paragraph in document.paragraphs if paragraph.text.strip()])


def test_export_pdf_report_is_valid_pdf(client):
    tid = _completed_task(client)
    resp = client.get(f"/api/v1/tasks/{tid}/export?format=pdf")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/pdf"
    assert f"{tid}-report.pdf" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"%PDF-")
    assert len(resp.content) > 800
    assert b"EOF" in resp.content[-200:]


def test_export_json_report_contains_full_result(client):
    tid = _completed_task(client)
    resp = client.get(f"/api/v1/tasks/{tid}/export?format=json")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/json")
    payload = json.loads(resp.text)
    assert payload["taskId"] == tid and payload["summary"]
    assert "metrics" in payload and "taskPlan" in payload
    assert payload["task"]["taskId"] == tid
    assert payload["exportInfo"]["schemaVersion"] == "citydomain-report-json/2"
    assert isinstance(payload["candidates"]["items"], list) and payload["candidates"]["items"]


def test_export_report_contains_full_sections_parameters_and_all_candidates(client):
    from docx import Document

    tid = _completed_task(client)
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    candidates = client.get(f"/api/v1/tasks/{tid}/candidates").json()["data"]
    markdown = client.get(f"/api/v1/tasks/{tid}/export?format=md").text
    assert "## 关键指标" in markdown and "## 参数明细" in markdown
    assert "一、分析范围与数据来源" in markdown and "三、候选点与选址建议" in markdown
    assert "四、方案比较（What-if）" in markdown and "六、限制与进一步核查事项" in markdown
    assert "业务建议新增数量" in markdown and "业务建议说明" in markdown
    assert "## 附录：候选点全量清单（WGS84）" in markdown
    for item in candidates["items"]:
        assert item["candidateId"] in markdown
    assert str(result["selectedFacilityCount"]) in markdown

    docx = Document(io.BytesIO(client.get(f"/api/v1/tasks/{tid}/export?format=docx").content))
    docx_text = "\n".join(paragraph.text for paragraph in docx.paragraphs)
    assert "候选点全量清单" in docx_text and candidates["items"][0]["candidateId"] in docx_text
    assert "参数明细" in docx_text and "方案比较（What-if）" in docx_text


def test_export_invalid_format_and_unknown_task_are_explicit(client):
    tid = _completed_task(client)
    bad = client.get(f"/api/v1/tasks/{tid}/export?format=xlsx")
    assert bad.status_code == 422
    assert bad.json()["code"] == "EXPORT_FORMAT_INVALID"
    assert set(bad.json()["details"]["supported"]) == {"md", "docx", "pdf", "json"}

    missing = client.get("/api/v1/tasks/task_missing/export?format=md")
    assert missing.status_code == 404
    assert missing.json()["code"] == "TASK_NOT_FOUND"
