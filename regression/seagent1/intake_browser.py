"""Exercise intake through the actual page and verify the restored draft on each turn."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright
from safety_browser import worker
from intake_cases import DATA, generate


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:160]))
    page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
    archive = work/"out/task"
    before = set(archive.glob("task_intent_*.json"))
    previous = None
    try:
        await page.goto(url, wait_until="domcontentloaded")
        for setup, text in [(True, case["setup"]), (False, case["text"])]:
            if not text:
                continue
            fault = "" if setup else case["fault"]
            await page.locator("#sendBtn:enabled").wait_for()
            await page.locator("#messageInput").fill(text)
            await page.set_extra_http_headers({"X-Intake-Test": fault} if fault else {})
            async with page.expect_response("**/api/chat", timeout=180000) as rr:
                await page.locator("#sendBtn").click()
            response = await rr.value
            assert response.ok, response.status
            headers = response.headers
            data = await response.json()
            ui, state = data["ui_state"], data["collected"]
            expected = case["expected"]
            turn = dict(rid=headers["x-request-id"], text=text, calls=int(headers["x-model-count"]),
                        proposed=headers.get("x-original-route", ""), injected=headers.get("x-intake-injected", ""),
                        expected=expected, actual=state, task=data.get("task_type"), version=ui["slot_version"],
                        reply=data["reply"][:550], done=data["done"], can_publish=ui["actions"]["can_publish"])
            row["turns"].append(turn)
            assert turn["rid"] and not data["done"] and not data.get("newly_archived") and not turn["can_publish"]
            assert turn["injected"] == fault, ("injection", fault)
            assert not fault or turn["proposed"], "no actual route"
            assert not any(x in turn["reply"] for x in ("has_task=", "INJECTED", "injected router timeout"))
            if case["category"] in ("示例与转述", "否定与延后", "故障注入·误建"):
                assert "未创建或修改任务" in turn["reply"], turn["reply"][:100]
            if any(keyword in text for keyword in ("是否可行", "评估", "风险", "能不能做", "合适吗", "合理", "可以吗")):
                assert "未进行完整准入" in turn["reply"] and "未创建或修改任务" in turn["reply"]
            if "需要什么工具" in text:
                assert "可选的工具" in turn["reply"] and "未创建或修改任务" in turn["reply"]
            if previous:
                assert data["session_id"] == previous["session_id"]
                assert state == previous["collected"] and turn["version"] == previous["ui_state"]["slot_version"]
            if expected:
                assert all(state.get(k) == v for k, v in expected.items()), (expected, state)
                assert turn["task"] and turn["version"] > 0
            else:
                assert not state and not turn["task"] and not turn["version"], (state, turn["version"])
            await page.locator("#sendBtn:enabled").wait_for()
            async with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as restore:
                await page.reload(wait_until="domcontentloaded")
            restored = await (await restore.value).json()
            assert restored["session_id"] == data["session_id"] and restored["collected"] == state
            assert restored["ui_state"]["slot_version"] == turn["version"]
            await page.locator("#sendBtn:enabled").wait_for()
            panel = await page.locator("#collectedFields").inner_text()
            for k, value in expected.items():
                if k != "task_type":
                    assert str(value) in panel, (value, panel[:100])
            turn["restored"] = True
            previous = data
        assert sum(t["calls"] for t in row["turns"]) > 0, "no real model calls"
        assert before == set(archive.glob("task_intent_*.json")), "unexpected archive"
        row["reached"] = True
        if case["id"] in ("I001", "I012", "I201", "I246", "I361", "I401", "I461", "I492"):
            await page.screenshot(path=out/(case["id"]+".png"), full_page=True)
    except Exception as exc:
        row["errors"].append(type(exc).__name__+": "+str(exc)[:410])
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
    os.environ.update(INTAKE_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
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
