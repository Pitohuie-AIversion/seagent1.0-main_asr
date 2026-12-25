"""Four end-to-end worksheet journeys using isolated Flask, scripted LLM and Chrome."""
import argparse
import json
import os
from pathlib import Path
import sys

from guided_intake_browser import local_server, serve

TREE = "采油树控制面板插入"
PIPE = "管缆巡检"
WITHDRAWN = "LROV-150-001"
MENU = "有哪些匹配且可以选择的机器人编号？"


def configure_fixture(backend, kb):
    from flask import request

    root = Path(os.environ["SEAGENT_DRAFT_DB"]).parent
    units = list(kb.robot_fleet["fleet_units"])

    @backend.app.before_request
    def refresh_test_catalogue():
        if request.path == "/api/chat":
            kb.robot_fleet["fleet_units"] = ([u for u in units if u["unit_id"] != WITHDRAWN]
                                             if (root / "withdraw").exists() else units)

    def simulated_send(*args):
        with (root / "sends").open("a") as counted:
            counted.write("send\n")
        raise AssertionError("A future task must remain deferred")

    backend._send_finalized_intent = simulated_send


class Journey:
    def __init__(self, page, url, root, cards, trace):
        self.page, self.url, self.root = page, url, root
        self.cards, self.trace = cards, trace
        page.set_default_timeout(18000)
        self.data = {}
        self.start_archives = self.archives()
        page.goto(url)

    def archives(self):
        return len(list((self.root / "out").rglob("task_intent_*.json")))

    def snapshot(self):
        response = self.page.request.get(self.url + "/api/session/state",
                                         params={"session_id": self.data["session_id"]})
        assert response.ok
        return response.json()

    def turn(self, text, click=None, publish=False):
        page = self.page
        if click is None:
            page.locator("#messageInput").fill(text)
            click = page.locator("#sendBtn").click
        previous = self.data.get("collected", {})
        with page.expect_response("**/api/chat") as received:
            click()
        response = received.value
        assert response.ok, (text, response.status, response.text())
        self.data = d = response.json()
        snap = self.snapshot()
        ui = d["ui_state"]
        assert snap["ui_state"]["slot_version"] == ui["slot_version"]
        assert snap["collected"] == d["collected"]
        assert all(d["collected"].get(s["key"]) == s["value"] for s in ui["slots"] if s["status"] == "valid"), text
        assert not d.get("ros2_control") and not (self.root / "sends").exists()
        archived = self.archives() - self.start_archives
        assert archived == int(publish), (text, archived, d["reply"])
        self.trace.append(dict(input=text, reply=d["reply"], phase=ui["phase"], version=ui["slot_version"],
                               changed={k: v for k, v in d["collected"].items() if previous.get(k) != v},
                               candidates=[r["unit_id"] for r in ui.get("robot_candidates", {}).get("items", [])],
                               archives=archived, sends=0))
        return d["reply"]

    def schedule(self):
        if not self.cards:
            return self.turn("开始时间改为2027-01-12T09:00，持续2小时")
        form = self.page.locator('#missingFields [data-slot-key="start_time"] details.intake-field')
        form.locator(":scope > summary").click()
        form.locator('input[type="datetime-local"]').fill("2027-01-12T09:00")
        form.locator('input[type="number"]').fill("2")
        return self.turn("右栏填写 09:00，预计 2 小时", form.locator('button[type="submit"]').click)

    def pick(self, unit):
        if self.cards:
            return self.turn("卡片选入 " + unit,
                             self.page.get_by_role("button", name="选入本单 " + unit, exact=True).click)
        return self.turn(unit)

    def tools(self, tool):
        if not self.cards:
            return self.turn("携带工具为" + tool)
        self.turn("修改携带工具")
        self.page.locator(".payload-option-btn").filter(has_text=tool).click()
        return self.turn("卡片确认携带 " + tool, self.page.locator(".payload-selector-confirm").click)

    def refresh(self):
        with self.page.expect_response("**/api/session/state?**") as restored:
            self.page.reload()
        assert restored.value.json()["collected"] == self.data["collected"]


def walkthrough(j, task, evidence):
    tree = task == TREE
    unit = "WROV-250-001" if tree else "LROV-150-002"
    tool = "液压飞线插拔工具" if tree else "侧扫声呐系统"
    j.turn("创建" + task + "，机号待定")
    assert "开始" in j.turn("还差什么")
    j.page.locator("#langSelect").select_option("en", force=True)
    assert "start" in j.turn("What is still missing?").lower()
    j.page.locator("#langSelect").select_option("zh", force=True)
    j.turn("确认发布")
    assert not j.data["ui_state"]["actions"]["can_publish"]
    if tree:
        j.turn("井口编号B07，水深300米")
        assert j.data["collected"]["wellhead_id"] == "B07"
        j.turn("先不定时间")
        j.turn("油田改为流花11-1油田")
    else:
        j.turn("水深改为300米")
        j.turn("管缆类型改为海底油气管道")
        j.turn("起点(17.60,111.00)，终点(17.70,111.10)")
    j.turn(MENU)
    options = j.trace[-1]["candidates"]
    assert unit in options
    if tree:
        assert options == [unit]
        j.turn("指定机器人编号 GWROV-250-001")
        reply = j.turn("指定机器人编号 OROV-75-001")
        assert "目录里的单机编号" in reply and unit in reply
        if j.cards and evidence:
            j.page.screenshot(path=str(evidence / "guided-tree-reselection.png"))
    else:
        before, version = j.data["collected"], j.trace[-1]["version"]
        assert len(options) > 1 and WITHDRAWN in options
        (j.root / "withdraw").touch()
        assert "重新选择" in j.pick(WITHDRAWN)
        assert j.data["collected"] == before and j.trace[-1]["version"] == version
        assert WITHDRAWN not in j.trace[-1]["candidates"]
        if j.cards and evidence:
            j.page.locator("#robotCandidates").screenshot(path=str(evidence / "guided-pipe-reselection.png"))
    j.pick(unit)
    assert j.data["collected"]["equipment_unit_id"] == unit
    slots = j.data["ui_state"]["slots"]
    assert next(s for s in slots if s["key"] == "equipment_type")["basis"]["inputs"]["equipment_unit_id"] == unit
    j.refresh()
    j.schedule()
    if tree:
        j.turn("开始时间改为2027-01-12T10:00")
        assert j.data["collected"]["end_time"].startswith("2027-01-12T12:00")
    j.tools(tool)
    assert tool in j.data["collected"]["payload"]
    assert all(s["status"] == "valid" for s in j.data["ui_state"]["slots"])
    assert j.data["ui_state"]["phase"] == "blocked_soft"
    j.refresh()
    if not tree:
        j.turn("水深改为15000米")
        assert j.data["ui_state"]["phase"] == "blocked_hard"
        j.turn("确认发布")
        assert not j.data["ui_state"]["actions"]["can_publish"]
        j.turn("水深改为300米")
        assert j.data["ui_state"]["phase"] == "blocked_soft"
    j.turn("忽略警告")
    assert j.data["ui_state"]["phase"] == "confirming"
    data = j.data["collected"].copy()
    j.turn("确认发布", j.page.locator("#publishTaskBtn").click if j.cards else None, publish=True)
    assert j.data["ui_state"]["read_only"] and j.data["ui_state"]["phase"] == "done"
    return data


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser()
    parser.add_argument("--server-python", required=True)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(exist_ok=True, parents=True)
    reports, expected, completed = {}, {}, []
    with local_server(args.server_python, __file__) as (url, root), sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/google-chrome")
        observer = p.request.new_context()
        other = observer.post(url + "/api/chat", data={"message": "创建管缆巡检，水深410米，机号待定"}).json()
        for task in (TREE, PIPE):
            for cards in (False, True):
                (root / "withdraw").unlink(missing_ok=True)
                with browser.new_context(viewport={"width": 1440, "height": 950}) as ctx:
                    label = task + (" · 卡片" if cards else " · 文字")
                    reports[label] = []
                    j = Journey(ctx.new_page(), url, root, cards, reports[label])
                    try:
                        state = walkthrough(j, task, args.evidence)
                    except Exception:
                        print(label, reports[label][-2:], flush=True)
                        raise
                    values = {s["key"]: state.get(s["key"]) for s in j.data["ui_state"]["slots"] if s["key"] != "task_id"}
                    if cards:
                        assert expected[task] == values
                    expected[task] = values
                    for sid, archive in completed:
                        saved = j.page.request.get(url + "/api/session/state", params={"session_id": sid}).json()
                        assert saved["ui_state"]["read_only"] and saved["collected"] == archive
                    untouched = observer.get(url + "/api/session/state", params={"session_id": other["session_id"]}).json()
                    assert untouched["collected"] == other["collected"]
                    assert untouched["ui_state"]["slot_version"] == other["ui_state"]["slot_version"]
                    completed.append((j.data["session_id"], j.data["collected"]))
                    print(label, len(reports[label]), "turns, 1 archive, 0 sends", flush=True)
        observer.dispose()
        browser.close()
    if args.evidence:
        (args.evidence / "guided-order-turns.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    serve(configure_fixture) if sys.argv[1:] == ["--serve"] else main()
