import { beijingTime } from "./trial-session.js";

const orderStates = {
  SCHEDULED: "已排期，等待到点", DEFERRED: "已到点，待复检", SENT: "已模拟下发，等待回执",
  CONFIRMED: "已收到模拟回执", BLOCKED: "执行条件未满足", UNKNOWN: "下发结果待核对",
  PENDING: "待下发", UNTRACKED: "缺少可核对的归档",
};

function makePanel() {
  const panel = document.createElement("section");
  panel.id = "trialPlans";
  panel.className = "trial-plans";
  panel.innerHTML = `
    <h2>计划工单</h2>
    <p id="trialPlanFeedStatus" role="status">正在检查待复检工单…</p>
    <ul id="trialPlanFeed"></ul>
    <div id="trialPlanSelected" hidden>
      <h3 id="trialPlanTitle"></h3>
      <p id="trialPlanStatus" role="status"></p>
      <dl id="trialPlanSummary"></dl>
      <ul id="trialPlanFindings"></ul>
      <div class="trial-plan-actions">
        <button type="button" class="btn" id="trialPlanReview">执行复检</button>
        <button type="button" class="btn" id="trialPlanAcknowledge" hidden>确认本次软告警</button>
        <button type="button" class="btn primary" id="trialPlanDispatch">确认模拟下发</button>
        <button type="button" class="btn" id="trialPlanRefresh">刷新工单</button>
      </div>
    </div>`;
  document.querySelector("main").prepend(panel);
  return panel;
}

export function installTrialPlans(mount, monitor, bar) {
  let ended = false;
  let busy = false;
  let selectedId = null;
  let archive = null;
  let reviewed = false;
  let risk = null;
  let reviewFingerprint = null;
  let revision = 0;
  let panel;
  const badge = document.createElement("a");
  badge.href = `${mount}/dashboard#trialPlans`;
  badge.hidden = true;
  bar.append(badge);

  const find = id => panel?.querySelector(`#${id}`);
  if (monitor) {
    panel = makePanel();
    document.getElementById("gatewayButton").style.display = "none";
    document.querySelector("#rosIntegration > details").style.display = "none";
  }

  async function request(path, body = null) {
    const options = { cache: "no-store", signal: AbortSignal.timeout(body ? 20000 : 5000) };
    if (body) Object.assign(options, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const response = await fetch(mount + path, options);
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.msg || "暂时无法获取工单结果。");
      error.review = data.ros2_dispatch?.review;
      throw error;
    }
    return data;
  }

  function syncActions() {
    if (!monitor) return;
    const due = archive?.dispatch_state === "DEFERRED" && !archive.execution_control && !archive.unavailable;
    find("trialPlanReview").disabled = ended || busy || !due || !archive?.confirmation_token;
    find("trialPlanAcknowledge").hidden = !risk;
    find("trialPlanAcknowledge").disabled = ended || busy;
    find("trialPlanDispatch").disabled = ended || busy || !due || !reviewed || Boolean(risk);
    find("trialPlanRefresh").disabled = ended || busy;
  }

  function displayArchive() {
    const state = archive.dispatch_state;
    find("trialPlanStatus").textContent =
      archive.dispatch_reason || (archive.execution_control ? "执行已暂停或取消，请核对工单。" : null) ||
      `${orderStates[state] || state}${archive.scheduled_for ? ` · 北京时间 ${beijingTime(archive.scheduled_for)}` : ""}`;
    const summary = archive.summary || {};
    const details = summary.task?.details || {};
    const coordinate = point => Number.isFinite(point?.latitude) && Number.isFinite(point?.longitude)
      ? `${point.latitude}, ${point.longitude}` : null;
    const rows = [
      ["任务编号", summary.task_id],
      ["任务类型", summary.task?.type],
      ["设备", summary.equipment?.unit_id || summary.equipment?.robot_type],
      ["载荷", Array.isArray(summary.equipment?.payload) ? summary.equipment.payload.join("、") : null],
      ["油田", summary.location?.oilfield],
      ["井口", details.wellhead_id],
      ["目标坐标", coordinate(details.target)],
      ["起点坐标", coordinate(details.start_point)],
      ["终点坐标", coordinate(details.end_point)],
      ["水深", summary.location?.water_depth_m == null ? null : `${summary.location.water_depth_m} 米`],
      ["计划开始（北京时间）", summary.time?.start && beijingTime(summary.time.start)],
      ["计划结束（北京时间）", summary.time?.end && beijingTime(summary.time.end)],
    ];
    find("trialPlanSummary").replaceChildren(...rows.flatMap(([label, value]) => {
      if (value == null || value === "") return [];
      const key = document.createElement("dt");
      const description = document.createElement("dd");
      key.textContent = label;
      description.textContent = value;
      return [key, description];
    }));
  }

  function showFindings(review) {
    find("trialPlanFindings").replaceChildren(...(review?.violations || []).map(item => {
      const li = document.createElement("li");
      li.textContent = item.message || item.constraint_id || "";
      return li;
    }));
  }

  async function selectOrder(id) {
    if (!/^TI[0-9]+$/.test(id) || ended || busy) return;
    revision++;
    reviewFingerprint = null;
    selectedId = id;
    archive = null;
    reviewed = false;
    risk = null;
    busy = true;
    find("trialPlanSelected").hidden = false;
    find("trialPlanTitle").textContent = `工单 ${id}`;
    find("trialPlanStatus").textContent = "正在读取工单…";
    find("trialPlanSummary").replaceChildren();
    showFindings();
    syncActions();
    try {
      archive = await request(`/api/mcp/dispatch?${new URLSearchParams({ intent_id: id })}`);
      displayArchive();
    } catch (error) {
      find("trialPlanStatus").textContent = error.message;
    } finally {
      busy = false;
      syncActions();
    }
  }

  async function submit(operation) {
    if (ended || busy || !archive?.confirmation_token) return;
    revision++;
    reviewFingerprint = null;
    const id = selectedId;
    const payload = { intent_id: id, expected_confirmation_token: archive.confirmation_token };
    if (operation === "acknowledge") payload.acknowledge_risk_token = risk;
    busy = true;
    reviewed = false;
    syncActions();
    try {
      if (operation === "dispatch") {
        await request("/api/mcp/dispatch", payload);
        archive = await request(`/api/mcp/dispatch?${new URLSearchParams({ intent_id: id })}`);
        displayArchive();
        return;
      }
      const result = await request("/api/mcp/execution-review", payload);
      reviewFingerprint = result.review_fingerprint;
      risk = result.acknowledged ? null : result.risk_token || null;
      reviewed = !risk;
      showFindings(result.review);
      find("trialPlanStatus").textContent = risk ? "复检发现软告警，请查看并确认。" : "复检通过，可确认模拟下发。";
    } catch (error) {
      showFindings(error.review);
      if (operation === "dispatch") {
        archive = null;
        find("trialPlanStatus").textContent = `${error.message} 请刷新工单结果，再判断是否需要重试。`;
      } else {
        risk = null;
        find("trialPlanStatus").textContent = error.message;
      }
    } finally {
      busy = false;
      syncActions();
    }
  }

  async function refreshSelected() {
    if (busy || !["SCHEDULED", "DEFERRED", "SENT"].includes(archive?.dispatch_state)) return;
    const version = revision;
    const query = new URLSearchParams({ intent_id: selectedId });
    if (reviewFingerprint) query.set("check_review", "1");
    let update;
    try {
      update = await request(`/api/mcp/dispatch?${query}`);
    } catch (error) {
      if (version !== revision || ended) return;
      reviewed = false;
      risk = reviewFingerprint = null;
      archive = { ...archive, unavailable: true };
      showFindings();
      find("trialPlanStatus").textContent = "工单状态暂时无法核对，正在重试。";
      syncActions();
      return;
    }
    if (version !== revision || ended || busy) return;
    const evidenceChanged = reviewFingerprint && update.review_fingerprint !== reviewFingerprint;
    const changed = archive.unavailable || update.dispatch_state !== archive.dispatch_state ||
      update.execution_control !== archive.execution_control ||
      update.confirmation_token !== archive.confirmation_token || evidenceChanged;
    archive = update;
    if (changed) {
      reviewed = false;
      risk = reviewFingerprint = null;
      showFindings();
      displayArchive();
      if (evidenceChanged && update.dispatch_state === "DEFERRED" && !update.execution_control) {
        find("trialPlanStatus").textContent = update.dispatch_reason || "复检依据已变化，请重新复检。";
      }
      syncActions();
    }
  }

  let workspaceRefresh = null;
  function refreshWorkspace() {
    if (ended || monitor || !window.SEAgentWorkspace) return;
    if (!workspaceRefresh) {
      workspaceRefresh = window.SEAgentWorkspace.refreshDispatch(async id => {
        const query = new URLSearchParams({ intent_id: id, view: "workspace" });
        try {
          const result = await request(`/api/mcp/dispatch?${query}`);
          return ended ? null : result;
        } catch (error) {
          if (ended) return null;
          throw error;
        }
      }).finally(() => { workspaceRefresh = null; });
    }
    return workspaceRefresh;
  }

  if (!monitor) {
    window.addEventListener("focus", refreshWorkspace);
    window.addEventListener("pageshow", refreshWorkspace);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshWorkspace();
    });
  }

  async function poll() {
    if (ended) return;
    const selection = monitor ? refreshSelected() : refreshWorkspace();
    try {
      const data = await request("/api/mcp/execution-review-events");
      const events = data.events || [];
      badge.hidden = events.length === 0;
      badge.textContent = `待复检工单 ${events.length}`;
      if (monitor) {
        find("trialPlanFeedStatus").textContent = events.length ? "以下工单已到计划时间" : "暂无待复检工单。";
        find("trialPlanFeed").replaceChildren(...events.map(event => {
          const li = document.createElement("li");
          const link = document.createElement("a");
          link.href = `${mount}/dashboard?${new URLSearchParams({ intent_id: event.intent_id })}#trialPlans`;
          link.textContent = `${event.intent_id} · 北京时间 ${beijingTime(event.scheduled_for)}`;
          link.addEventListener("click", click => {
            click.preventDefault();
            if (busy) return;
            history.replaceState(null, "", link.href);
            selectOrder(event.intent_id);
          });
          li.append(link);
          return li;
        }));
      }
    } catch {
      if (monitor) find("trialPlanFeedStatus").textContent = "暂时无法读取待复检工单，正在重试。";
    }
    await selection;
    if (!ended) setTimeout(poll, 5000);
  }

  document.addEventListener("seagent:trial-ended", () => {
    ended = true;
    syncActions();
  });
  if (monitor) {
    find("trialPlanReview").addEventListener("click", () => submit("review"));
    find("trialPlanAcknowledge").addEventListener("click", () => submit("acknowledge"));
    find("trialPlanDispatch").addEventListener("click", () => submit("dispatch"));
    find("trialPlanRefresh").addEventListener("click", () => selectOrder(selectedId));
    const linked = new URLSearchParams(location.search).get("intent_id");
    if (linked) selectOrder(linked);
  }
  poll();
}
