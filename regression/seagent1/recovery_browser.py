"""Drive real UI turns, then check original receipts independently of current state."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright
from recovery_cases import cases, START, NEWER, FAULTS, ROLLBACK, verify
from safety_browser import worker

UNKNOWN = ("unknown_before", "unknown_after")


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.set_default_timeout(45000)
    page.on("pageerror", lambda err: row["errors"].append(str(err)[:180]))
    page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
    mode = case["mode"]
    row.update(mode=mode, checks=[])
    archive = work/"out/task"
    before = set(archive.glob("task_intent_*.json"))

    async def ready():
        await page.locator("#sendBtn:enabled").wait_for()

    async def record(response, payload, fault="", replay=False):
        result = await response.json()
        headers = response.headers
        calls = int(headers["x-model-count"])
        injected = headers.get("x-recovery-injected", "")
        row["turns"].append(dict(rid=headers["x-request-id"], text=payload["message"],
                                  client_turn=payload["client_turn_id"], status=response.status,
                                  calls=calls, fault=injected, replay=result.get("replayed", False),
                                  reply=result.get("reply"), receipt=result.get("turn_result"),
                                  version=(result.get("ui_state") or {}).get("slot_version"),
                                  state=result.get("collected"), error=result.get("error")))
        assert injected == fault and not result.get("newly_archived") and not result.get("done")
        if replay:
            assert result.get("replayed") and calls == 0, result.get("error")
        return result

    async def send(text, fault="", *, drop=False):
        await ready()
        await page.locator("#messageInput").fill(text)
        await page.set_extra_http_headers({"X-Recovery-Test": fault} if fault else {})
        if drop:
            lost = []

            async def lose(route):
                payload = route.request.post_data_json
                response = await route.fetch(timeout=165000)
                lost.append((payload, await record(response, payload)))
                await route.abort("failed")

            await page.route("**/api/chat", lose, times=1)
            async with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/api/chat"),
                                         timeout=170000):
                await page.locator("#sendBtn").click()
            await ready()
            return lost[0]
        async with page.expect_response("**/api/chat", timeout=165000) as event:
            await page.locator("#sendBtn").click()
        response = await event.value
        payload = response.request.post_data_json
        result = await record(response, payload, fault)
        await page.set_extra_http_headers({})
        await ready()
        assert response.status == (503 if fault in ROLLBACK + UNKNOWN else 200), result.get("error")
        return payload, result

    async def state(*, cold=False, rid=None, other=False, status=200):
        params = {"session_id": "foreign" if other else sid}
        if rid:
            params["turn_request_id"] = rid
        response = await ctx.request.get(url+"/api/session/state", params=params,
                                         headers={"X-Recovery-Test": "cold"} if cold else {})
        row["checks"].append([params.get("turn_request_id", "snapshot"), response.status, cold, other])
        assert response.status == status
        if cold:
            assert response.headers["x-recovery-injected"] == "cold"
        return await response.json()

    async def replay(payload, status):
        response = await ctx.request.post(url+"/api/chat", data=payload, timeout=165000)
        result = await record(response, payload, replay=status == 200)
        assert response.status == status and row["turns"][-1]["calls"] == 0
        return result

    try:
        await page.goto(url, wait_until="domcontentloaded")
        _, initial = await send(START)
        sid = initial["session_id"]
        payload, result = await send(case["text"], mode if mode in FAULTS + UNKNOWN else "", drop=mode == "lost")
        if mode in UNKNOWN:
            assert result["error"] == "DraftStorageUnavailable" and not result.get("reply")
            original_id = row["turns"][-1]["rid"]
            snapshot = await state(cold=True)
            committed = mode == "unknown_after"
            assert snapshot["collected"]["water_depth"] == (case["depth"] if committed else 260)
            receipt_query = await state(rid=original_id, status=200 if committed else 404)
            retry, result = await send(case["text"])
            assert retry["client_turn_id"] == payload["client_turn_id"]
            assert bool(result.get("replayed")) == committed
            if committed:
                assert receipt_query["turn_result"] == result["turn_result"] and not row["turns"][-1]["calls"]
                result = dict(result, request_id=original_id)
        if mode in ROLLBACK:
            assert result["error"] == "DraftStorageUnavailable" and not result.get("reply")
            rollback = await state()
            assert rollback["collected"] == initial["collected"] and len(rollback["history"]) == 2
            await state(rid=row["turns"][-1]["rid"], status=404)
        if mode in ROLLBACK or mode == "lost":
            assert await page.locator("#messageInput").input_value() == case["text"]
            retry, answer = await send(case["text"])
            assert retry["client_turn_id"] == payload["client_turn_id"]
            if mode == "lost":
                assert answer["replayed"] and answer["turn_result"] == result["turn_result"]
                assert not row["turns"][-1]["calls"]
            else:
                result = answer
        verify(case, result, initial)
        receipt = result["turn_result"]
        rid = result["request_id"]
        row.update(original=rid, saved=receipt)
        assert (await state(rid=rid))["turn_result"] == receipt
        if mode in ("later", "stale"):
            _, latest = await send(NEWER)
            assert latest["collected"]["water_depth"] == 350
        else:
            latest = result
        current = await state(cold=True)
        assert current["last_turn_result"] == latest["turn_result"]
        assert current["collected"] == latest["collected"]
        assert len(current["history"]) == (6 if mode in ("later", "stale") else 4)
        if mode == "conflict":
            await replay(dict(payload, message=NEWER), 409)
        if mode == "stale":
            await replay(dict(payload, client_turn_id="e"*32), 409)
        if mode == "lookup":
            await state(rid=rid, other=True, status=404)
        for _ in range(3 if mode == "repeat" else 1):
            original = await replay(payload, 200)
            assert original["turn_result"] == receipt and original["reply"] == receipt["reply"]
            assert original["collected"] == current["collected"] and original["history"] == current["history"]
        async with page.expect_response(lambda res: "/api/session/state?" in res.url and "restore=1" in res.url) as rr:
            await page.reload(wait_until="domcontentloaded")
        restored = await (await rr.value).json()
        await ready()
        assert restored["session_id"] == sid and restored["history"] == current["history"]
        assert restored["collected"] == current["collected"]
        assert restored["ui_state"]["slot_version"] == latest["ui_state"]["slot_version"]
        panel = await page.locator("#collectedFields").inner_text()
        assert str(int(latest["collected"]["water_depth"])) in panel
        assert await page.locator("#messages .message.bot").last.get_attribute("data-original") == latest["reply"]
        assert await page.locator("#publishTaskBtn").is_disabled()
        row.update(panel=panel, history=restored["history"], version=restored["ui_state"]["slot_version"])
        if case["id"] in {"CR001", "CR009", "CR020", "CR025", "CR033", "CR045", "CR052", "CR065", "CR086", "CR097", "CR098"}:
            await page.screenshot(path=out/(case["id"]+".png"), full_page=True)
        if mode == "reset":
            async with page.expect_response("**/api/reset") as reset:
                await page.locator("#resetBtn").click()
            assert (await reset.value).ok
            await state(rid=rid, status=404)
            assert not (await state(cold=True))["exists"]
            await replay(payload, 409)
        assert sum(t["calls"] for t in row["turns"]) and before == set(archive.glob("task_intent_*.json"))
        row["reached"] = True
    except Exception as exc:
        import traceback
        row["errors"].append(traceback.format_exc()[-450:])
        await page.screenshot(path=out/(case["id"]+".png"), full_page=True, timeout=6000)
    finally:
        await ctx.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 7), default=4)
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    samples = cases()
    for number, mode in enumerate(UNKNOWN, 97):
        samples.append(dict(id=f"CR{number:03}", mode=mode, category="确认与核对同时中断",
                            text="把水深改为310米", depth=310))
    samples = [c for c in samples if not args.ids or c["id"] in args.ids]
    assert len(samples) == (len(args.ids) if args.ids else 98)
    out = args.output.resolve()
    out.mkdir()
    (out/"normal.json").write_text("{}")
    os.environ.update(RECOVERY_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        print("Chromium", browser.version, flush=True)
        queue = iter(samples)
        await asyncio.gather(*(worker(browser, i, queue, out, args.python, exercise) for i in range(args.jobs)))
        await browser.close()
    results = list(map(json.loads, (out/"matrix.jsonl").read_text().splitlines()))
    assert sorted(r["id"] for r in results) == sorted(c["id"] for c in samples)
    return int(any(r["errors"] or not r["reached"] for r in results))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
