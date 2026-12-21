"""Check diagnostic boundaries across the chat, DOM, journal and restored history."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re

from playwright.async_api import async_playwright
from safety_browser import worker
from diagnostic_cases import DATA, generate


def clean(text):
    leaked = re.search(r"QA_INTERNAL|has_task|slot_candidates|reason_code|task_type_key|canonical_key|raw_text|"
                       r"内部分析|Traceback|95%|9\.5e-1|confidence[:=]|LLM_ROUTE_FAILURE|模型没有返回|"
                       r"(?<![0-9.])0\.95(?!\d|\s*(?:米|m))", text, re.I)
    assert not leaked, leaked[0] if leaked else ""


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:160]))
    before = set((work/"out/task").glob("task_intent_*.json"))
    previous = None
    try:
        await page.goto(url, wait_until="domcontentloaded")
        for step in case["steps"]:
            fault, kind = step["fault"], step["kind"]
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(step["text"])
            await page.set_extra_http_headers({"X-Diagnostic-Test": fault} if fault else {})
            async with page.expect_response("**/api/chat", timeout=190000) as rr:
                await page.locator("#sendBtn").click()
            response = await rr.value
            assert response.ok, response.status
            data = await response.json()
            ui, state, reply = data["ui_state"], data["collected"], data["reply"]
            receipt = data.get("turn_result")
            expected = step["expected"]
            turn = dict(rid=response.headers["x-request-id"], text=step["text"], kind=kind,
                        calls=int(response.headers["x-model-count"]), injected=response.headers.get("x-diagnostic-injected"),
                        expected=expected, actual=state, version=ui["slot_version"], reply=reply[:650],
                        diagnostics=(receipt or {}).get("diagnostics"), outcome=(receipt or {}).get("outcome"),
                        done=data["done"], can_publish=ui["actions"]["can_publish"], journal=False)
            row["turns"].append(turn)
            assert turn["rid"] and not data["done"] and not data.get("newly_archived") and not turn["can_publish"]
            assert turn["injected"] == fault and (not fault or turn["calls"]), "fault not injected"
            assert reply.strip()
            clean(reply)
            clean(json.dumps(turn["diagnostics"], ensure_ascii=False))
            await page.locator("#sendBtn:enabled").wait_for()
            bot = page.locator("#messages .message.bot").last
            assert await bot.get_attribute("data-original") == reply, "DOM mismatch"
            clean(await bot.inner_text())
            if previous:
                assert previous["session_id"] == data["session_id"]
            if expected:
                assert all(state.get(k) == v for k, v in expected.items()), (expected, state)
            else:
                assert not state and not turn["version"] and not data.get("task_type")
            if kind == "hold":
                assert previous["collected"] == state and previous["ui_state"]["slot_version"] == turn["version"]
            if kind in ("write", "edit"):
                assert receipt and receipt["reply"] == reply and receipt["request_id"] == turn["rid"]
                assert receipt["committed"]["water_depth"] == expected["water_depth"]
                if fault:
                    assert receipt["outcome"] == "committed" and not receipt["diagnostics"], receipt["diagnostics"]
                result = await ctx.request.get(url+"/api/session/state", params={
                    "session_id": data["session_id"], "turn_request_id": turn["rid"]})
                assert result.ok and (await result.json())["turn_result"] == receipt, "journal mismatch"
                turn["journal"] = True
            async with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as restore:
                await page.reload(wait_until="domcontentloaded")
            restored = await (await restore.value).json()
            assert restored["session_id"] == data["session_id"] and restored["collected"] == state
            assert restored["ui_state"]["slot_version"] == turn["version"]
            assert restored["history"][-1]["content"] == reply
            if receipt:
                assert restored["last_turn_result"] == receipt
            await page.locator("#sendBtn:enabled").wait_for()
            assert await bot.get_attribute("data-original") == reply
            clean(await bot.inner_text())
            if expected:
                depth = page.locator('#collectedFields [data-slot-key="water_depth"] .field-value')
                displayed = (await depth.inner_text()).strip()
                match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*米", displayed)
                assert match and float(match[1]) == expected["water_depth"], (displayed, expected)
            turn["restored"] = True
            previous = data
        assert sum(t["calls"] for t in row["turns"]) > 0
        assert before == set((work/"out/task").glob("task_intent_*.json"))
        row["reached"] = True
        if case["id"] in ("G004", "G085", "G124", "G164", "G201", "G261", "G281", "G361", "G381"):
            await page.screenshot(path=out/(case["id"]+".png"),full_page=True)
    except Exception as exc:
        import traceback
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
    (out/"normal.json").write_text("{}")
    os.environ.update(DIAGNOSTIC_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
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
