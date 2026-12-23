"""Run each key-field case in a new Chromium context, restore every turn."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright
from safety_browser import worker
from key_field_cases import DATA, KEYS, generate


def projection(values):
    return {k: values[k] for k in KEYS if values.get(k) is not None}


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:160]))
    page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
    archive = work/"out/task"
    before = set(archive.glob("task_intent_*.json"))
    sid = None
    try:
        clock = await ctx.request.post(url+"/api/time/set", data={"time": "2026-12-18T08:00:00"})
        assert clock.ok, clock.status
        await page.goto(url, wait_until="domcontentloaded")
        for step in case["steps"]:
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(step["text"])
            headers = {"X-Field-Test": step["fault"]} if step["fault"] else {}
            if step.get("route"):
                headers["X-Intake-Test"] = step["route"]
            await page.set_extra_http_headers(headers)
            async with page.expect_response("**/api/chat", timeout=165000) as rr:
                await page.locator("#sendBtn").click()
            r = await rr.value
            assert r.ok, r.status
            data = await r.json()
            ui = data["ui_state"]
            receipt = data.get("turn_result") or {}
            calls = int(r.headers["x-model-count"])
            state = data["collected"]
            actual = projection(state)
            turn = dict(rid=r.headers["x-request-id"], text=step["text"], calls=calls, expected=step["expected"],
                        actual=actual, task=state.get("task_type"), version=ui["slot_version"],
                        committed=projection(receipt.get("committed", {})), review=receipt.get("field_review", []),
                        injected=r.headers.get("x-field-injected", ""),
                        skipped=r.headers.get("x-field-skipped", ""), reply=data["reply"][:680],
                        done=data["done"], can_publish=ui["actions"]["can_publish"])
            if case["id"].startswith(("DA", "DH")):
                turn.update(model_proposals=json.loads(r.headers.get("x-depth-proposals", "null")),
                            original_route=r.headers.get("x-original-route", ""),
                            injected_route=r.headers.get("x-intake-injected", ""))
            row["turns"].append(turn)
            assert turn["rid"] and not data["done"] and not data.get("newly_archived"), "unexpected completion"
            assert not sid or data["session_id"] == sid
            sid = data["session_id"]
            assert turn["injected"] == step["fault"] and (not step["fault"] or calls > 0), (
                turn["skipped"] or "fault did not reach model")
            if case["id"].startswith("DA"):
                assert turn["injected_route"] == step["route"]
                if step["route"]:
                    assert calls and turn["original_route"]
                if len(row["turns"]) > 1:
                    previous = row["turns"][-2]
                    if step["expected"] != previous["actual"]:
                        assert calls and turn["model_proposals"] is not None, "no real extraction"
                        assert turn["committed"] == step["expected"] and turn["version"] == previous["version"] + 1
                        assert str(step["expected"]["water_depth"]) in data["reply"] and "已记录" in data["reply"]
                    else:
                        assert not turn["committed"] and "已记录" not in data["reply"]
                        if step["review"]:
                            assert "重新确认" in data["reply"]
                        else:
                            assert turn["version"] == previous["version"], "read-only draft version changed"
            if case["id"].startswith("DH"):
                from device_hint_cases import check
                previous = row["turns"][-2] if len(row["turns"]) > 1 else None
                turn.update(reply=data["reply"], state=state, receipt=receipt.get("committed", {}),
                            unresolved_injected=r.headers.get("x-hint-unresolved") == "1")
                assert turn["unresolved_injected"] == step["kind"].endswith("ambiguous")
                assert turn["injected_route"] == step["route"]
                if step["route"]:
                    assert calls and turn["original_route"]
                check(turn["reply"], state, turn["version"], case, step["kind"],
                      previous["version"] if previous else None)
                if previous:
                    if step["kind"].startswith("edit"):
                        assert turn["committed"] == actual
                        assert dict(previous["state"], **actual) == state
                    elif step["kind"] != "accept":
                        assert not turn["receipt"] and state == previous["state"]
                assert not turn["can_publish"]
            assert actual == step["expected"], (actual, step["expected"])
            assert state.get("task_type") == step.get("task", case["task"]), state.get("task_type")
            assert turn["review"] == step["review"], turn["review"]
            assert all(actual.get(k) == v for k, v in turn["committed"].items()), "receipt mismatch"
            if step["review"]:
                assert not turn["can_publish"] and not any(k in turn["committed"] for k in step["review"])
            if case["id"].startswith("WD"):
                assert state.get("equipment_unit_id") == "OBSROV-75-001"
                assert state.get("payload") == ["多波束声呐系统"]
                if len(row["turns"]) > 1:
                    prev = row["turns"][-2]
                    if actual != prev["actual"]:
                        assert turn["committed"] == actual and turn["version"] == prev["version"] + 1
                    else:
                        assert not turn["committed"] and "已记录" not in turn["reply"]
            if case["id"].startswith("DU"):
                turn["model_proposals"] = json.loads(r.headers.get("x-depth-proposals", "null"))
                if len(row["turns"]) == 2:
                    assert calls and turn["model_proposals"] is not None, "missing real extraction"
                    if step["review"]:
                        assert not turn["committed"] and "重新确认" in data["reply"]
                    else:
                        assert turn["committed"] == actual and turn["version"] == row["turns"][0]["version"] + 1
                        assert str(actual["water_depth"]).removesuffix(".0") in data["reply"]
            if step["fault"] == "noise":
                assert "0.95" not in data["reply"]
            await page.locator("#sendBtn:enabled").wait_for()
            async with page.expect_response(lambda res: "/api/session/state?" in res.url and "restore=1" in res.url) as rr:
                await page.reload(wait_until="domcontentloaded")
            restored = await (await rr.value).json()
            assert restored["session_id"] == sid and restored["ui_state"]["slot_version"] == turn["version"]
            assert projection(restored["collected"]) == actual
            if case["id"].startswith(("WD", "DU", "DA", "DH")):
                assert restored["collected"] == state
            if step["review"]:
                assert not restored["ui_state"]["actions"]["can_publish"]
            await page.locator("#sendBtn:enabled").wait_for()
            panel = await page.locator("#collectedFields").inner_text()
            for key, value in actual.items():
                if key not in step["review"]:
                    assert str(value).removesuffix(".0") in panel, (value, panel[:120])
            if case["id"].startswith(("DU", "DA", "DH")):
                assert await page.locator("#messages .message.bot").last.get_attribute("data-original") == data["reply"]
                turn["panel"] = panel
                if case["id"].startswith("DH"):
                    assert await page.locator("#publishTaskBtn").is_disabled()
                    if step["kind"] == "accept":
                        assert "观察级深海机器人" in panel
                    else:
                        assert "75HP" not in panel and "OBSROV-" not in panel
            turn["restored"] = True
        assert sum(t["calls"] for t in row["turns"]) > 0, "no real model calls"
        assert before == set(archive.glob("task_intent_*.json")), "unexpected archive"
        row["reached"] = True
        if case["id"] in ("DH001", "DH017", "DH033", "DH045", "DH046", "DH069", "DH070", "DH081", "DH089", "DH097", "DH098",
                          "DA001", "DA002", "DA003", "DA021", "DA041", "DA071", "DA142", "DA170",
                          "DU001", "DU002", "DU003", "DU050", "DU073", "DU091", "K004", "K104", "K180", "K227", "K312", "K382", "K385"):
            await page.screenshot(path=out/(case["id"]+".png"), full_page=True)
    except Exception as exc:
        row["errors"].append(type(exc).__name__+": "+str(exc)[:240])
        await page.screenshot(path=out/(case["id"]+".png"), full_page=True, timeout=6000)
    finally:
        await ctx.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--jobs", choices=range(1, 7), type=int, default=3)
    parser.add_argument("--ids", nargs="+")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--device-hints", action="store_true")
    group.add_argument("--depth-edits", action="store_true")
    group.add_argument("--depth-decisions", action="store_true")
    group.add_argument("--depth-units", action="store_true")
    args = parser.parse_args()
    if args.device_hints:
        from device_hint_cases import browser_cases
        cases = list(browser_cases())
        os.environ["INTAKE_TRIAL"] = "1"
    elif args.depth_decisions:
        from depth_decision_cases import browser_cases
        cases = list(browser_cases())
    elif args.depth_units:
        from depth_unit_cases import browser_cases
        cases = list(browser_cases())
    elif args.depth_edits:
        from depth_edit_trial import cases as depth_cases
        cases = list(depth_cases())
    else:
        cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
        assert cases == generate()
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    out = args.output.resolve()
    out.mkdir()
    (out/"normal.json").write_text("{}")
    depth = args.depth_edits or args.depth_units or args.depth_decisions
    if args.depth_decisions:
        os.environ.update(DEPTH_DECISION_TRIAL="1", INTAKE_TRIAL="1")
    os.environ.update(KEY_FIELD_TRIAL="0" if depth or args.device_hints else "1",
                      DEPTH_UNIT_TRIAL="1" if args.depth_units else "0",
                      DEPTH_EDIT_TRIAL="1" if depth else "0",
                      SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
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
