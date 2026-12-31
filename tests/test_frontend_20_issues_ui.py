"""Headless Firefox WebDriver E2E tests for frontend UI contracts (I05, I07, I09, I13, I18, I20)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

import pytest
from werkzeug.serving import make_server

from internal_beta import isolated_runtime
from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate
import web_backend


GECKODRIVER = shutil.which("geckodriver") or "/snap/bin/geckodriver"
FIREFOX = shutil.which("firefox") or "/usr/bin/firefox"
pytestmark = pytest.mark.skipif(
    not (Path(GECKODRIVER).exists() and Path(FIREFOX).exists()),
    reason="Headless Firefox UI E2E requires firefox and geckodriver.",
)


def _find_free_port(start: int = 18991, end: int = 18999) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"No free port available in {start}-{end}")


def _find_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _WebDriverClient:
    """Minimal W3C WebDriver HTTP client over urllib.request (zero extra pip deps)."""

    def __init__(self, driver_url: str, session_id: str) -> None:
        self.driver_url = driver_url.rstrip("/")
        self.session_id = session_id

    def _req(self, method: str, path: str, payload: dict | None = None, timeout: float = 20.0):
        url = f"{self.driver_url}/session/{self.session_id}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return body.get("value")

    def get(self, url: str) -> None:
        self._req("POST", "/url", {"url": url})

    def js(self, script: str, *args):
        return self._req("POST", "/execute/sync", {"script": script, "args": list(args)})

    def wait_js(self, script: str, *args, timeout: float = 15.0, interval: float = 0.1):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.js(script, *args)
            if last:
                return last
            time.sleep(interval)
        raise AssertionError(f"Timed out waiting for JS condition ({last!r}): {script}")

    def close(self) -> None:
        try:
            req = urllib.request.Request(f"{self.driver_url}/session/{self.session_id}", method="DELETE")
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass


@pytest.fixture()
def fx_env():
    """Start isolated web_backend on 18991-18999 + headless Firefox via geckodriver."""
    runtime_parent = Path(tempfile.mkdtemp(prefix="seagent1-ui-rt-", dir="/tmp"))
    fx_home = Path(tempfile.mkdtemp(prefix="seagent1-ui-fx-", dir="/tmp"))
    os.chmod(runtime_parent, 0o700)
    os.chmod(fx_home, 0o700)

    old_llm = web_backend._shared_llm
    old_kb = web_backend._shared_kb
    old_sessions = dict(web_backend._sessions_manager)
    old_resets = set(web_backend._reset_receipts)

    server = None
    server_thread = None
    driver_proc = None
    driver_client = None

    try:
        with isolated_runtime(runtime_parent / "beta"):
            kb = KnowledgeBase()
            kb.state_info.set_status("OBSROV-75-001", {
                "current_speed": 0.2,
                "is_online": True,
                "is_busy": False,
            })
            llm = ScriptedLLM(default_plan=make_plan("WRITE"), default_reply="ok")
            web_backend._sessions_manager.clear()
            web_backend._reset_receipts.clear()
            web_backend.init_manager(DialogueManager(llm=llm, kb=kb))

            app_port = _find_free_port(18991, 18999)
            server = make_server("127.0.0.1", app_port, web_backend.app, threaded=True)
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()

            drv_port = _find_ephemeral_port()
            drv_env = os.environ.copy()
            drv_env["HOME"] = str(fx_home)
            drv_env["TMPDIR"] = str(fx_home)
            driver_proc = subprocess.Popen(
                [GECKODRIVER, "--host", "127.0.0.1", "--port", str(drv_port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=drv_env,
                start_new_session=True,
            )
            driver_url = f"http://127.0.0.1:{drv_port}"
            for _ in range(60):
                try:
                    with urllib.request.urlopen(f"{driver_url}/status", timeout=1) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.1)
            else:
                raise RuntimeError("geckodriver did not become ready")

            caps = {
                "capabilities": {
                    "alwaysMatch": {
                        "browserName": "firefox",
                        "moz:firefoxOptions": {
                            "args": ["-headless"],
                        },
                    }
                }
            }
            req = urllib.request.Request(
                f"{driver_url}/session",
                data=json.dumps(caps).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as r:
                session_id = json.loads(r.read().decode("utf-8"))["value"]["sessionId"]
            driver_client = _WebDriverClient(driver_url, session_id)
            yield {
                "driver": driver_client,
                "base_url": f"http://127.0.0.1:{app_port}",
                "llm": llm,
                "kb": kb,
            }
    finally:
        if driver_client is not None:
            driver_client.close()
        if driver_proc is not None:
            try:
                os.killpg(driver_proc.pid, signal.SIGTERM)
                driver_proc.wait(timeout=4)
            except Exception:
                try:
                    os.killpg(driver_proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        web_backend._shared_llm = old_llm
        web_backend._shared_kb = old_kb
        web_backend._sessions_manager.clear()
        web_backend._sessions_manager.update(old_sessions)
        web_backend._reset_receipts.clear()
        web_backend._reset_receipts.update(old_resets)
        shutil.rmtree(runtime_parent, ignore_errors=True)
        shutil.rmtree(fx_home, ignore_errors=True)


def _send_via_composer(drv: _WebDriverClient, text: str) -> int:
    before = drv.js("return document.querySelectorAll('#messages .message.bot:not([data-message-kind=\"welcome\"])').length;")
    drv.js(
        """
        const inp = document.getElementById('messageInput');
        inp.value = arguments[0];
        inp.dispatchEvent(new Event('input', { bubbles: true }));
        document.getElementById('sendBtn').click();
        """,
        text,
    )
    drv.wait_js(
        """
        const bots = document.querySelectorAll('#messages .message.bot:not([data-message-kind="welcome"])');
        const st = document.getElementById('interactionStatus')?.textContent || '';
        return bots.length > arguments[0] && !st.includes('正在处理');
        """,
        before,
    )
    return before + 1


def test_i07_welcome_cards_details_and_example_click(fx_env):
    drv = fx_env["driver"]
    drv.get(fx_env["base_url"] + "/")
    drv.wait_js("return Boolean(document.querySelector('.message[data-message-kind=\"welcome\"] .welcome-layout'));")

    info = drv.js(
        """
        const qCard = document.querySelector('.capability-card.query');
        const tCard = document.querySelector('.capability-card.task');
        const details = document.querySelector('details.welcome-details');
        const initiallyOpen = details ? details.open : null;
        details.querySelector('summary').click();
        const afterOpen = details.open;
        details.querySelector('summary').click();
        const afterClose = details.open;

        qCard.querySelector('.example-button').click();
        const qVal = document.getElementById('messageInput').value;
        document.getElementById('messageInput').value = '';
        tCard.querySelector('.example-button').click();
        const tVal = document.getElementById('messageInput').value;
        return {
            qTitle: qCard?.querySelector('h3')?.textContent || '',
            tTitle: tCard?.querySelector('h3')?.textContent || '',
            initiallyOpen, afterOpen, afterClose, qVal, tVal
        };
        """
    )
    assert info["qTitle"] == "知识与状态查询"
    assert info["tTitle"] == "任务创建与准入"
    assert info["initiallyOpen"] is False
    assert info["afterOpen"] is True
    assert info["afterClose"] is False
    assert info["qVal"] == "金牛座一号机的最大作业水深是多少？"
    assert info["tVal"] == "创建一个海底管线巡检任务。"


def test_i05_markdown_rendering_and_clean_knowledge_qa(fx_env):
    drv = fx_env["driver"]
    llm = fx_env["llm"]
    drv.get(fx_env["base_url"] + "/")
    drv.wait_js("return Boolean(window.SEAgentMarkdown && document.getElementById('messageInput'));")

    llm.queue_plan(make_plan("READ", query_intent="ENVIRONMENT_QUERY"))
    llm.replies.append("**流花11-1油田**最大水深为 320 米。")
    _send_via_composer(drv, "流花11-1油田水深多少？")

    bot_text = drv.js(
        """
        const bots = document.querySelectorAll('#messages .message.bot:not([data-message-kind="welcome"]) .bubble');
        return bots[bots.length - 1].textContent;
        """
    )
    assert "**" not in bot_text
    assert "流花11-1" in bot_text

    # Verify frontend Markdown renderer formats bold/lists and strips dangerous HTML.
    rendered = drv.js(
        """
        const html = window.SEAgentMarkdown.render('**粗体测试**\\n- 项目一\\n- 项目二<script>window.__mdXss=1;</script>', 'bot');
        const box = document.createElement('div');
        box.innerHTML = html;
        return {
            html,
            strong: box.querySelector('strong')?.textContent || '',
            items: Array.from(box.querySelectorAll('li')).map(x => x.textContent),
            scripts: box.querySelectorAll('script').length,
            xssFlag: typeof window.__mdXss
        };
        """
    )
    assert rendered["strong"] == "粗体测试"
    assert len(rendered["items"]) == 2
    assert rendered["items"][0] == "项目一" and "项目二" in rendered["items"][1]
    assert "<script>" not in rendered["html"]
    assert rendered["scripts"] == 0
    assert rendered["xssFlag"] == "undefined"


def test_i09_i13_i18_i20_sidebar_payload_card_and_anomaly_e2e(fx_env):
    drv = fx_env["driver"]
    llm = fx_env["llm"]
    drv.get(fx_env["base_url"] + "/")
    drv.wait_js("return Boolean(document.getElementById('messageInput'));")

    # Step 1 (I09): create draft with OBSROV-75-001 (missing only payload)
    llm.queue_plan(make_plan("WRITE"))
    llm.queue_extraction(extraction_result(
        slot_candidate("cable_type", "海底油气管道", raw_key="管缆类型", raw_value="海底油气管道"),
        slot_candidate("water_depth", 300.0, raw_key="水深", raw_value="300米"),
        slot_candidate("equipment_unit_id", "OBSROV-75-001", raw_key="设备编号", raw_value="观察级75HP一号机"),
    ))
    _send_via_composer(
        drv,
        "创建一个管缆巡检任务，管缆类型海底油气管道，水深300米，"
        "起点东经115.2度北纬20.1度，终点东经115.25度北纬20.15度，"
        "现在开始，持续两小时，使用观察级75HP一号机。",
    )

    slot_views = drv.wait_js(
        """
        const eqClass = document.querySelector('#collectedFields [data-slot-key="equipment_class"]')?.textContent || '';
        const eqName = document.querySelector('#collectedFields [data-slot-key="equipment_name"]')?.textContent || '';
        const onboard = document.querySelector('#collectedFields [data-slot-key="onboard_payload"]')?.textContent || '';
        const panel = document.querySelector('#seagent-option-chips-bar .payload-selector-panel');
        return (eqClass && eqName && panel) ? { eqClass, eqName, onboard } : null;
        """
    )
    assert "观察级ROV" in slot_views["eqClass"] and "observation_rov" not in slot_views["eqClass"]
    assert "观察级深海机器人75HP-001" in slot_views["eqName"]
    assert "固有载荷" in slot_views["onboard"]

    # Step 2 (I18): onboard channel shows 云台摄像机 [常驻保留] and swapping 单目->双目 works via card
    perm_info = drv.js(
        """
        const perm = document.querySelector('.payload-exchange-container.readonly-channel');
        const badge = perm?.querySelector('.badge-permanent')?.textContent || '';
        const permText = perm?.textContent || '';
        const btn = Array.from(document.querySelectorAll('.payload-option-btn'))
            .find(b => b.textContent.trim() === '双目水下成像系统');
        if (!btn) return null;
        btn.click();
        const replacedSlot = document.querySelector('.payload-exchange-slot.onboard.is-replaced');
        const repBadge = replacedSlot?.querySelector('.badge-replaced')?.textContent || '';
        return { badge, permText, hasReplaced: Boolean(replacedSlot), repBadge };
        """
    )
    assert perm_info is not None
    assert "[常驻保留]" in perm_info["badge"]
    assert "云台摄像机" in perm_info["permText"]
    assert perm_info["hasReplaced"] is True
    assert "[将被覆盖]" in perm_info["repBadge"]

    before_cnt = drv.js("return document.querySelectorAll('#messages .message.bot:not([data-message-kind=\"welcome\"])').length;")
    llm.queue_plan(make_plan("WRITE"))
    drv.js("document.querySelector('.payload-selector-confirm').click();")
    drv.wait_js(
        """
        const bots = document.querySelectorAll('#messages .message.bot:not([data-message-kind="welcome"])');
        const st = document.getElementById('interactionStatus')?.textContent || '';
        const pub = document.getElementById('publishTaskBtn');
        return bots.length > arguments[0] && !st.includes('正在处理') && pub && !pub.disabled;
        """,
        before_cnt,
    )
    post_swap = drv.js(
        """
        return {
            payload: document.querySelector('#collectedFields [data-slot-key="payload"]')?.textContent || '',
            onboard: document.querySelector('#collectedFields [data-slot-key="onboard_payload"]')?.textContent || '',
            phase: document.getElementById('worksheetState')?.getAttribute('data-phase') || ''
        };
        """
    )
    assert "双目水下成像系统" in post_swap["payload"]
    assert "双目水下成像系统" in post_swap["onboard"]
    assert post_swap["phase"] == "confirming"

    # Step 3 (I20): reopen payload card while payload is valid, then clear via explicit secondary button
    llm.queue_plan(make_plan("WRITE"))
    _send_via_composer(drv, "修改载荷，我想重新选择。")
    reopened = drv.wait_js(
        """
        const panel = document.querySelector('#seagent-option-chips-bar .payload-selector-panel');
        if (!panel) return null;
        const selectedBtn = Array.from(panel.querySelectorAll('.payload-option-btn.selected'))
            .find(b => b.textContent.includes('双目水下成像系统'));
        const clearBtn = Array.from(panel.querySelectorAll('button'))
            .find(b => b.textContent.includes('清空携带工具'));
        return (selectedBtn && clearBtn) ? { selected: selectedBtn.textContent, clearText: clearBtn.textContent } : null;
        """
    )
    assert "双目水下成像系统" in reopened["selected"]
    assert "清空携带工具" in reopened["clearText"]

    before_cnt = drv.js("return document.querySelectorAll('#messages .message.bot:not([data-message-kind=\"welcome\"])').length;")
    llm.queue_plan(make_plan("WRITE"))
    drv.js(
        """
        const panel = document.querySelector('#seagent-option-chips-bar .payload-selector-panel');
        const clearBtn = Array.from(panel.querySelectorAll('button')).find(b => b.textContent.includes('清空携带工具'));
        clearBtn.click();
        """
    )
    drv.wait_js(
        """
        const bots = document.querySelectorAll('#messages .message.bot:not([data-message-kind="welcome"])');
        const st = document.getElementById('interactionStatus')?.textContent || '';
        return bots.length > arguments[0] && !st.includes('正在处理') &&
               document.getElementById('worksheetState')?.getAttribute('data-phase') === 'collecting';
        """,
        before_cnt,
    )
    after_clear = drv.js(
        """
        return {
            publishDisabled: document.getElementById('publishTaskBtn').disabled,
            missingText: document.getElementById('missingFields')?.textContent || ''
        };
        """
    )
    assert after_clear["publishDisabled"] is True
    assert "载荷" in after_clear["missingText"] or "携带工具" in after_clear["missingText"]

    # Re-add optional payload so we return to confirming before testing I13 anomaly pause
    llm.queue_plan(make_plan("WRITE"))
    _send_via_composer(drv, "携带双目水下成像系统。")
    drv.wait_js("return document.getElementById('publishTaskBtn')?.disabled === false;")

    # Step 4 (I13): field anomaly warning pauses publication & renders safely in #constraintsCard
    llm.queue_plan(make_plan("WRITE"))
    _send_via_composer(drv, "现场报告水流速度过大，请复核准入。")
    anom_ui = drv.wait_js(
        """
        const card = document.getElementById('constraintsCard');
        const pub = document.getElementById('publishTaskBtn');
        if (!card || card.hidden || !pub || !pub.disabled) return null;
        return {
            text: card.textContent || '',
            unsafeNodes: card.querySelectorAll('script, img, iframe').length,
            publishDisabled: pub.disabled
        };
        """
    )
    assert anom_ui["publishDisabled"] is True
    assert anom_ui["unsafeNodes"] == 0
    assert any(tok in anom_ui["text"] for tok in ("水流", "现场", "异常", "暂挂"))

    # Verify XSS escaping when field_anomaly_report carries HTML tags
    xss_check = drv.js(
        """
        const sid = localStorage.getItem('seagent_session_id');
        if (!sid) return { skipped: true };
        const xhr = new XMLHttpRequest();
        xhr.open('GET', '/api/session/state?session_id=' + encodeURIComponent(sid), false);
        xhr.send(null);
        const fake = JSON.parse(xhr.responseText);
        if (!fake.ui_state) return { skipped: true };
        fake.ui_state.constraint_state = fake.ui_state.constraint_state || {};
        fake.ui_state.constraint_state.field_anomaly_report = {
            active: true,
            findings: ['<img src=x onerror="window.__i13Xss=1">'],
            summary: '测试<script>window.__i13Xss=1</script>异常'
        };
        if (typeof window.updateSidebar === 'function') window.updateSidebar(fake, 'snapshot');
        const card = document.getElementById('constraintsCard');
        return {
            skipped: false,
            unsafeNodes: card.querySelectorAll('script, img, iframe').length,
            xss: typeof window.__i13Xss
        };
        """
    )
    if not xss_check.get("skipped"):
        assert xss_check["unsafeNodes"] == 0
        assert xss_check["xss"] == "undefined"

    # Clear anomaly via natural-language confirmation
    llm.queue_plan(make_plan("WRITE"))
    _send_via_composer(drv, "已核实以实时遥测为准")
    drv.wait_js(
        """
        const pub = document.getElementById('publishTaskBtn');
        return pub && pub.disabled === false;
        """
    )


def test_subsea_taxonomy_ui_gripper_hold_vs_slot_replace(fx_env):
    """Verify [夹爪持握] vs [将被覆盖] vs [常驻保留] are driven by backend payload_metadata."""
    drv = fx_env["driver"]
    llm = fx_env["llm"]
    drv.get(fx_env["base_url"] + "/")
    drv.wait_js("return document.getElementById('messageInput') !== null;")

    llm.queue_plan(make_plan("WRITE"))
    _send_via_composer(
        drv,
        "创建一个采油树控制面板插入任务，水深800米，油田名称陵水17-2，油田经纬度(17.52,110.15)，井口编号B07，"
        "立式采油树，现在开始，持续三小时，使用通用工作级深海机器人250HP，具体机器人编号WROV-250-001。",
    )
    drv.wait_js("return document.querySelector('#seagent-option-chips-bar .payload-selector-panel') !== null;")

    result = drv.js(
        """
        const cards = Array.from(document.querySelectorAll('.payload-section-card'));
        const byTitle = (kw) => cards.find(c => (c.querySelector('.payload-section-title')?.textContent || '').includes(kw));
        const clickOpt = (card, name) => {
            const btn = Array.from(card.querySelectorAll('.payload-option-btn'))
                .find(b => b.textContent.replace(/^✓\\s*/, '').trim() === name);
            if (!btn) return false;
            btn.click();
            return true;
        };
        const slotState = (card) => {
            const onboard = card.querySelector('.payload-exchange-container:not(.readonly-channel) .payload-exchange-slot.onboard');
            const badge = onboard?.querySelector('.payload-slot-tag span:last-child');
            const target = card.querySelector('.payload-exchange-slot.target .payload-slot-value');
            const perm = card.querySelector('.payload-exchange-container.readonly-channel');
            return {
                isReplaced: Boolean(onboard && onboard.classList.contains('is-replaced')),
                badgeClass: badge?.className || '',
                badgeText: badge?.textContent || '',
                onboardText: onboard?.querySelector('.payload-slot-value')?.textContent || '',
                targetText: target?.textContent || '',
                permBadge: perm?.querySelector('.badge-permanent')?.textContent || '',
                permText: perm?.textContent || '',
            };
        };

        const armCard = byTitle('机械臂');
        const eeCard = byTitle('末端执行器');
        const visCard = byTitle('视觉传感器');
        if (!armCard || !eeCard || !visCard) return { error: 'missing section cards', titles: cards.map(c => c.querySelector('.payload-section-title')?.textContent) };

        // 1. T-handle multi-select holds both tools inside wrist gripper ([夹爪持握], NOT .is-replaced)
        const cTorque = clickOpt(eeCard, '阀门扭矩工具');
        const cBrush = clickOpt(eeCard, '旋转清洗刷');
        const eeHeld = slotState(eeCard);

        // 2. Arm slot swap replaces 多功能液压机械臂 ([将被覆盖]) while 250HP 五功能重型抓持机械臂 stays [常驻保留]
        const cArm = clickOpt(armCard, '电液机械臂');
        const armSwap = slotState(armCard);

        // 3. Visual addon 激光标尺 must NOT overwrite 单目水下成像系统, whereas 双目水下成像系统 MUST
        const cLaser = clickOpt(visCard, '激光标尺');
        const visLaserOnly = slotState(visCard);
        const cStereo = clickOpt(visCard, '双目水下成像系统');
        const visStereo = slotState(visCard);

        // 4. Inspect backend /api/session/state payload_metadata
        const sid = localStorage.getItem('seagent_session_id');
        let meta = null;
        if (sid) {
            const xhr = new XMLHttpRequest();
            xhr.open('GET', '/api/session/state?session_id=' + encodeURIComponent(sid), false);
            xhr.send(null);
            const data = JSON.parse(xhr.responseText);
            const pSlot = (data.ui_state?.slots || []).find(s => s.key === 'payload');
            meta = pSlot?.payload_metadata || null;
        }
        return { cTorque, cBrush, eeHeld, cArm, armSwap, cLaser, visLaserOnly, cStereo, visStereo, meta };
        """
    )
    assert "error" not in result, result
    assert result["cTorque"] is True and result["cBrush"] is True
    assert result["eeHeld"]["isReplaced"] is False
    assert result["eeHeld"]["badgeClass"] == "badge-holding"
    assert "[夹爪持握]" in result["eeHeld"]["badgeText"]
    assert "机械臂末端夹爪 / 夹具" in result["eeHeld"]["onboardText"]
    assert "阀门扭矩工具" in result["eeHeld"]["targetText"] and "旋转清洗刷" in result["eeHeld"]["targetText"]

    assert result["cArm"] is True
    assert result["armSwap"]["isReplaced"] is True
    assert result["armSwap"]["badgeClass"] == "badge-replaced"
    assert "[将被覆盖]" in result["armSwap"]["badgeText"]
    assert "多功能液压机械臂" in result["armSwap"]["onboardText"]
    assert "[常驻保留]" in result["armSwap"]["permBadge"]
    assert "五功能重型抓持机械臂" in result["armSwap"]["permText"]

    assert result["cLaser"] is True
    assert result["visLaserOnly"]["isReplaced"] is False
    assert "[将被覆盖]" not in result["visLaserOnly"]["badgeText"]
    assert result["cStereo"] is True
    assert result["visStereo"]["isReplaced"] is True
    assert "[将被覆盖]" in result["visStereo"]["badgeText"]
    assert "激光标尺" in result["visStereo"]["targetText"]
    assert "[常驻保留]" in result["visStereo"]["permBadge"]
    assert "云台摄像机" in result["visStereo"]["permText"]

    assert result["meta"] is not None
    assert result["meta"]["阀门扭矩工具"]["deployment_method"] == "manipulator_t_handle"
    assert result["meta"]["阀门扭矩工具"]["held_by_gripper"] is True
    assert result["meta"]["双目水下成像系统"]["mount_mode"] == "slot_replacement"
    assert result["meta"]["激光标尺"]["mount_mode"] == "addon"
