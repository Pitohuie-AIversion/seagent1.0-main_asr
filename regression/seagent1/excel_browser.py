"""Playwright assertions for fresh, isolated simulator workspaces. No live task dispatch."""
from datetime import datetime, timedelta
from urllib.parse import urlparse

from playwright.sync_api import expect


def check_welcome(page, send):
    assert urlparse(page.url).hostname == "127.0.0.1"
    expect(page.locator("#messages")).to_contain_text("知识与状态查询")
    for text in ("你具备什么样的能力", "你具备什么能力？", "你能干什么？"):
        result = send(text)
        assert "任务创建与准入" in result["reply"] and not result["collected"]
        assert "**" not in page.locator("#messages").inner_text()
    for text in ("请帮我创建水下婚纱摄影任务。", "帮我订两张明天去北京的机票"):
        result = send(text)
        assert not result["collected"] and "水下" in result["reply"]


def check_equipment(page, send, reload_draft):
    assert urlparse(page.url).hostname == "127.0.0.1"
    result = send("用观察级ROV。")
    assert not result["collected"].get("equipment_type")
    assert all(name in result["reply"] for name in ("观察级深海机器人", "轻型工作级深海机器人"))
    result = send("请推荐一台合适的机器人。")
    assert "OBSROV-75-001" in result["reply"] and not result["collected"].get("equipment_unit_id")
    result = send("具体机器人编号为 OBSROV-75-001。")
    assert result["collected"]["equipment_unit_id"] == "OBSROV-75-001"
    expect(page.locator("#collectedFields .payload-onboard")).to_contain_text("固有载荷")
    send("需要修改携带工具。")
    card = page.locator(".payload-selector-panel")
    expect(card).to_be_visible()
    sounder = "多波束声呐系统"
    laser = "激光标尺"
    assert send("携带工具为多波束声呐系统。")["collected"]["payload"] == [sounder]
    expect(card).to_have_count(0)
    result = send("修改携带工具")
    assert result["collected"]["payload"] == [sounder]
    reload_draft(result)
    expect(card).to_be_visible()
    card.get_by_role("button", name=laser, exact=True).click()
    with page.expect_response("**/api/chat", timeout=180000) as response:
        card.locator(".payload-selector-confirm").click()
    result = response.value.json()
    assert set(result["collected"]["payload"]) == {sounder, laser}
    assert not result.get("done") and not result.get("newly_archived")
    expect(card).to_have_count(0)
    expect(page.locator("#collectedFields")).to_contain_text(laser)
    result = send("去掉激光标尺。")
    assert result["collected"]["payload"] == [sounder]
    assert not send("确认发布")["ui_state"]["actions"]["can_publish"]


def check_area(page, send, reload_draft, check_time):
    assert urlparse(page.url).hostname == "127.0.0.1"
    result = send("创建采油树控制面板插入任务，油田为陵水17-2气田。")
    assert result["collected"]["oilfield_name"] == "陵水17-2气田"
    assert result["collected"]["oilfield_coordinates"] == {"lat": 17.525, "lon": 110.15}
    result = send("海域改为试验海域，油田经纬度为(17.89,111.45)。")
    assert result["collected"]["oilfield_name"] == "试验海域"
    assert result["collected"]["oilfield_coordinates"] == {"lat": 17.89, "lon": 111.45}
    reload_draft(result)
    expect(page.locator("#collectedFields")).to_contain_text("试验海域")
    result = send("两小时后开始，持续五个小时。")
    check_time(result, 7200, 18000)
    moved = send("整体推迟5分钟。")
    for field in ("start_time", "end_time"):
        assert datetime.fromisoformat(moved["collected"][field]) == (
            datetime.fromisoformat(result["collected"][field]) + timedelta(minutes=5))
    assert not send("确认发布")["ui_state"]["actions"]["can_publish"]
