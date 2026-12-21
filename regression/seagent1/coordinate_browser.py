"""Run route coordinate scenarios through the real UI and verify the restored draft."""
import argparse
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import traceback

from playwright.async_api import async_playwright

from coordinate_cases import DATA, generate, START, END
from safety_browser import worker


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:180]))
    before = set((work/"out/task").glob("task_intent_*.json"))
    try:
        kind, expected = case["kind"], case["expected"]
        messages = [case["setup"]] if case["setup"] else []
        if kind == "complete":
            normal = json.loads((work/"normal.json").read_text())
            sample = await ctx.request.post(url+"/api/robot/set-state-info", data={
                "robot_name": "OBSROV-75-001", "params": normal})
            assert sample.ok, sample.status
            now = (await (await ctx.request.get(url+"/api/time/current")).json())["current_time"]
            start = datetime.fromisoformat(now).replace(tzinfo=None, microsecond=0)+timedelta(minutes=5)
            messages = [t.format(start=start.isoformat(), end=(start+timedelta(hours=5)).isoformat())
                        for t in case["setup"]]
        point_turn = len(messages)
        messages.append(case["text"])
        if kind == "complete":
            messages.extend(["水深300米", "携带工具为多波束声呐系统"])
        await page.goto(url, wait_until="domcontentloaded")
        previous = None
        for number, message in enumerate(messages):
            fault = case["fault"] if number == point_turn else ""
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(message)
            await page.set_extra_http_headers({"X-Point-Test": fault} if fault else {})
            async with page.expect_response("**/api/chat", timeout=180000) as rr:
                await page.locator("#sendBtn").click()
            response = await rr.value
            assert response.ok, response.status
            data = await response.json()
            state, ui = data["collected"], data["ui_state"]
            turn = dict(text=message, rid=response.headers["x-request-id"],
                        calls=int(response.headers["x-model-count"]),
                        injected=response.headers.get("x-point-injected", ""),
                        actual=state, reply=data["reply"][:600], version=ui["slot_version"],
                        phase=ui["phase"], allowed=ui["actions"]["can_publish"], missing=data["missing"],
                        rules=[v["constraint_id"] for v in ui["constraint_state"]["violations"]])
            row["turns"].append(turn)
            assert turn["rid"] and turn["injected"] == fault and (not fault or turn["calls"]), "injection"
            if fault:
                assert "无法唯一匹配" not in data["reply"] and "未写入或仍需确认" not in data["reply"], "stale issue"
            assert not data["done"] and not data.get("newly_archived")
            assert "QA_INTERNAL" not in data["reply"] and "has_task" not in data["reply"]
            await page.locator("#sendBtn:enabled").wait_for()
            bot = page.locator("#messages .message.bot").last
            assert await bot.get_attribute("data-original") == data["reply"], "DOM"
            if previous:
                assert data["session_id"] == previous["session_id"]
            assert state.get("task_type") == case["task"], state
            assert not state.get("oilfield_coordinates")
            if kind != "complete" or number >= 6:
                assert state.get("water_depth") == case["depth"], state
            if number >= point_turn:
                for key in (START, END):
                    assert state.get(key) == expected.get(key), (key, state, expected)
            if number == point_turn and kind in {"invalid", "hold"}:
                assert previous["collected"] == state and previous["ui_state"]["slot_version"] == turn["version"], "changed"
                assert "已记录" not in data["reply"]
                if kind == "hold" and message.endswith("？"):
                    assert "未修改" in data["reply"] and "未进行作业可行性校验" in data["reply"], turn["reply"]
                if kind == "invalid":
                    assert "未修改" in data["reply"], turn["reply"]
            elif number == point_turn:
                assert turn["version"] == (previous["ui_state"]["slot_version"] if previous else 0) + 1
                assert "未写入" not in data["reply"] and "未修改" not in data["reply"], turn["reply"]
                if kind == "complete":
                    assert turn["version"] == 6
            if kind == "complete" and number == 7:
                assert state["equipment_unit_id"] == "OBSROV-75-001" and state["payload"] == ["多波束声呐系统"]
                assert state["cable_type"] == "海底油气管道"
                assert not turn["missing"] and turn["phase"] == "confirming" and turn["allowed"], turn
            else:
                assert not turn["allowed"]
            if number != point_turn or kind not in {"invalid", "hold"}:
                receipt = data["turn_result"]
                assert receipt["request_id"] == turn["rid"] and receipt["reply"] == data["reply"]
                if number == point_turn:
                    for key, value in expected.items():
                        if not previous or previous["collected"].get(key) != value:
                            assert receipt["committed"].get(key) == value, receipt
                result = await ctx.request.get(url+"/api/session/state", params={
                    "session_id": data["session_id"], "turn_request_id": turn["rid"]})
                assert result.ok and (await result.json())["turn_result"] == receipt, "journal"
                turn["journal"] = True
            async with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as restore:
                await page.reload(wait_until="domcontentloaded")
            restored = await (await restore.value).json()
            assert restored["session_id"] == data["session_id"] and restored["collected"] == state
            assert restored["ui_state"]["slot_version"] == turn["version"]
            assert restored["history"][-1]["content"] == data["reply"]
            await page.locator("#sendBtn:enabled").wait_for()
            assert await bot.get_attribute("data-original") == data["reply"]
            panel = await page.locator("#collectedFields").inner_text()
            for key in (START, END):
                if state.get(key):
                    lat, lon = state[key]["lat"], state[key]["lon"]
                    assert f"北纬 {lat:g} 度，东经 {lon:g} 度" in panel, panel[:380]
            turn["restored"] = True
            previous = data
        assert sum(t["calls"] for t in row["turns"]) > 0
        assert before == set((work/"out/task").glob("task_intent_*.json"))
        row["reached"] = True
        if case["id"] in ("P001", "P015", "P109", "P191", "P237", "P285", "P325", "P341", "P401", "P471"):
            await page.screenshot(path=out/(case["id"]+".png"), full_page=True)
    except Exception as exc:
        row["errors"].append(f"{type(exc).__name__}@{traceback.extract_tb(exc.__traceback__)[-1].lineno}: {exc}"[:400])
        await page.screenshot(path=out/(case["id"]+".png"), full_page=True, timeout=6000)
    finally:
        await ctx.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--jobs", choices=range(1, 7), type=int, default=3)
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate()
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    out = args.output.resolve()
    out.mkdir()
    subprocess.run([args.python, "-c", "import yaml,json;print(json.dumps(yaml.safe_load(open('regression/seagent1/cases.yaml'))['normal_telemetry']))"],
                   stdout=(out/"normal.json").open("w"), check=True)
    os.environ.update(POINT_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        print("Chromium", browser.version, flush=True)
        queue = iter(cases)
        await asyncio.gather(*(worker(browser, i, queue, out, args.python, exercise) for i in range(args.jobs)))
        await browser.close()
    results = list(map(json.loads, (out/"matrix.jsonl").read_text().splitlines()))
    assert sorted(r["id"] for r in results) == sorted(c["id"] for c in cases)
    raise SystemExit(int(any(r["errors"] or not r["reached"] for r in results)))


if __name__ == "__main__":
    asyncio.run(main())
