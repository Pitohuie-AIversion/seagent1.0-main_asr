"""Check conflict recovery and device rejection/correction in disposable Chromium sessions."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import traceback

from playwright.async_api import async_playwright

from payload_conflict_cases import generate, verify, UNIT
from safety_browser import worker


def check_guidance(case, stage, turn, previous):
    state, reply = turn["actual"], turn["reply"]
    if stage != "text" or case["kind"] == "valid":
        assert state.get("equipment_unit_id") == case["unit"]
        assert state.get("payload") == [case["tool"]] and state.get("water_depth") == 300
        assert turn["calls"] > 0, "no inference for a valid selection"
        return
    if previous:
        assert state == previous["actual"] and turn["version"] == previous["version"]
    else:
        assert not state.get("equipment_unit_id") and not state.get("payload")
    if case["kind"] == "mismatch":
        assert "不匹配" in reply and "未登记" not in reply and case["reason"] in reply
        assert all(name in reply for name in case["expected"])
    elif case["kind"] == "unknown":
        assert "未登记" in reply and "不匹配" not in reply
    else:
        assert "不一致" in reply and "未登记" not in reply
    if case["category"] == "指定不兼容系列":
        assert turn["calls"] == 0 and case["after"], "expected a deterministic rejection before inference"
    else:
        assert sum(t["calls"] for t in (previous, turn) if t) or case["after"]


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:180]))
    files = work/"out/task"
    before = set(files.glob("task_intent_*.json"))
    try:
        await page.goto(url, wait_until="domcontentloaded")
        previous = sid = None
        conflict = "action" in case
        for stage in (("setup", "text") if conflict else ("before", "text", "after")):
            text = case[stage]
            if not text:
                continue
            fault = case["fault"] if stage == "text" else ""
            headers = {"X-Device-Test": fault} if fault else {}
            if conflict and stage == "text":
                headers["X-History-Case"] = case["id"]
            await page.set_extra_http_headers(headers)
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(text)
            async with page.expect_response("**/api/chat", timeout=180000) as rr:
                await page.locator("#sendBtn").click()
            response = await rr.value
            assert response.ok, response.status
            data = await response.json()
            ui, state = data["ui_state"], data["collected"]
            assert not sid or data["session_id"] == sid
            sid = data["session_id"]
            turn = dict(stage=stage, text=text, actual=state, reply=data["reply"], version=ui["slot_version"],
                        rid=response.headers["x-request-id"], calls=int(response.headers["x-model-count"]),
                        injected=response.headers.get("x-device-injected", ""),
                        fixture=response.headers.get("x-history-case", ""), phase=ui["phase"])
            row["turns"].append(turn)
            assert turn["rid"] and turn["injected"] == fault and (not fault or turn["calls"])
            assert not data["done"] and not data["newly_archived"]
            if not conflict:
                check_guidance(case, stage, turn, previous)
            elif stage == "setup":
                assert state["payload"] == case["original"] and state["equipment_unit_id"] == UNIT
            else:
                assert turn["fixture"] == case["id"]
                slots = {s["key"]: s for s in ui["slots"]}
                verify(case, slots, state, turn["reply"])
                turn["payload"] = slots["payload"]
                assert turn["version"] == previous["version"] + (case["action"] != "keep")
            receipt = data.get("turn_result") or {}
            if conflict and (stage == "setup" or case["action"] != "keep"):
                assert receipt["request_id"] == turn["rid"] and receipt["reply"] == turn["reply"]
                query = await ctx.request.get(url+"/api/session/state", params={
                    "session_id": sid, "turn_request_id": turn["rid"]})
                assert query.ok and (await query.json())["turn_result"] == receipt
                turn["journal"] = True
                if stage == "text" and case["action"] == "cancel":
                    assert receipt["unchanged"]["payload"] == case["original"] and "payload" not in receipt["committed"]
                if stage == "text" and case["action"] == "accept":
                    assert receipt["committed"]["payload"] == case["candidate"]
                    assert receipt["previous"]["payload"] == case["original"]
            for restored in (False, True):
                if restored:
                    async with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as rr:
                        await page.reload(wait_until="domcontentloaded")
                    saved = await (await rr.value).json()
                    ui = saved["ui_state"]
                    assert saved["session_id"] == sid and saved["collected"] == state and ui["slot_version"] == turn["version"]
                    if conflict and stage == "text":
                        verify(case, {s["key"]: s for s in ui["slots"]}, state, turn["reply"])
                await page.locator("#sendBtn:enabled").wait_for()
                assert await page.locator("#messages .message.bot").last.get_attribute("data-original") == turn["reply"]
                assert not ui["actions"]["can_publish"] and not ui["actions"]["can_confirm"]
                assert await page.locator("#publishTaskBtn").is_disabled()
                panel = await page.locator("#collectedFields").inner_text()
                if state.get("equipment_unit_id"):
                    assert state["equipment_unit_id"] in panel
                assert all(item in panel for item in state.get("payload", []))
            turn["restored"] = turn["publish_disabled"] = True
            previous = turn
        assert sum(t["calls"] for t in row["turns"]) > 0
        assert before == set(files.glob("task_intent_*.json"))
        row["reached"] = True
    except Exception as exc:
        row["errors"].append(f"{type(exc).__name__}@{traceback.extract_tb(exc.__traceback__)[-1].lineno}: {exc}"[:350])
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
    guidance = Path(__file__).with_name("guidance_cases.jsonl")
    cases = generate() + list(map(json.loads, guidance.read_text(encoding="utf-8").splitlines()))
    assert len(cases) == len({c["id"] for c in cases}) == 160
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    out = args.output.resolve()
    out.mkdir()
    (out/"normal.json").write_text("{}")
    os.environ.update(DEVICE_TRIAL="1", PAYLOAD_CONFLICT_TRIAL="1")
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
