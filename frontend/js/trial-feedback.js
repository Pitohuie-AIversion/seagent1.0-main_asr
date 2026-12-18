/* Feedback stays separate from the workbench's composer and draft. */
const labels = {
  zh: {
    atRisk: "暂未取得到期后提交权限。请在试用结束前提交，或复制保留文字。",
    grace: "试用已结束。请在北京时间 {deadline} 前提交本条反馈。",
    noGrace: "试用已结束，无法继续提交这条反馈。请复制保留文字。",
    copy: "复制反馈文字", copied: "已复制", select: "文字已选中，请按 Ctrl+C 或使用系统菜单复制",
    title: "反馈", close: "关闭", description: "描述问题", images: "截图（选填）",
    limit: "最多 3 张，每张不超过 5 MB。", note: "系统会附上当前页面、相关请求及脱敏日志。",
    send: "提交反馈", sending: "正在提交…", success: "反馈已提交。编号", progress: "查看处理进度",
    changed: "原反馈已保存，编号 {id}。修改后的内容尚未提交。",
    another: "提交另一条反馈", sendNew: "作为新反馈提交", ended: "场次已结束，请复制保留修改内容。",
    invalidImages: "请选最多 3 张截图，每张不超过 5 MB。",
    empty: "请填写问题描述。", failed: "暂时无法提交，已保留表单内容，请重试。",
  },
  en: {
    atRisk: "Sending after expiry is not yet available. Send before the trial ends or copy your text.",
    grace: "Trial ended. Send this report before {deadline} Beijing time.",
    noGrace: "Trial ended. This report can no longer be sent. Copy your text to keep it.",
    copy: "Copy feedback", copied: "Copied", select: "Text selected. Please copy it manually.",
    title: "Feedback", close: "Close", description: "Describe the issue", images: "Screenshots (optional)",
    limit: "Up to 3 images, 5 MB each.", note: "The current page, related requests and redacted logs are attached.",
    send: "Send feedback", sending: "Sending…", success: "Feedback received. Reference", progress: "View progress",
    changed: "Original feedback saved as {id}. Your edits have not been submitted.",
    another: "Send another report", sendNew: "Submit as new feedback", ended: "Trial ended. Copy your edits to keep them.",
    invalidImages: "Select up to 3 screenshots of 5 MB each.",
    empty: "Describe the issue before sending.", failed: "Could not send feedback. Your form is still available to retry.",
  },
};

const copy = () => document.documentElement.lang.startsWith("en") ? labels.en : labels.zh;
const makeNonce = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  byte => byte.toString(16).padStart(2, "0")).join("");

export function installFeedback(mount) {
  const trigger = document.getElementById("trialFeedback");
  if (!trigger) return;
  const view = trigger.dataset.view;
  const endpoint = `${mount}/_trial/feedback`;

  const style = document.createElement("link");
  style.rel = "stylesheet";
  style.href = new URL("../css/trial-feedback.css", import.meta.url).href;
  document.head.append(style);

  const dialog = document.createElement("dialog");
  dialog.id = "trialFeedbackDialog";
  dialog.setAttribute("aria-labelledby", "feedbackTitle");
  dialog.innerHTML = `
    <div class="trial-feedback-shell">
      <header>
        <h2 id="feedbackTitle" data-copy="title"></h2>
        <button id="feedbackClose" type="button" data-copy="close"></button>
      </header>
      <form id="feedbackForm">
        <label for="feedbackDescription" data-copy="description"></label>
        <textarea id="feedbackDescription" name="description" maxlength="4000" rows="4" required autofocus></textarea>
        <label for="feedbackImages" data-copy="images"></label>
        <input id="feedbackImages" name="screenshots" type="file" accept="image/png,image/jpeg,image/webp"
               multiple aria-describedby="feedbackImageLimit">
        <p id="feedbackImageLimit" data-copy="limit"></p>
        <p data-copy="note"></p>
        <p id="feedbackNotice" role="status" hidden></p>
        <button id="feedbackCopy" type="button" data-copy="copy" hidden></button>
        <p id="feedbackError" role="alert" hidden></p>
        <button id="feedbackSubmit" type="submit" data-copy="send"></button>
        <button id="feedbackSubmitNew" type="button" data-copy="sendNew" hidden></button>
      </form>
      <div id="feedbackReceipt" tabindex="-1" hidden>
        <p id="feedbackReference" role="status"></p>
        <a id="feedbackProgress" target="_blank" rel="noopener" data-copy="progress" hidden></a>
        <button id="feedbackAnother" type="button" data-copy="another"></button>
      </div>
    </div>`;
  document.body.append(dialog);

  const form = dialog.querySelector("#feedbackForm");
  const description = dialog.querySelector("#feedbackDescription");
  const pictures = dialog.querySelector("#feedbackImages");
  const error = dialog.querySelector("#feedbackError");
  const submit = dialog.querySelector("#feedbackSubmit");
  const submitNew = dialog.querySelector("#feedbackSubmitNew");
  const receipt = dialog.querySelector("#feedbackReceipt");
  const reference = dialog.querySelector("#feedbackReference");
  const progress = dialog.querySelector("#feedbackProgress");
  const receiptKey = "seagent:feedback:" + mount + ":" + view;
  let nonce = null;
  let savedNonce = null;
  try {
    const stored = sessionStorage.getItem(receiptKey);
    if (/^[a-f0-9]{32}$/.test(stored)) savedNonce = stored;
  } catch {}

  function remember(value) {
    savedNonce = value;
    try {
      if (value) sessionStorage.setItem(receiptKey, value);
      else sessionStorage.removeItem(receiptKey);
    } catch {}
  }
  let submitToken = null;
  let pendingCapture = Promise.resolve();

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function updateLabels() {
    const language = copy();
    trigger.textContent = language.title;
    dialog.querySelectorAll("[data-copy]").forEach(element => {
      element.textContent = language[element.dataset.copy];
    });
    renderPermission();
  }

  const notice = dialog.querySelector("#feedbackNotice");
  const copyButton = dialog.querySelector("#feedbackCopy");
  const another = dialog.querySelector("#feedbackAnother");
  const retryDelays = [1000, 3000, 5000];
  let retryTimer;
  let ended = false;
  let deadline = null;
  let captureFailed = false;
  let sending = false;
  let captureVersion = 0;

  function renderPermission() {
    const canSubmit = !ended || (deadline && submitToken);
    submit.disabled = sending || !canSubmit;
    submit.textContent = sending ? copy().sending : copy().send;
    if (ended) submitNew.hidden = true;
    const warning = ended
      ? (canSubmit ? copy().grace.replace("{deadline}", deadline) : copy().noGrace)
      : (captureFailed ? copy().atRisk : "");
    notice.textContent = warning;
    notice.hidden = !warning;
    copyButton.hidden = !warning || Boolean(submitToken);
  }

  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(description.value);
      copyButton.textContent = copy().copied;
    } catch {
      description.focus();
      description.select();
      copyButton.textContent = copy().select;
    }
  });
  description.addEventListener("input", () => { copyButton.textContent = copy().copy; });

  function stopCapture() {
    clearTimeout(retryTimer);
    captureVersion++;
  }

  function captureContext(captureNonce = makeNonce()) {
    if (ended) return;
    stopCapture();
    const version = captureVersion;
    nonce = captureNonce;
    submitNew.hidden = true;
    submitToken = null;
    captureFailed = false;
    renderPermission();

    async function attempt(index) {
      try {
        const response = await fetch(endpoint + "/context", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ nonce: captureNonce, view }), signal: AbortSignal.timeout(2500),
        });
        const token = response.ok && (await response.json()).submit_token;
        if (typeof token !== "string" || !token) throw new Error("No feedback permission");
        if (version !== captureVersion) return;
        submitToken = token;
        captureFailed = false;
      } catch {
        if (version !== captureVersion) return;
        captureFailed = true;
        if (index < retryDelays.length && !ended && dialog.open && !form.hidden) {
          retryTimer = setTimeout(() => {
            if (version === captureVersion && !ended && dialog.open && !form.hidden) {
              pendingCapture = attempt(index + 1);
            }
          }, retryDelays[index]);
        }
      }
      renderPermission();
    }
    pendingCapture = attempt(0);
  }

  dialog.addEventListener("close", () => {
    if (!dialog.open && !sending) stopCapture();
  });
  document.addEventListener("seagent:trial-ended", event => {
    ended = true;
    deadline = event.detail?.deadline;
    another.hidden = true;
    clearTimeout(retryTimer);
    // An already issued token may arrive after the status poll.
    renderPermission();
  });

  function newReport() {
    captureContext();
    showError("");
    receipt.hidden = true;
    form.hidden = false;
    progress.removeAttribute("href");
    reference.textContent = "";
  }

  another.addEventListener("click", () => {
    if (another.hidden || receipt.hidden || submit.disabled) return;
    remember(null);
    newReport();
    description.focus();
  });
  function showReceipt(result) {
    stopCapture();
    reference.textContent = `${copy().success} ${result.id}`;
    progress.hidden = !result.receipt_url;
    if (result.receipt_url) progress.href = result.receipt_url;
    receipt.hidden = false;
    form.hidden = true;
    form.reset();
    if (dialog.open) receipt.focus();
  }

  async function restoreReceipt() {
    const previous = savedNonce;
    sending = submit.disabled = description.disabled = pictures.disabled = true;
    try {
      const response = await fetch(endpoint + "/receipt", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nonce: previous, view }), signal: AbortSignal.timeout(5000),
      });
      if (response.ok) {
        showReceipt(await response.json());
        return;
      }
      if (response.status !== 404) throw new Error();
      showError(copy().failed);
    } catch {
      showError(copy().failed);
    } finally {
      // An in-flight submission may still commit after a lookup miss.
      if (receipt.hidden) captureContext(previous);
      sending = description.disabled = pictures.disabled = false;
      renderPermission();
    }
  }

  trigger.addEventListener("click", () => {
    updateLabels();
    // A response can arrive after the dialog closes. Keep it until the user starts another report.
    if (receipt.hidden && !description.value.trim() && !pictures.files.length && !submit.disabled) {
      if (savedNonce) restoreReceipt();
      else newReport();
    } else if (receipt.hidden && !sending && !submitToken && nonce) {
      captureContext(nonce);
    }
    dialog.showModal();
    if (!receipt.hidden) receipt.focus();
  });
  dialog.querySelector("#feedbackClose").addEventListener("click", () => dialog.close());
  pictures.addEventListener("change", () => showError(""));
  new MutationObserver(updateLabels).observe(document.documentElement, {
    attributeFilter: ["lang"],
  });
  updateLabels();
  trigger.hidden = false;

  submitNew.addEventListener("click", () => {
    if (submit.disabled || submitNew.hidden || !form.reportValidity()) return;
    captureContext();
    form.requestSubmit();
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    showError("");
    if (!description.value.trim()) {
      showError(copy().empty);
      return;
    }
    const files = [...pictures.files];
    if (files.length > 3 || files.some(file => file.size > 5 * 1024 * 1024)) {
      showError(copy().invalidImages);
      return;
    }

    const payload = new FormData(form);
    payload.set("nonce", nonce);
    remember(nonce);
    payload.set("view", view);
    sending = submit.disabled = description.disabled = pictures.disabled = true;
    submitNew.hidden = true;
    submit.textContent = copy().sending;
    try {
      await pendingCapture;
      if (ended && (!deadline || !submitToken)) return;
      if (submitToken) payload.set("submit_token", submitToken);
      const response = await fetch(endpoint, { method: "POST", body: payload, signal: AbortSignal.timeout(60000) });
      const result = await response.json();
      if (response.status === 409 && result.error === "FeedbackChanged") {
        const message = copy().changed.replace("{id}", result.id);
        submitNew.hidden = ended || !result.can_submit_new;
        showError(result.can_submit_new ? message : message + " " + copy().ended);
        return;
      }
      if (response.status === 410) {
        ended = true;
        deadline = null;
        stopCapture();
        submitToken = null;
        return;
      }
      if (!response.ok) {
        showError(result.msg || copy().failed);
        return;
      }
      showReceipt(result);
    } catch {
      showError(copy().failed);
    } finally {
      sending = description.disabled = pictures.disabled = false;
      renderPermission();
    }
  });
}
