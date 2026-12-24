"""Playwright assertions for fresh, isolated simulator workspaces. No live task dispatch."""
from datetime import datetime, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from playwright.sync_api import expect


def check_presentation(page):
    """X05/X07: exercise the actual localized guide and the shipped renderer."""
    welcome = page.locator('#messages [data-message-kind="welcome"]')
    for language, query, admission, readonly in (
        ("zh", "知识与状态查询", "任务创建与准入", "只读模式"),
        ("en", "Knowledge & Status Query", "Task Creation & Admission", "read-only mode"),
        ("zh", "知识与状态查询", "任务创建与准入", "只读模式"),
    ):
        page.locator("#langSelect").select_option(language)
        expect(welcome).to_have_count(1)
        guide = welcome.locator(".welcome-guide")
        expect(guide.locator("h2")).to_have_text([query, admission])
        expect(guide.locator("strong").first).to_have_text(readonly)
        assert "**" not in guide.text_content() and "##" not in guide.text_content()
    page.evaluate("""() => {
        const sample = '**Answer** <img src="x"> [link](javascript:noop)';
        const box = document.createElement('div');
        for (const role of ['bot', 'assistant', 'user']) {
            box.innerHTML = window.SEAgentMarkdown.render(sample, role);
            if (box.querySelector('img,script,a[href]')) throw Error('unsafe rendered element');
            if (role === 'user' ? box.textContent !== sample : box.querySelector('strong')?.textContent !== 'Answer')
                throw Error('unexpected formatting for ' + role);
        }
    }""")


def check_welcome(page, send):
    assert urlparse(page.url).hostname == "127.0.0.1"
    expect(page.locator("#messages")).to_contain_text("知识与状态查询")
    check_presentation(page)
    for text in ("你具备什么样的能力", "你具备什么能力？", "你能干什么？", "你好，请问你能帮我做什么？"):
        count = page.locator("#messages .message.user").count()
        result = send(text)
        expect(page.locator("#messages .message.user")).to_have_count(count + 1)
        assert "任务创建与准入" in result["reply"] and not result["collected"]
        assert "**" not in page.locator("#messages").inner_text()
    for text in ("请帮我创建水下婚纱摄影任务。", "帮我订两张明天去北京的机票"):
        result = send(text)
        assert not result["collected"] and "水下" in result["reply"]


def check_catalogue(page, send, reload_draft, baseline):
    """Keep a valid inspection unit while asking about a burial robot."""
    assert urlparse(page.url).hostname == "127.0.0.1"
    assert baseline["collected"]["equipment_unit_id"] == "OBSROV-75-001"
    for message, expected in (
        ("凤凰座是什么", "600HP"),
        ("它最大能潜多深？", "3000 米"),
        ("它有哪些载荷？", "固有"),
        ("凤凰座适合本次管缆巡检吗？", "不满足"),
        ("什么是凤凰座？", "600HP"),
        ("那它的功率呢？", "600 HP"),
        ("那金牛座呢？", "1600 HP"),
        ("凤凰座能搭载侧扫声呐吗？", "选配"),
        ("介绍一下流花11-1油田", "305 米"),
        ("它的坐标是多少？", "115.73"),
        ("什么是多波束声呐？", "条带式"),
        ("有什么用？", "海床测绘"),
        ("当前任务的机器人是什么？", "OBSROV-75-001"),
        ("凤凰座的额定水深是多少？", "3000 米"),
    ):
        data = send(message)
        assert expected in data["reply"] and not data.get("ros2_control")
        assert data["ui_state"]["slot_version"] == baseline["ui_state"]["slot_version"]
        assert data["collected"] == baseline["collected"]
        if "多深" in message or message in {"那它的功率呢？", "什么是多波束声呐？"}:
            reload_draft(data)
    depth = baseline["collected"]["water_depth"]
    expect(page.locator('.field-row.valid[data-slot-key="water_depth"] .field-value').first).to_contain_text(f"{depth:g}")


def check_equipment(page, send, reload_draft):
    assert urlparse(page.url).hostname == "127.0.0.1"
    result = send("用观察级ROV。")
    assert not result["collected"].get("equipment_type")
    assert all(name in result["reply"] for name in ("观察级深海机器人", "轻型工作级深海机器人"))
    result = send("请推荐一台合适的机器人。")
    assert "OBSROV-75-001" in result["reply"] and not result["collected"].get("equipment_unit_id")
    result = send("具体机器人编号为 OBSROV-75-001。")
    assert result["collected"]["equipment_unit_id"] == "OBSROV-75-001"
    check_catalogue(page, send, reload_draft, result)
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
    expect(card).to_be_visible()
    detour = send("凤凰座是什么")
    assert "600HP" in detour["reply"] and detour["collected"] == result["collected"]
    assert detour["ui_state"]["slot_version"] == result["ui_state"]["slot_version"]
    expect(card).to_be_visible()
    reload_draft(detour)
    expect(card).to_be_visible()
    card.get_by_role("button", name=laser, exact=True).click()
    with page.expect_response("**/api/chat", timeout=180000) as response:
        card.locator(".payload-selector-confirm").click()
    result = response.value.json()
    assert set(result["collected"]["payload"]) == {sounder, laser}
    assert not result.get("done") and not result.get("newly_archived")
    expect(card).to_have_count(0)
    expect(page.locator("#collectedFields")).to_contain_text(laser)
    for text, expected in (("去掉前视声呐系统", "固有"), ("帮我创建水下摄影任务", "请描述")):
        declined = send(text)
        assert expected in declined["reply"] and declined["collected"] == result["collected"]
        assert declined["ui_state"]["slot_version"] == result["ui_state"]["slot_version"]
    result = send("去掉激光标尺。")
    assert result["collected"]["payload"] == [sounder]
    assert not send("确认发布")["ui_state"]["actions"]["can_publish"]


def check_area(page, send, reload_draft, check_time):
    assert urlparse(page.url).hostname == "127.0.0.1"
    result = send("创建采油树控制面板插入任务，油田为陵水17-2气田。")
    assert result["collected"]["oilfield_name"] == "陵水17-2气田"
    assert result["ui_state"]["constraint_state"]["source"] != "stale_validation_result"
    expect(page.locator("#taskNextStepBody")).not_to_contain_text("历史校验结果已过期")
    assert result["collected"]["oilfield_coordinates"] == {"lat": 17.525, "lon": 110.15}
    result = send("油田为流花11-1油田，坐标(20.812,115.732)。")
    assert result["collected"]["oilfield_coordinates"] == {"lat": 20.812, "lon": 115.732}
    reload_draft(result)
    result = send("水深改为300米。")
    assert result["collected"]["water_depth"] == 300
    assert result["collected"]["oilfield_coordinates"] == {"lat": 20.812, "lon": 115.732}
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
    blocked = send("确认发布")["ui_state"]
    assert not blocked["actions"]["can_publish"]
    assert blocked["constraint_state"]["source"] != "stale_validation_result"
    expect(page.locator("#taskNextStepBody")).not_to_contain_text("历史校验结果已过期")


def main():
    """Use the private model-backed server launched by isolated_http.run."""
    import os
    from time import monotonic
    from playwright.sync_api import sync_playwright

    url = os.environ["SEAGENT_BASE_URL"]
    if urlparse(url).hostname != "127.0.0.1" or os.environ.get("ENABLE_MCP") != "0":
        raise SystemExit("Only an isolated loopback simulator is supported")
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROME_BIN"))
        for scenario in ("equipment", "area"):
            page = browser.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(url)
            button = page.locator("#sendBtn:enabled")

            def send(text):
                button.wait_for()
                page.locator("#messageInput").fill(text)
                start = monotonic()
                with page.expect_response("**/api/chat", timeout=180000) as response:
                    button.click()
                data = response.value.json()
                print(scenario, text, round(monotonic() - start, 2), response.value.headers.get("x-request-id"))
                assert response.value.ok and not data.get("done") and not data.get("newly_archived")
                button.wait_for()
                return data

            def restore(result):
                with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as rr:
                    page.reload(wait_until="domcontentloaded")
                state = rr.value.json()
                assert state["session_id"] == result["session_id"]
                assert state["ui_state"]["slot_version"] == result["ui_state"]["slot_version"]
                assert state["collected"] == result["collected"]
                button.wait_for()

            def check_time(result, offset, span):
                def local_time(raw):
                    value = datetime.fromisoformat(raw)
                    return value if value.tzinfo else value.replace(tzinfo=ZoneInfo("Asia/Shanghai"))

                a, b = (local_time(result["collected"][k]) for k in ("start_time", "end_time"))
                now = local_time(page.request.get(url + "/api/time/current").json()["current_time"])
                assert offset - 180 <= (a - now).total_seconds() <= offset + 1
                assert (b - a).total_seconds() == span

            if scenario == "equipment":
                check_welcome(page, send)
                send("创建管缆巡检任务，水深300米。")
                check_equipment(page, send, restore)
            else:
                check_area(page, send, restore, check_time)
            page.context.close()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
