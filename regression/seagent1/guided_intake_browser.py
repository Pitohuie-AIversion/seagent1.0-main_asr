"""Exercise the shipped worksheet against an isolated Flask server and scripted LLM."""
from contextlib import contextmanager
import argparse
import json
import os
from pathlib import Path
import subprocess
from datetime import datetime
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def serve(configure=None):
    sys.path.insert(0, str(ROOT))
    import web_backend
    from tests.test_trial_intent_decisions import manager
    from src.knowledge_retriever import KnowledgeBase
    from werkzeug.serving import make_server

    from src.simulated_time import get_simulated_time

    get_simulated_time().set_current_time(datetime(2027, 1, 11, 9))
    kb = KnowledgeBase()
    web_backend.init_manager(manager(kb))
    if configure:
        configure(web_backend, kb)
    server = make_server("127.0.0.1", 0, web_backend.app, threaded=True)
    print(f"READY {server.server_port}", flush=True)
    server.serve_forever()


def exercise(page, url, artifact):
    page.set_default_timeout(15000)
    page.set_default_navigation_timeout(60000)
    page.goto(url, wait_until="domcontentloaded")
    replies = []
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def chat(click):
        with page.expect_response("**/api/chat") as response:
            click()
        assert response.value.ok, response.value.text()
        result = response.value.json()
        page.locator("#sendBtn:enabled").wait_for()
        replies.append(result["reply"])
        assert not result.get("final_json") and not result.get("ros2_control")
        return result

    def field(key):
        return page.locator(f'#missingFields [data-slot-key="{key}"] details.intake-field')

    page.locator("#messageInput").fill("创建采油树控制面板插入，机号待定")
    initial = chat(page.locator("#sendBtn").click)
    assert "准备什么时候开始" in initial["reply"]
    start = field("start_time")
    summary = start.locator(":scope > summary")
    summary.focus()
    summary.press("Enter")
    if not start.locator(".intake-panel").is_visible():
        summary.click()
    assert start.locator(".intake-panel").is_visible()
    assert "为什么要填" not in start.locator(".intake-panel").inner_text()
    assert "Why is this needed?" not in start.locator(".intake-panel").inner_text()
    start.locator('input[type="datetime-local"]').fill("2027-01-12T09:00")
    start.locator('input[type="number"]').fill("2")
    start.scroll_into_view_if_needed()
    if artifact:
        page.screenshot(path=str(artifact), animations="disabled")
    # Opening and preparing the form does not submit a turn.
    assert page.locator("#messages .message.user").count() == 1
    saved = chat(start.locator('button[type="submit"]').click)
    assert saved["collected"]["start_time"].startswith("2027-01-12T09:00"), saved
    assert saved["collected"]["end_time"].startswith("2027-01-12T11:00")
    version = saved["ui_state"]["slot_version"]

    basis = page.locator(".field-basis").filter(has_text="120 分钟")
    toggle = page.get_by_role("button", name="填写依据", exact=True).and_(
        page.locator(f'[aria-controls="{basis.get_attribute("id")}"]'))
    toggle.focus()
    closed = toggle.bounding_box()
    toggle.press("Enter")
    assert toggle.bounding_box() == closed and toggle.get_attribute("aria-expanded") == "true"
    assert basis.is_visible() and "11:00" in basis.inner_text()
    assert page.locator("#messages .message.user").count() == 2
    if artifact:
        basis.scroll_into_view_if_needed()
        basis.screenshot(path=str(artifact.with_name("guided-intake-basis.png")))

    toggle.press("Space")
    assert basis.is_hidden() and toggle.get_attribute("aria-expanded") == "false"
    depth = field("water_depth")
    depth.locator(":scope > summary").click()
    held = chat(depth.get_by_text("稍后填写", exact=True).click)
    assert held["ui_state"]["slot_version"] == version
    page.reload()
    depth.locator(":scope > summary").get_by_text("已暂缓", exact=False).wait_for()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#taskWorksheet").evaluate("(sheet) => sheet.open = true")
    depth.locator(":scope > summary").click()
    depth.locator("input").fill("315")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if artifact:
        depth.scroll_into_view_if_needed()
        page.screenshot(path=str(artifact.with_name(artifact.stem + "-mobile.png")), animations="disabled")
    updated = chat(lambda: depth.locator("input").press("Enter"))
    assert updated["collected"]["water_depth"] == 315
    assert updated["ui_state"]["slot_version"] > version
    oilfield = field("oilfield_name")
    oilfield.locator(":scope > summary").click()
    oilfield.locator("input").fill("流花11-1油田")
    # A second client advances the same draft while this worksheet is open.
    sid = saved["session_id"]
    concurrent = page.request.post(url + "/api/chat", data={"session_id": sid, "message": "把水深改为320米"})
    assert concurrent.ok and concurrent.json()["collected"]["water_depth"] == 320
    with page.expect_response("**/api/chat") as stale:
        oilfield.locator("button[type=submit]").click()
    assert stale.value.status == 409 and stale.value.json()["error"] == "DraftVersionChanged"
    page.get_by_text("草稿已变化，本次操作未执行。", exact=False).wait_for(state="attached")
    page.locator("#sendBtn:enabled").wait_for()
    oilfield.locator(":scope > summary").click()
    oilfield.locator("input").fill("流花11-1油田")
    submissions = []
    page.on("request", lambda request: submissions.append(request) if request.url.endswith("/api/chat") else None)
    located = chat(lambda: oilfield.locator("form").evaluate("(f) => {f.requestSubmit(); f.requestSubmit()}"))
    assert len(submissions) == 1
    assert located["collected"]["oilfield_name"] == "流花11-1油田" and located["collected"]["water_depth"] == 320
    page.set_viewport_size({"width": 1440, "height": 950})
    panel = page.locator("#robotCandidates")
    listed = chat(panel.get_by_role("button", name="查看匹配的机器人").click)
    assert listed["ui_state"]["slot_version"] == located["ui_state"]["slot_version"]
    unit = "WROV-250-001"
    choose = panel.get_by_role("button", name="选入本单 " + unit)
    assert panel.locator("article").count() == 1 and panel.get_by_text("设备占用待核实。", exact=False).is_visible()
    if artifact:
        panel.screenshot(path=str(artifact.with_name("guided-intake-robot-card.png")))
    page.reload()
    choose.wait_for()
    concurrent = page.request.post(url + "/api/chat", data={"session_id": sid, "message": "把水深改为325米"})
    assert concurrent.ok and not concurrent.json()["collected"].get("equipment_unit_id")
    with page.expect_response("**/api/chat") as old_card:
        choose.click()
    assert old_card.value.status == 409
    page.get_by_text("草稿已更新，请查看当前候选并重新选择机号。", exact=True).wait_for(state="attached")
    chat(panel.get_by_role("button", name="查看匹配的机器人").click)
    count = len(submissions)
    picked = chat(lambda: choose.evaluate("(b) => { b.click(); b.click(); }"))
    assert len(submissions) == count + 1 and submissions[-1].post_data_json["source"] == "unit_card"
    assert picked["collected"]["equipment_unit_id"] == unit
    assert not errors, errors
    print(json.dumps(replies, ensure_ascii=False, indent=2))


def multi_card_browser(page, url):
    page.goto(url)
    page.locator("#messageInput").fill("创建管缆巡检，水深300米，机号待定")
    with page.expect_response("**/api/chat"):
        page.locator("#sendBtn").click()
    panel = page.locator("#robotCandidates")
    panel.get_by_text("查看匹配的机器人").click()
    cards = panel.locator("article")
    panel.locator("select").wait_for()
    count = cards.count()
    assert count > 3
    panel.locator("select").select_option(label="轻型工作级深海机器人")
    assert cards.count() == 2
    panel.locator("select").select_option(value="")
    assert cards.count() == count
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def repeat_time_browser(page, url, artifact):
    page.goto(url)
    def send(message):
        page.locator("#messageInput").fill(message)
        with page.expect_response("**/api/chat") as response:
            page.locator("#sendBtn").click()
        assert response.value.ok
        return response.value.json()
    send("创建采油树控制面板插入，机号待定")
    send("开始时间改为2027-01-12T09:00，持续2小时")
    send("结束时间改为2027-01-12T08:00")
    assert "跨过午夜" in send("结束时间改为2027-01-12T08:00")["reply"]
    page.reload()
    repair = page.locator("#fieldRepairs")
    fields = repair.locator('input[type="datetime-local"]')
    fields.nth(0).fill("2027-01-12T09:00")
    fields.nth(1).fill("2027-01-12T14:00")
    if artifact:
        repair.screenshot(path=str(artifact.with_name("guided-intake-time-repair.png")))
    with page.expect_response("**/api/chat") as response:
        repair.locator("button[type=submit]").click()
    assert response.value.json()["collected"]["end_time"].startswith("2027-01-12T14:00")
    repair.wait_for(state="hidden")


def finite_choice_browser(page, url):
    page.goto(url, wait_until="domcontentloaded")
    group = page.locator("#messages .worksheet-choices")

    def turn(message, click=False):
        if not click:
            page.locator("#messageInput").fill(message)
        with page.expect_response("**/api/chat") as response:
            if click:
                group.get_by_role("button", name=message, exact=True).click()
            else:
                page.locator("#sendBtn").click()
        assert response.value.ok, response.value.text()
        page.locator("#sendBtn:enabled").wait_for()
        return response.value.json()

    def free_input(result):
        assert not result["ui_state"].get("option_menu")
        assert group.count() == 0 and page.locator("#seagent-option-chips-bar").count() == 0
        assert page.locator("#messageInput").is_enabled()

    turn("能建哪些任务？")
    assert group.get_by_role("button").count() == 4
    free_input(turn("管缆埋设", click=True))
    free_input(turn("明天5点开始，做6个小时"))
    turn("水深500米")
    assert group.get_by_role("button").count() == 3
    free_input(turn("光纤通信缆", click=True))
    free_input(turn("起点(20.81,115.73)"))
    turn("终点(20.82,115.74)")
    assert group.get_by_role("button").count() == 2
    turn("履带式海底重载作业机器人", click=True)
    turn("列出匹配的机号")
    assert group.get_by_role("button").count() == 1
    chosen = turn("CRAWLER-1600-001", click=True)
    assert chosen["collected"]["equipment_unit_id"] == "CRAWLER-1600-001"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-python", default=sys.executable)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--chrome", default="/usr/bin/google-chrome")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    with local_server(args.server_python, __file__) as (url, root):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.chrome)
            page = browser.new_page(viewport={"width": 1440, "height": 950}, locale="zh-CN")
            exercise(page, url, args.screenshot)
            with browser.new_context() as context:
                finite_choice_browser(context.new_page(), url)
            with browser.new_context() as context:
                multi_card_browser(context.new_page(), url)
            with browser.new_context() as context:
                repeat_time_browser(context.new_page(), url, args.screenshot)
            browser.close()
        assert not list((root / "out").rglob("task_intent_*.json"))


@contextmanager
def local_server(server_python, script):
    with tempfile.TemporaryDirectory(prefix="seagent-guided-browser-") as tmp:
        env = dict(os.environ, SEAGENT_TEST_RESULT_DIR=tmp + "/out", SEAGENT_RESULT_DIR=tmp + "/out", SEAGENT_LOG_DIR=tmp + "/log",
                   SEAGENT_DRAFT_DB=tmp + "/draft.db", SEAGENT_ROS2_ID_DIR=tmp + "/ids",
                   ENABLE_MCP="0", DISABLE_HOT_RELOAD="1", PYTHONDONTWRITEBYTECODE="1")
        with open(tmp + "/server.log", "w") as log:
            proc = subprocess.Popen([server_python, script, "--serve"], cwd=ROOT,
                                    env=env, stdout=subprocess.PIPE, stderr=log, text=True)
            try:
                for line in proc.stdout:
                    if line.startswith("READY "):
                        port = int(line.split()[1])
                        break
                else:
                    raise RuntimeError("Local test server failed to start")
                yield f"http://127.0.0.1:{port}", Path(tmp)
            finally:
                proc.terminate()
                proc.wait(timeout=10)


if __name__ == "__main__":
    serve() if sys.argv[1:] == ["--serve"] else main()
