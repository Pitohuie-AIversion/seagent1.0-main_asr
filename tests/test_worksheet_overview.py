"""Read a long worksheet from the top of the rail and keep all slot states distinct."""
import json
import os
import re
import shutil
import subprocess
from html import unescape
from pathlib import Path


def test_complete_worksheet_from_top_of_sidebar(tmp_path):
    frontend = Path(__file__).resolve().parents[1] / "frontend"
    html = (frontend / "index.html").read_text()
    # Exercise the shipped worksheet markup and snapshot renderer without a running service.
    html = re.sub(r'<script\b[^>]*>.*?</script>', '', html, flags=re.S)
    html = html.replace("static/", frontend.as_uri() + "/")
    exercise = """
    const byId = id => document.getElementById(id);
    const slots = [
      {key:'water_depth', label:'水深', status:'valid', value:500},
      {key:'payload', label:'工具', status:'candidate', candidate_value:'激光标尺'},
      {key:'start_time', label:'开工时间', status:'missing'},
      {key:'wellhead_id', label:'井口', status:'conflict', value:'1号井口', candidate_value:'2号井口'}
    ];
    const data = {session_id:'test', ui_state:{task_type_key:'面板插入', slots}};
    byId('taskEmptyState').hidden = true;
    byId('taskDetails').hidden = false;
    const trigger = byId('openOverview'), dialog = byId('worksheetOverview');
    SEAgentTaskInsights.updateState(data, 'zh');
    const sidebar = byId('sidebar').getBoundingClientRect(), entry = trigger.getBoundingClientRect();
    const atTop = entry.height > 0 && entry.top >= sidebar.top && entry.bottom <= sidebar.bottom;
    trigger.focus();
    trigger.click();
    const values = [...dialog.querySelectorAll('dd')].map(el => el.textContent);
    const shown = dialog.open && dialog.querySelectorAll('dt').length === slots.length;
    slots[0].value = 520;
    SEAgentTaskInsights.updateState(data, 'en');
    const current = dialog.innerText.includes('520') && byId('closeOverview').textContent === 'Close';
    byId('closeOverview').click();
    const returned = !dialog.open && document.activeElement === trigger;
    trigger.click();
    SEAgentTaskInsights.reset();
    document.body.dataset.result = JSON.stringify({atTop, shown, current, returned,
      cleared:!dialog.open && trigger.hidden, values});
    """
    html = html.replace('</body>', f'<script src="{frontend.as_uri()}/js/task-insights.js"></script>'
                        f'<script>{exercise}</script></body>')
    page = tmp_path / "worksheet.html"
    page.write_text(html)
    chrome = os.getenv("CHROME_BIN") or shutil.which("google-chrome") or shutil.which("chromium")
    assert chrome, "Worksheet regression requires Chrome or Chromium (CHROME_BIN)."
    output = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu",
                             f"--user-data-dir={tmp_path / 'profile'}", "--window-size=1440,900",
                             "--dump-dom", page.as_uri()], capture_output=True, text=True,
                            check=True, timeout=30).stdout
    match = re.search(r'<body[^>]* data-result="([^"]+)"', output)
    assert match, "The worksheet did not finish rendering."
    result = json.loads(unescape(match[1]))
    values = result.pop("values")
    assert all(result.values()), result
    assert sorted(values) == sorted(["500", "待确认候选 · 候选值：激光标尺", "待补充",
                                      "存在冲突 · 原有值：1号井口 · 候选值：2号井口"])
