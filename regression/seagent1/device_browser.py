"""Run device scenarios through the real UI and verify the restored draft."""
import argparse
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import traceback

from playwright.async_api import async_playwright

from device_cases import DATA, generate, FLEET
from safety_browser import worker


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:180]))
    before = set((work/"out/task").glob("task_intent_*.json"))
    try:
        kind, expected = case["kind"], case["expected"]
        text = case["text"]
        if kind == "complete":
            normal = json.loads((work/"normal.json").read_text())
            if case["category"] == "TS-04":
                normal["water_turbidity"] = 15
            sample = await ctx.request.post(url+"/api/robot/set-state-info", data={
                "robot_name": expected["equipment_unit_id"], "params": normal})
            assert sample.ok, sample.status
            now = (await (await ctx.request.get(url+"/api/time/current")).json())["current_time"]
            start = datetime.fromisoformat(now).replace(tzinfo=None, microsecond=0)+timedelta(minutes=5)
            text = text.format(start=start.isoformat(), end=(start+timedelta(hours=5)).isoformat())
        await page.goto(url, wait_until="domcontentloaded")
        previous = None
        for message in filter(None, (case["setup"], text)):
            setup = previous is None and bool(case["setup"])
            fault = "" if setup else case["fault"]
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(message)
            headers = {"X-Device-Test": fault} if fault else {}
            if not setup and case.get("historical") is not None:
                headers["X-History-Case"] = case["id"]
            await page.set_extra_http_headers(headers)
            async with page.expect_response("**/api/chat", timeout=180000) as rr:
                await page.locator("#sendBtn").click()
            response = await rr.value
            assert response.ok, response.status
            data = await response.json()
            state, ui = data["collected"], data["ui_state"]
            turn = dict(text=message, rid=response.headers["x-request-id"],
                        calls=int(response.headers["x-model-count"]),
                        injected=response.headers.get("x-device-injected", ""),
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
            if not setup and kind == "hold":
                assert previous["collected"] == state and previous["ui_state"]["slot_version"] == turn["version"], "changed"
                if message.endswith(("先别改", "等我确认再改")):
                    assert "未修改草稿" in data["reply"] and "查询" not in data["reply"], "pause reply"
            want = dict(expected, equipment_unit_id=FLEET[2][1]) if setup else expected
            if kind == "unit":
                from regression.seagent1.unit_selection_cases import check_state
                turn["mode"] = ui["mode"]
                check_state(case, state, ui["mode"], setup)
                assert data["emergency"] == (ui["mode"] == "emergency")
                assert "最终校验" not in data["reply"]
                want = state
                if not setup:
                    if case["historical"] is not None:
                        turn["fixture"] = response.headers["x-history-case"]
                        assert turn["fixture"] == case["id"]
                    prior_version = previous["ui_state"]["slot_version"]
                    if case["unchanged"]:
                        assert prior_version == turn["version"]
                    else:
                        assert prior_version < turn["version"]
            elif kind == "identity":
                from regression.seagent1.device_identity_cases import check_state
                want = state
                if setup and not case["historical"] and not case["unchanged"]:
                    assert state["water_depth"] == 300 and not state.get("equipment_type")
                else:
                    check_state(case, state, before_edit=setup and bool(case["historical"]))
                if not setup:
                    assert case["hint"] in data["reply"] and "最终校验" not in data["reply"]
                    if case["unchanged"]:
                        assert previous["collected"] == state and previous["ui_state"]["slot_version"] == turn["version"]
                    if case["historical"]:
                        turn["fixture"] = response.headers["x-history-case"]
                        assert turn["fixture"] == case["id"]
                        assert previous["ui_state"]["slot_version"] < turn["version"]
            else:
                for key, value in want.items():
                    assert state.get(key) == value, (key, state.get(key), value)
            if not setup and kind == "complete":
                assert not data["missing"], data["missing"]
                assert state["cable_type"] == "海底油气管道"
                assert state["start_point"] == {"lat": 17.6, "lon": 111.0}
                assert state["end_point"] == {"lat": 17.7, "lon": 111.1}
                if case["category"] == "TS-04":
                    assert turn["phase"] == "blocked_soft" and "C014" in turn["rules"] and not turn["allowed"]
                else:
                    assert turn["phase"] == "confirming" and turn["allowed"], turn["rules"]
            else:
                assert not turn["allowed"]
            if (setup or (kind != "hold" and not case.get("unchanged"))
                    or (kind in ("identity", "unit") and (data.get("turn_result") or {}).get("request_id") == turn["rid"])):
                receipt = data["turn_result"]
                assert receipt["request_id"] == turn["rid"] and receipt["reply"] == data["reply"]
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
            if kind == "unit":
                assert restored["ui_state"]["mode"] == turn["mode"]
                assert all((unit in panel) == (unit == state.get("equipment_unit_id")) for _, unit, _, _ in FLEET)
            elif kind == "identity" and state.get("equipment_type"):
                assert expected["equipment_type"] in panel, panel[:280]
                if case["historical"]:
                    for key, label in (("equipment_type", expected["equipment_type"]),
                                       ("equipment_family", expected["equipment_type"].rsplit(" ", 1)[0])):
                        field = page.locator(f'#collectedFields [data-slot-key="{key}"] .field-value')
                        assert await field.inner_text() == label, panel[:280]
                    turn["display"] = expected["equipment_type"]
                assert all((unit in panel) == (unit == expected["equipment_unit_id"]) for _, unit, _, _ in FLEET)
            elif want.get("equipment_unit_id"):
                assert want["equipment_unit_id"] in panel and want["equipment_type"] in panel, panel[:140]
            else:
                assert not any(unit in panel for _, unit, _, _ in FLEET)
            turn["restored"] = True
            previous = data
        assert sum(t["calls"] for t in row["turns"]) > 0
        assert before == set((work/"out/task").glob("task_intent_*.json"))
        row["reached"] = True
        if case["id"] in ("UA001", "UA027", "UA065", "UA082", "UA099", "UA119", "DI001", "DI042", "DI061", "DI098", "DI111", "DI133", "E001", "E002", "E047", "E121", "E141", "E161", "E201", "E241", "E281", "E331"):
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
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--identity", action="store_true")
    suite.add_argument("--unit-selection", action="store_true")
    args = parser.parse_args()
    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate()
    if args.identity:
        from regression.seagent1.device_identity_cases import generate as identities
        cases = [dict(case, kind="identity") for case in identities()]
        os.environ["DEVICE_IDENTITY_TRIAL"] = "1"
    if args.unit_selection:
        from regression.seagent1.unit_selection_cases import generate as selections
        cases = [dict(case, kind="unit") for case in selections()]
        os.environ["UNIT_SELECTION_TRIAL"] = "1"
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    out = args.output.resolve()
    out.mkdir()
    subprocess.run([args.python, "-c", "import yaml,json;print(json.dumps(yaml.safe_load(open('regression/seagent1/cases.yaml'))['normal_telemetry']))"],
                   stdout=(out/"normal.json").open("w"), check=True)
    os.environ.update(DEVICE_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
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
