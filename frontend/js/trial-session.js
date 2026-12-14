/* Watch the managed trial lease while the workbench or dashboard stays open. */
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

async function checkTrial() {
  try {
    const response = await fetch(`${mount}/_trial/status`, { cache: "no-store" });
    if (response.status === 403 || response.status === 410) {
      location.replace("/");
      return;
    }
  } catch {
    // A temporary connection failure does not end the trial.
  }
  setTimeout(checkTrial, 5000);
}

if (mount) {
  reportUsage(location.pathname.endsWith("/dashboard") ? "monitor_open" : "workspace_open");
  checkTrial();
  import("./trial-feedback.js").then(({ installFeedback }) => installFeedback(mount));
}
