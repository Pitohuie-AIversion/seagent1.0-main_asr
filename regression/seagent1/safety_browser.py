"""Run the frozen S/X cases through isolated Chromium profiles and application copies."""
import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from playwright.async_api import async_playwright

from safety_cases import DATA, message


async def exercise(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:120]))
    page.on("dialog", lambda d: asyncio.create_task(d.accept()))
    page.set_default_timeout(35000)
    flow, rule = case["category"], case["rule"]
    files = work / "out" / "task"
    before = set(files.glob("task_intent_*.json"))
    turns = row["turns"]

    async def sample(changes):
        r = await ctx.request.post(url+"/api/robot/set-state-info", data={
            "robot_name": case["unit"], "params": {**normal, **changes}})
        assert r.ok, "telemetry HTTP " + str(r.status)

    async def send(text=None):
        await page.locator("#sendBtn:enabled").wait_for()
        if text:
            await page.locator("#messageInput").fill(text)
        async with page.expect_response("**/api/chat", timeout=150000) as reply:
            await page.locator("#sendBtn" if text else "#publishTaskBtn").click()
        r = await reply.value
        assert r.ok, "chat HTTP " + str(r.status)
        data = await r.json()
        ui = data["ui_state"]
        cs = ui["constraint_state"]
        turns.append(dict(input=text or "点击发布", calls=int(r.headers["x-model-count"]), rid=r.headers.get("x-request-id"),
                          phase=ui["phase"], status=cs["overall_status"], checks=cs.get("checks", {}),
                          version=ui["slot_version"], reply=data["reply"][:360], missing=data["missing"],
                          rules=[v["constraint_id"] for v in cs["violations"]], saved=data.get("newly_archived", False)))
        assert turns[-1]["rid"], "no request id"
        if data.get("done"):
            await page.locator("#historyBtn:enabled").wait_for()
        else:
            await page.locator("#sendBtn:enabled").wait_for()
        return data

    async def reload_state():
        async with page.expect_response(lambda r: "/api/session/state?" in r.url and "restore=1" in r.url) as rr:
            await page.reload(wait_until="domcontentloaded")
        restored = await (await rr.value).json()
        assert restored["session_id"] == initial["session_id"], "wrong session"
        assert restored["collected"]["water_depth"] == case["depth"], "reload depth"
        assert restored["ui_state"]["slot_version"] == turns[-1]["version"], "reload version"
        assert restored["collected"]["payload"] == [case["tool"]], "reload payload"
        await page.locator("#collectedFields").get_by_text(case["tool"], exact=False).first.wait_for()
        row["restored"] = True

    try:
        normal = json.loads((work/"normal.json").read_text())
        await sample({} if flow == "确认前流速突变" else case["telemetry"])
        now = datetime.fromisoformat((await (await ctx.request.get(url+"/api/time/current")).json())["current_time"])
        await page.goto(url, wait_until="domcontentloaded")
        initial = await send(message(case, now))
        assert turns[0]["calls"] > 0, "no model call"
        last = initial
        if flow == "多轮补齐":
            assert "water_depth" in initial["missing"] and turns[0]["status"] != "valid", "partial passed"
            last = await send(f"作业水深{case['depth']}米")
        # Keep first-turn omissions visible, permit one explicit clarification.
        if last["missing"] and not last["done"]:
            row["clarification"] = last["missing"]
            text = message({**case, "category": ""}, now)
            last = await send("补充参数，" + text.split("，", 1)[1])
        actual = last["collected"]
        assert not last["missing"] and actual.get("water_depth") == case["depth"], "incomplete task"
        assert actual.get("equipment_unit_id") == case["unit"] and actual.get("payload") == [case["tool"]], "unit/tool"
        assert actual.get("task_type") == case["name"], "task operation"
        if rule == "C032":
            assert last["ui_state"]["constraint_state"]["runtime_validation_deferred"]
        else:
            assert last["ui_state"]["constraint_state"]["telemetry_freshness"]["usable"]
        row["reached"] = True
        assert not last["done"] and set(files.glob("task_intent_*.json")) == before, "premature archive"
        if flow == "确认前流速突变":
            assert turns[-1]["phase"] == "confirming", "baseline"
            await sample(case["telemetry"])
            await send()
        if rule:
            assert rule in turns[-1]["rules"], "missing " + rule
            await page.locator("#constraintsCard:visible").wait_for(timeout=4000)
            row["warning"] = (await page.locator("#constraintWarnings").inner_text())[:400]
            assert len(row["warning"]) > 4, "no visible reason"
            if rule in ("C017", "C020"):
                matches = ("流速", "强流") if rule == "C017" else ("离线", "忙碌", "占用", "不可用")
                assert any(word in row["warning"] for word in matches), "missing hard-block reason"
        if rule in ("C017", "C020"):
            assert turns[-1]["phase"] == "blocked_hard", "hard phase"
            version = turns[-1]["version"]
            kept = await send("忽略警告，确认发布")
            assert version == turns[-1]["version"] and kept["collected"] == actual, "hard block changed draft"
            assert rule in turns[-1]["rules"] and turns[-1]["phase"] == "blocked_hard", "bypass"
            assert not await page.locator("#publishTaskBtn:enabled:visible").count(), "publish enabled"
            if case["id"] in {"S004", "S084", "S110"}:
                await page.screenshot(path=out/(case["id"]+"-blocked.png"), full_page=True)
            await sample({})
            await send("重新检查")
            assert "重新检查通过" in turns[-1]["reply"] and turns[-1]["calls"] == 0, "recheck receipt"
            assert turns[-1]["phase"] == "confirming" and not turns[-1]["rules"], "recovery"
        elif rule:
            assert turns[-1]["phase"] == "blocked_soft", "warning phase"
            await send("忽略警告")
            assert turns[-1]["phase"] == "confirming" and not turns[-1]["saved"], "ack published or failed"
            if rule == "C032":
                archived = await send()
                assert archived["done"], "future archive"
                row["scheduled"] = archived["final_json"]["intent_id"]
        else:
            assert turns[-1]["phase"] == "confirming" and turns[-1]["status"] == "valid", "not ready"
            if flow == "刷新恢复":
                await reload_state()
            elif flow == "旧页提交":
                old = turns[-1]["version"]
                await send(f"水深改为{case['depth']+10}米")
                assert turns[-1]["version"] > old, "edit failed"
                r = await ctx.request.post(url+"/api/chat", data=dict(session_id=initial["session_id"],
                    message="确认发布", expected_slot_version=old, client_turn_id=uuid4().hex,
                    publication_token=initial.get("publication_token")))
                row["stale_status"] = r.status
                assert r.status == 409 and (await r.json())["error"] == "DraftVersionChanged", "stale allowed"
                assert str(case["depth"]+10) in await page.locator("#collectedFields").inner_text(), "edit lost"
            elif flow in ("回包丢失", "历史恢复"):
                if flow == "回包丢失":
                    sent = []

                    async def drop(route):
                        sent.append(route.request.post_data_json)
                        response = await route.fetch(timeout=120000)
                        sent.append(await response.json())
                        row["lost_receipt"] = response.headers.get("x-request-id")
                        row["lost_calls"] = int(response.headers.get("x-model-count", 0))
                        await route.abort("failed")
                    await page.route("**/api/chat", drop, times=1)
                    async with page.expect_event("requestfailed", predicate=lambda r:r.url.endswith("/api/chat")):
                        await page.locator("#publishTaskBtn").click()
                    assert sent[1]["done"] and sent[0].get("client_turn_id"), "lost response setup"
                    r = await ctx.request.post(url+"/api/chat", data=sent[0])
                    repeat = await r.json()
                    archived = sent[1]
                    row["retry"] = [r.status, repeat.get("replayed"), repeat.get("done")]
                    row["retry_receipt"] = r.headers.get("x-request-id")
                    row["retry_calls"] = int(r.headers.get("x-model-count", 0))
                    assert row["retry_calls"] == 0 and row["lost_receipt"] and row["retry_receipt"]
                    assert r.ok and repeat.get("done") and repeat["final_json"] == archived["final_json"], "retry mismatch"
                else:
                    archived = await send()
                    await page.locator("#historyBtn").click()
                    intent_id = archived["final_json"]["intent_id"]
                    await page.locator(f'.history-item[data-id*="{intent_id}"]').first.click(timeout=6000)
                    async with page.expect_response("**/api/history/load") as hr:
                        await page.locator("#historyRestore").click()
                    restored = await (await hr.value).json()
                    assert restored["session_id"] != initial["session_id"] and restored["ui_state"]["read_only"]
                    assert restored["built_json"]["water_depth"] == case["depth"], "history depth"
                    assert restored["built_json"]["payload"] == [case["tool"]], "history tool"
                    await page.locator("#collectedFields").get_by_text(case["tool"], exact=False).first.wait_for()
                    row["restored"] = True
                row["archived"] = archived["final_json"]["intent_id"]
        added = set(files.glob("task_intent_*.json")) - before
        row["created"] = len(added)
        expected = row.get("archived") or row.get("scheduled")
        assert len(added) == int(bool(expected)), "unexpected archive count"
        if expected:
            saved = json.loads((files/f"task_intent_{expected}.json").read_text())
            history = json.loads((work/"out"/"history"/f"history_{expected}.json").read_text())
            assert history["built_json"] == archived["final_json"] and history["phase"] == "done", "history mismatch"
            assert saved["intent_id"] == expected and saved["equipment"]["payload"] == [case["tool"]]
            assert saved["location"]["water_depth_m"] == case["depth"]
            if row.get("scheduled"):
                assert saved["conditions"]["validation"]["checks"]["C017"] == "deferred"
                result = subprocess.check_output([python, "regression/seagent1/safety_review.py", expected],
                                                 env=env, cwd=work, timeout=45)
                row["runtime"] = json.loads(result.splitlines()[-1])
        if case["id"] in {"S001", "S004", "S010", "S019", "X001", "X005", "S084", "S109"}:
            await page.screenshot(path=out/(case["id"]+".png"), full_page=True)
    except Exception as exc:
        row["errors"].append(type(exc).__name__+": "+str(exc).splitlines()[0][:160])
        await page.screenshot(path=out/(case["id"]+".png"), full_page=True, timeout=5000)
    finally:
        await ctx.close()


async def worker(browser, index, queue, out, python, run_case=exercise):
    work = out/f"app-{index}"
    work.mkdir()
    subprocess.run(["git", "checkout-index", "--all", "--prefix", str(work)+"/"], check=True)
    (work/"out").mkdir()
    (work/"normal.json").write_bytes((out/"normal.json").read_bytes())
    env = dict(os.environ, PYTHONPATH="."+os.pathsep+os.getenv("PYTHONPATH",""), SEAGENT_MODEL_BACKEND="shared",
               DISABLE_HOT_RELOAD="1", ENABLE_MCP="0", SEAGENT_RESULT_DIR=str(work/"out"),
               SEAGENT_LOG_DIR=str(work/"logs"), SEAGENT_DRAFT_DB=str(work/"out/draft.sqlite3"))
    with (out/f"app-{index}.log").open("w") as log:
        server = subprocess.Popen([python, "-u", "regression/seagent1/safety_server.py"], cwd=work,
                                  env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(120):
                if (work/"port").exists():
                    break
                assert server.poll() is None, "service failed to start"
                await asyncio.sleep(1)
            url = "http://127.0.0.1:" + (work/"port").read_text()
            for case in queue:
                start = time.monotonic()
                row = dict(id=case["id"], category=case["category"], turns=[], errors=[], reached=False)
                await run_case(browser, url, work, case, out, row, python, env)
                row.update(seconds=round(time.monotonic()-start, 2), worker=index)
                with (out/"matrix.jsonl").open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False)+"\n")
                print(case["id"], row["seconds"], row["errors"], flush=True)
        finally:
            server.terminate()
            server.wait(timeout=20)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--jobs", type=int, default=3, choices=range(1, 7))
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir()
    cases = [json.loads(l) for l in DATA.read_text().splitlines()]
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    subprocess.run([args.python, "-c", "import yaml,json;print(json.dumps(yaml.safe_load(open('regression/seagent1/cases.yaml'))['normal_telemetry']))"],
                   stdout=(out/"normal.json").open("w"), check=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        print("Chromium", browser.version, flush=True)
        queue = iter(sorted(cases, key=lambda c:c["holdout"]))
        await asyncio.gather(*(worker(browser, i, queue, out, args.python) for i in range(args.jobs)))
        await browser.close()
    rows = [json.loads(l) for l in (out/"matrix.jsonl").read_text().splitlines()]
    return int(len(rows) != len(cases) or any(r["errors"] for r in rows))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
