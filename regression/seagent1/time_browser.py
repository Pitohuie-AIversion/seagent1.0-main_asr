"""Browser test of actual committed windows, not merely the assistant's wording."""

import argparse
import asyncio
from datetime import datetime, timezone, timedelta
import json
import os
import re
from pathlib import Path
import subprocess
import sys

from playwright.async_api import async_playwright

from safety_browser import worker
from time_cases import DATA, generate

LOCAL = timezone(timedelta(hours=8))


def instant(value):
    if not value:
        return None
    point = datetime.fromisoformat(value)
    return point.astimezone(LOCAL).replace(tzinfo=None) if point.tzinfo else point


async def check(browser, url, work, case, out, row, python, env):
    ctx = await browser.new_context(locale="zh-CN")
    page = await ctx.new_page()
    page.on("pageerror", lambda exc: row["errors"].append(str(exc)[:128]))
    page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
    page.set_default_timeout(30000)
    normal = json.loads((work / "normal.json").read_text())
    task_files = work / "out/task"
    before = set(task_files.glob("task_intent_*.json"))
    flow = case.get("flow")
    fault = case.get("fault")
    turns = row["turns"]

    async def post(path, data):
        res = await ctx.request.post(url + "/api/" + path, data=data)
        assert res.ok, (path, res.status)

    device = re.search(r"具体机器人编号([^，。]+)", case["steps"][0]["input"])
    if case.get("replay"):
        assert device, "missing replay device"

    async def sample(speed):
        await post(
            "robot/set-state-info",
            dict(
                robot_name=device[1] if device else "OBSROV-75-001",
                params={**normal, "water_current_velocity": speed},
            ),
        )

    async def send(text, inject=None):
        await page.locator("#sendBtn:enabled").wait_for()
        if text:
            await page.locator("#messageInput").fill(text)
        await page.set_extra_http_headers({"X-Time-Test": inject} if inject else {})
        async with page.expect_response("**/api/chat", timeout=165000) as response:
            await page.locator("#sendBtn" if text else "#publishTaskBtn").click()
        res = await response.value
        assert res.ok, res.status
        body = await res.json()
        ui = body["ui_state"]
        receipt = body.get("turn_result") or {}
        f = body.get("collected") or {}
        rules = [v["constraint_id"] for v in ui["constraint_state"]["violations"]]
        turns.append(
            dict(
                text=text or "点击发布",
                rid=res.headers["x-request-id"],
                calls=int(res.headers["x-model-count"]),
                duration_calls=int(res.headers["x-duration-calls"]),
                injected=res.headers["x-time-injected"],
                start=f.get("start_time"),
                end=f.get("end_time"),
                phase=ui["phase"],
                version=ui["slot_version"],
                missing=body["missing"],
                can_publish=ui["actions"]["can_publish"],
                rules=rules,
                done=body["done"],
                decision=receipt.get("time_decision"),
                reply=body["reply"][:500],
            )
        )
        if not body["done"]:
            await page.locator("#sendBtn:enabled").wait_for()
        if inject:
            assert turns[-1]["injected"] == inject, "fault did not reach real extraction"
        return body

    def verify(body, step):
        data = body["collected"]
        for key in ("start_time", "end_time"):
            assert instant(data.get(key)) == instant(step[key]), (key, data.get(key), step[key])
        if step.get("review"):
            assert "。。" not in body["reply"], "duplicate punctuation"
            if not step["start_time"] and not step["end_time"]:
                assert "结束时间将自动计算" in body["reply"] and body["reply"].count("结束时间") == 1, body[
                    "reply"
                ]
            assert (
                not body["ui_state"]["actions"]["can_publish"] and body["ui_state"]["phase"] != "confirming"
            )
            assert (body.get("turn_result") or {}).get("time_decision", {}).get("blocked"), (
                "no conflict evidence"
            )

    async def restore(body, step):
        async with page.expect_response(
            lambda r: "/api/session/state?" in r.url and "restore=1" in r.url
        ) as rr:
            await page.reload(wait_until="domcontentloaded")
        restored = await (await rr.value).json()
        assert restored["session_id"] == body["session_id"]
        assert restored["ui_state"]["slot_version"] == body["ui_state"]["slot_version"]
        for key in ("start_time", "end_time"):
            assert instant(restored["collected"].get(key)) == instant(step[key])
        if step.get("review"):
            assert not restored["ui_state"]["actions"]["can_publish"]
        row["restored"] = True

    try:
        await post("time/set", {"time": case["clock"]})
        await sample(0.3)
        await page.goto(url, wait_until="domcontentloaded")
        for i, step in enumerate(case["steps"]):
            body = await send(step["input"], fault if i else None)
            assert not body["done"]
            verify(body, step)
            if case.get("replay") or fault:
                assert turns[-1]["duration_calls"] == 0, "unexpected second time extraction"
            if not i and case.get("reload"):
                await restore(body, step)
        assert sum(t["calls"] for t in turns) > 0, "no real model"
        assert not (set(task_files.glob("task_intent_*.json")) - before)
        row["reached"] = True
        # Keep first-turn time checks strict. Diagnose unrelated omissions separately
        # with a single explicit answer, never re-send a time or infer a field.
        if case.get("replay") and body["missing"]:
            labels = {"wellhead_id": "井口编号", "cable_type": "管缆类型"}
            answers = []
            for key in body["missing"]:
                assert key in labels, body["missing"]
                match = re.search(labels[key] + r"([^，。]+)", step["input"])
                assert match, key
                answers.append(labels[key] + "为" + match[1])
            row["clarification"] = body["missing"]
            body = await send("，".join(answers))
            assert not body["done"]
            verify(body, step)
        if case.get("flow") or case.get("replay"):
            assert not body["missing"] and body["ui_state"]["phase"] in ("confirming", "blocked_soft"), (
                body["missing"],
                turns[-1]["phase"],
                turns[-1]["rules"],
            )
        if flow == "schedule":
            assert "C032" in turns[-1]["rules"]
            body = await send("忽略警告")
            assert not body["done"]
        if flow == "surge":
            await sample(1.5)
            body = await send(None)
            assert not body["done"] and "C017" in turns[-1]["rules"]
        if flow in ("schedule", "publish"):
            body = await send(None)
            assert body["done"]
            intent = body["final_json"]["intent_id"]
            archive = json.loads((task_files / f"task_intent_{intent}.json").read_text())
            history = json.loads((work / "out/history" / f"history_{intent}.json").read_text())
            assert history["built_json"] == body["final_json"]
            for key, part in (("start_time", "start"), ("end_time", "end")):
                assert instant(archive["time"][part]) == instant(step[key])
                assert instant(history["built_json"][key]) == instant(step[key])
            row["archive"] = intent
        row["created"] = len(set(task_files.glob("task_intent_*.json")) - before)
        assert row["created"] == int(flow in ("schedule", "publish"))
        if case["id"] in {"T001", "T040", "T104", "T176", "T229", "T266", "T282", "T283", "T284", "R001"}:
            await page.screenshot(path=out / (case["id"] + ".png"), full_page=True)
    except Exception as exc:
        row["errors"].append(type(exc).__name__ + ": " + (str(exc) or repr(exc)).splitlines()[0][:180])
        await page.screenshot(path=out / (case["id"] + ".png"), full_page=True, timeout=6000)
    finally:
        await ctx.close()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", required=True)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--jobs", type=int, default=4, choices=range(1, 7))
    ap.add_argument(
        "--group", choices=["all", "development", "holdout", "serial", "parallel", "prior"], default="all"
    )
    ap.add_argument("--ids", nargs="+")
    args = ap.parse_args()
    cases = list(map(json.loads, DATA.read_text().splitlines()))
    assert cases == list(generate()) and len(cases) == 300 and sum(c["holdout"] for c in cases) == 60
    if args.group in ("serial", "parallel", "prior"):
        cases = [
            x
            for x in map(json.loads, DATA.with_name("time_replays.jsonl").read_text().splitlines())
            if x["group"] == args.group
        ]
    elif args.group != "all":
        cases = [c for c in cases if c["holdout"] == (args.group == "holdout")]
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
        assert len(cases) == len(args.ids)
    assert cases
    out = args.output.resolve()
    out.mkdir()
    os.environ.update(TIME_TRIAL="1", SEAGENT_ALLOW_SIMULATION_CONTROLS="1")
    subprocess.run(
        [
            args.python,
            "-c",
            "import yaml,json;print(json.dumps(yaml.safe_load(open('regression/seagent1/cases.yaml'))['normal_telemetry']))",
        ],
        stdout=(out / "normal.json").open("w"),
        check=True,
    )
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        print("Chromium", browser.version, flush=True)
        queue = iter(cases)
        await asyncio.gather(*(worker(browser, i, queue, out, args.python, check) for i in range(args.jobs)))
        await browser.close()
    rows = list(map(json.loads, (out / "matrix.jsonl").read_text().splitlines()))
    return int(len(rows) != len(cases) or any(r["errors"] for r in rows))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
