import { beijingTime } from "./trial-session.js";

const orderStates = {
  SCHEDULED: "已排期，等待到点，尚未发送", DEFERRED: "已到点，待复检", SENT: "已模拟下发，等待回执",
  CONFIRMED: "已收到模拟回执", BLOCKED: "执行条件未满足", UNKNOWN: "下发结果待核对，请勿重发",
  PENDING: "待下发", FAILED: "下发失败", UNTRACKED: "缺少可信下发记录，请核查，勿重发",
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
      <p id="trialPlanReceipt" aria-live="polite"></p>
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
  let withheldReview = null;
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

  async function request(path) {
    const response = await fetch(mount + path, { cache: "no-store", signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error("暂时无法获取工单结果。");
    return response.json();
  }

  async function post(path, payload) {
    const headers = { "Content-Type": "application/json" };
    if (mount === "/manage/workspace") {
      headers["X-Trial-CSRF"] = document.querySelector('meta[name="workspace-csrf"]').content;
    }
    const response = await fetch(mount + path, {
      cache: "no-store", signal: AbortSignal.timeout(20000), method: "POST",
      headers, body: JSON.stringify(payload),
    });
    const header = response.headers.get("X-Request-ID");
    const rid = /^req_[a-f0-9]{16}$/.test(header) ? header : null;
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw Object.assign(new Error(data?.msg || "暂时无法获取工单结果。"), {
        rid, rejected: response.status >= 400 && response.status < 500, review: data?.ros2_dispatch?.review,
      });
    }
    return { data, rid };
  }

  function due() {
    return archive?.dispatch_state === "DEFERRED" && archive.intent_id === selectedId &&
      !archive.execution_control && !archive.unavailable && Boolean(archive.confirmation_token);
  }

  function validReview(value, id) {
    if (value?.intent_id !== id || !value.review_id || !Array.isArray(value.violations)) return false;
    if (value.violations.some(v => v.severity === "hard")) return false;
    if (value.state === "needs_ack") return Boolean(value.risk_token) && !value.acknowledged;
    return value.state === "ready" && !value.risk_token &&
      (value.acknowledged === true || !value.violations.some(v => v.severity === "soft"));
  }

  function syncActions() {
    if (!monitor) return;
    const canReview = !ended && !busy && due();
    const state = due() && archive.plan_review?.state;
    find("trialPlanReview").disabled = !canReview;
    find("trialPlanAcknowledge").hidden = state !== "needs_ack";
    find("trialPlanAcknowledge").disabled = !canReview || state !== "needs_ack";
    find("trialPlanDispatch").disabled = !canReview || state !== "ready";
    find("trialPlanRefresh").disabled = ended || busy;
  }

  function displayArchive() {
    const state = archive.dispatch_state;
    const review = due() && archive.plan_review;
    const control = archive.execution_control;
    const status = control ? (control === "pause" ? "待发工单已暂停。" : "待发工单已撤销。") :
      review?.state === "needs_ack" ? "复检发现软告警，请查看并确认。" :
      review?.state === "ready" ? (review.acknowledged ? "已确认本次软告警，可确认模拟下发。" : "复检通过，可确认模拟下发。") :
      [orderStates[state], archive.dispatch_reason].filter(Boolean).join(" · ") || "暂时无法核对工单。";
    find("trialPlanStatus").textContent = status;
    showFindings({ violations: review?.violations || archive.review_findings });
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

  async function readOrder(id) {
    const query = new URLSearchParams({ intent_id: id, check_review: "1" });
    const order = await request('/api/mcp/dispatch?' + query);
    if (order.intent_id !== id || !Object.hasOwn(orderStates, order.dispatch_state)) {
      throw new Error("工单编号或状态不匹配，请刷新核对。");
    }
    if (!validReview(order.plan_review, id)) order.plan_review = null;
    return order;
  }

  function unavailable() {
    if (archive) archive = { ...archive, unavailable: true, plan_review: null };
    showFindings();
    const prior = archive?.dispatch_state;
    const known = ["SENT", "CONFIRMED", "UNKNOWN"].includes(prior);
    find("trialPlanStatus").textContent = (known ? orderStates[prior] + "。请勿重复下发。" : "") +
      "工单状态暂时无法核对，正在重试。";
    syncActions();
  }

  async function selectOrder(id) {
    if (!/^TI[0-9]+$/.test(id) || ended || busy) return;
    revision++;
    if (id !== selectedId) {
      archive = null;
      withheldReview = null;
      find("trialPlanReceipt").textContent = "";
      find("trialPlanSummary").replaceChildren();
    }
    selectedId = id;
    busy = true;
    find("trialPlanSelected").hidden = false;
    find("trialPlanTitle").textContent = "工单 " + id;
    find("trialPlanStatus").textContent = "正在读取工单…";
    showFindings();
    syncActions();
    try {
      const update = await readOrder(id);
      if (ended) return;
      applyUpdate(update);
    } catch {
      if (!ended) unavailable();
    } finally {
      busy = false;
      syncActions();
    }
  }

  function applyUpdate(update, background = false) {
    const previous = archive?.plan_review;
    const next = update.plan_review;
    // Polling must not grant approval from another tab or roll a sent task back to pending.
    if (["SENT", "CONFIRMED"].includes(archive?.dispatch_state) &&
        !["SENT", "CONFIRMED"].includes(update.dispatch_state)) return unavailable();
    if (archive?.dispatch_state === "CONFIRMED" && update.dispatch_state === "SENT") return;
    const replaced = background && previous?.review_id !== next?.review_id;
    if (replaced && next) withheldReview = next.review_id;
    if (next && withheldReview === next.review_id) update.plan_review = null;
    const lost = previous && !update.plan_review;
    const changed = !archive || archive.unavailable || archive.dispatch_state !== update.dispatch_state ||
      archive.execution_control !== update.execution_control || archive.dispatch_reason !== update.dispatch_reason ||
      archive.confirmation_token !== update.confirmation_token || previous?.review_id !== update.plan_review?.review_id;
    archive = update;
    if (background && !changed) return;
    displayArchive();
    if (due() && !archive.dispatch_reason && (lost || (replaced && next))) {
      find("trialPlanStatus").textContent = "复检依据已变化，请重新复检。";
    }
    syncActions();
  }

  function note(message, rid) {
    find("trialPlanReceipt").textContent = message + (rid ? "　请求编号 " + rid : "");
  }

  async function submit(operation) {
    if (ended || busy || !due()) return;
    const review = archive.plan_review;
    const send = operation === "dispatch";
    if (send && review?.state !== "ready") return;
    if (operation === "acknowledge" && review?.state !== "needs_ack") return;
    revision++;
    const id = selectedId;
    const payload = { intent_id: id, expected_confirmation_token: archive.confirmation_token };
    if (operation !== "review") payload.expected_review_id = review.review_id;
    if (operation === "acknowledge") payload.acknowledge_risk_token = review.risk_token;
    busy = true;
    withheldReview = review?.review_id || null;
    archive.plan_review = null;
    showFindings();
    syncActions();
    find("trialPlanStatus").textContent = send ? "正在确认模拟下发结果…" : "正在复检…";
    note("");
    let rid;
    let readBack = send;
    try {
      const reply = await post(send ? "/api/mcp/dispatch" : "/api/mcp/execution-review", payload);
      if (ended) return;
      rid = reply.rid;
      const result = reply.data;
      if (result.code !== 200 || result.intent_id !== id) throw new Error("无法核对工单回执。");
      if (send) {
        if (!["SENT", "CONFIRMED"].includes(result.dispatch_state)) throw new Error("下发结果待核对。");
        archive = { ...archive, dispatch_state: result.dispatch_state, dispatch_reason: null };
        note("下发回执 · " + orderStates[result.dispatch_state], rid);
      } else {
        if (!validReview(result.plan_review, id)) throw new Error("复检结果不完整。");
        archive = { ...archive, plan_review: result.plan_review, dispatch_reason: null, review_findings: null };
        withheldReview = null;
        note("复检回执", rid);
      }
      displayArchive();
    } catch (error) {
      if (ended) return;
      rid = rid || error.rid;
      note(error.rejected ? error.message : "未收到完整回执，正在核对工单。请勿重复提交。", rid);
      if (error.rejected) {
        find("trialPlanStatus").textContent = error.message;
        showFindings(error.review);
        return;
      }
      readBack = true;
      if (send && rid) {
        try {
          const proof = await request("/_trial/operations/" + rid);
          if (ended) return;
          if (proof.request_id === rid && proof.path === "api/mcp/dispatch" && proof.intent_id === id &&
              ["SENT", "CONFIRMED", "UNKNOWN"].includes(proof.state)) {
            // Evidence about one attempt cannot replace the current order.
            // A later attempt may already have a different transport ID.
            const state = proof.latest_state || proof.state;
            const detail = state === "NOT_RECEIVED" ? "经核查未收到该次下发" :
              (orderStates[state] || orderStates.UNKNOWN);
            note("原请求回执 · " + detail, rid);
          }
        } catch { /* The authoritative order read below is still available. */ }
      }
    } finally {
      // A failed follow-up read cannot undo a successful POST. Never repeat a write here.
      if (!ended && readBack) {
        try {
          const update = await readOrder(id);
          if (!ended) applyUpdate(update);
        } catch {
          if (!ended) unavailable();
        }
      }
      busy = false;
      syncActions();
    }
  }

  async function refreshSelected() {
    if (busy || ended || !selectedId) return;
    if (!archive?.unavailable && ["BLOCKED", "CONFIRMED", "UNTRACKED"].includes(archive?.dispatch_state)) return;
    const version = revision;
    try {
      const update = await readOrder(selectedId);
      if (version === revision && !ended && !busy) applyUpdate(update, true);
    } catch {
      if (version === revision && !ended && !busy) unavailable();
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
    revision++;
    if (monitor && selectedId) find("trialPlanStatus").textContent = "场次已结束，请联系负责人核对结果。";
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
