/* Keep trial status and authorizations outside the workbench draft. */
const mount = location.pathname.match(/^\/trial\/[0-9a-f]{16}\/proxy\/\d+(?=\/)/)?.[0];

export function reportUsage(event) {
  if (!mount) return;
  return fetch(`${mount}/_trial/usage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ event }),
    keepalive: true,
  }).catch(() => {});
}

export function beijingTime(value) {
  const local = typeof value === "string" && /^\d{4}-\d{2}-\d{2}T[\d:.]+$/.test(value);
  return new Date(local ? value + "+08:00" : value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}

const exitTrial = () => location.replace("/");
let status;
let expired = false;
let scheduleNote;
let latestStart;
let serverNow;
let plannedStart;
let language;

export function showPlannedStart(value, lang) {
  plannedStart = Date.parse(value);
  language = lang;
  renderScheduleNote();
}

function renderScheduleNote() {
  if (!scheduleNote) return;
  const late = plannedStart > serverNow && plannedStart > latestStart;
  scheduleNote.hidden = !late;
  if (!late) return;
  const limit = beijingTime(latestStart);
  const message = language === "en"
    ? `For execution review, schedule the start by ${limit} Beijing time or ask to extend the trial.`
    : `为本场到点复检预留时间，请把开工时间改到北京时间 ${limit} 或之前，或请管理员延长试用。`;
  if (scheduleNote.textContent !== message) scheduleNote.textContent = message;
}

async function checkTrial() {
  try {
    const response = await fetch(`${mount}/_trial/status`, {
      cache: "no-store", signal: AbortSignal.timeout(4500),
    });
    if (response.status === 403 || response.status === 410) {
      const data = await response.json();
      const dialog = document.getElementById("trialFeedbackDialog");
      const draftInProgress = dialog?.open && !document.getElementById("feedbackForm")?.hidden;
      const receiptVisible = dialog?.open && !document.getElementById("feedbackReceipt")?.hidden;
      if (!data.feedback_until || (!draftInProgress && !receiptVisible)) {
        document.dispatchEvent(new Event("seagent:trial-ended"));
        exitTrial();
        return;
      }
      if (!expired) {
        expired = true;
        document.querySelector("main").inert = true;
        document.querySelector("header").inert = true;
        document.dispatchEvent(new Event("seagent:trial-ended"));
        const note = document.createElement("p");
        note.setAttribute("role", "status");
        note.textContent = `试用已结束。请在北京时间 ${beijingTime(data.feedback_until)} 前提交本条反馈。`;
        dialog.querySelector("header").after(note);
        dialog.addEventListener("close", exitTrial, { once: true });
      }
    } else if (response.ok) {
      const data = await response.json();
      latestStart = Date.parse(data.latest_start_at);
      serverNow = Date.parse(data.server_now);
      renderScheduleNote();
      const remaining = Date.parse(data.ends_at) - serverNow;
      const ending = remaining < 5 * 60 * 1000 ? " · 试用即将结束，请及时提交反馈" : "";
      const label = `模拟 ROS · 北京时间 ${beijingTime(data.ends_at)} 截止${ending}`;
      if (status.textContent !== label) status.textContent = label;
    } else {
      status.textContent = "试用服务暂时不可用，正在重试。";
    }
  } catch {
    status.textContent = "试用连接暂时中断，正在重试。";
  }
  setTimeout(checkTrial, 5000);
}

if (mount) {
  const monitor = location.pathname.endsWith("/dashboard");
  const bar = document.createElement("div");
  bar.className = "trial-session-bar";
  status = document.createElement("span");
  status.setAttribute("role", "status");
  status.textContent = "模拟 ROS · 正在读取试用时限";
  bar.append(status);
  if (!monitor) {
    scheduleNote = document.createElement("span");
    scheduleNote.id = "trialScheduleNote";
    scheduleNote.hidden = true;
    scheduleNote.setAttribute("role", "status");
    bar.append(scheduleNote);
  }
  document.querySelector("main").before(bar);

  const style = document.createElement("link");
  style.rel = "stylesheet";
  style.href = new URL("../css/trial-session.css", import.meta.url).href;
  document.head.append(style);

  reportUsage(monitor ? "monitor_open" : "workspace_open");
  checkTrial();
  import("./trial-feedback.js").then(({ installFeedback }) => installFeedback(mount));
  import("./trial-plans.js").then(({ installTrialPlans }) => installTrialPlans(mount, monitor, bar));
}
