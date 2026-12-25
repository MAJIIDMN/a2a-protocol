// The approval app: this browser is a device with its own P-256 key. The private key is made
// non-extractable and kept in IndexedDB, so it signs token requests but never leaves the browser.
"use strict";

const $ = (id) => document.getElementById(id);

function say(text) {
  $("status").textContent = text || "";
}

// Enrolling this browser with an invite code.

async function enroll(code, label) {
  const keys = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", keys.publicKey);
  const response = await fetch("/enroll", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, label, publicJwk: { kty: jwk.kty, crv: jwk.crv, x: jwk.x, y: jwk.y, alg: "ES256" } }),
  });
  const body = await response.json();
  if (!response.ok) {
    const why = {
      invalid_code: "This invite link was used already or has expired. Make a new one with a2a device add.",
      code_not_approved: "This invite waits for approval: approve its device.add request on another of your devices, then try again.",
      name_taken: "You already have a device with that name. Pick another.",
      invalid_label: "Use lowercase letters, digits and hyphens for the name.",
    };
    throw new Error(why[body.error] || `The hub refused: ${body.error}`);
  }
  device = { deviceId: body.deviceId, deviceName: body.deviceName, privateKey: keys.privateKey };
  await saveDevice(device);
}

// Approvals.

function when(text) {
  const date = new Date(text);
  return isNaN(date) ? text : date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

async function showRequests() {
  const { requests } = await rpc("approval/List", { state: "pending" });
  const list = $("requests");
  // A refresh must not wipe a note the owner is typing.
  const typed = new Map([...list.children].map((card) => [card.dataset.id, card.querySelector(".note").value]));
  list.replaceChildren();
  for (const request of requests) {
    const card = $("request").content.firstElementChild.cloneNode(true);
    card.dataset.id = request.requestId;
    card.querySelector(".action").textContent = request.action || "Action";
    card.querySelector(".summary").textContent = request.summary || request.requestId;
    const risk = request.risk ? ` · risk ${request.risk}` : "";
    card.querySelector(".meta").textContent =
      `${request.requestedByName} in ${request.sessionName}${risk} · expires ${when(request.expiresAt)}`;
    const note = card.querySelector(".note");
    note.value = typed.get(request.requestId) ?? "";
    // A grant needs a session; a request outside one can only be approved once.
    if (!request.contextId) for (const name of ["session", "always"]) card.querySelector(`.${name}`).remove();
    const answers = {
      approve: { decision: "approve", said: "Approved once." },
      session: { decision: "approve", grant: "session", said: "Approved for this session (12 hours)." },
      always: { decision: "approve", grant: "always", said: "Approved until you revoke it." },
      reject: { decision: "reject", said: "Denied." },
    };
    for (const [name, answer] of Object.entries(answers)) {
      card.querySelector(`.${name}`)?.addEventListener("click", async (event) => {
        for (const button of card.querySelectorAll("button")) button.disabled = true;
        try {
          const params = { requestId: request.requestId, decision: answer.decision, note: note.value };
          if (answer.grant) params.grant = answer.grant;
          await rpc("approval/Decide", params);
          say(answer.said);
          card.remove();
          $("empty").hidden = list.children.length > 0;
        } catch (error) {
          say(error.message);
          for (const button of card.querySelectorAll("button")) button.disabled = false;
          event.target.focus();
        }
      });
    }
    list.append(card);
  }
  $("empty").hidden = requests.length > 0;
}

// Away mode: while on, coding agents with a permission hook ask here instead of in their window.

async function showAway() {
  const { away, pushDevices } = await rpc("approval/Away");
  $("away-text").textContent = away
    ? "On. Your coding agents send their permission prompts here; no answer in 10 minutes denies."
    : "Off. Your coding agents ask in their own window. Turn it on when you leave the machine.";
  const button = $("away-toggle");
  button.textContent = away ? "I'm back" : "I'm away";
  button.dataset.away = away ? "1" : "";
  button.disabled = false;
  button.title = pushDevices ? "" : "Turn on notifications first";
}

async function toggleAway() {
  const away = !$("away-toggle").dataset.away;
  await rpc("approval/SetAway", { away });
  say(away ? "Away mode is on." : "Away mode is off.");
  await showAway();
}

// Tasks this browser sends. The hub has no list of them, so the browser keeps the last few.

const MAX_TASKS = 20;
const TERMINAL = ["COMPLETED", "FAILED", "CANCELED", "REJECTED"];
const loadTasks = async () => (await store("readonly", (s) => s.get("tasks"))) || [];
const saveTasks = (tasks) => store("readwrite", (s) => s.put(tasks.slice(0, MAX_TASKS), "tasks"));
const agentPath = (id) => `/agents/${encodeURIComponent(id)}/a2a`;
const textOf = (message) => ((message && message.parts) || []).map((p) => p.text || "").join(" ").trim();
const stateOf = (task) => String((task.status && task.status.state) || "").replace("TASK_STATE_", "");

function option(value, label) {
  const element = document.createElement("option");
  element.value = value;
  element.textContent = label;
  return element;
}

async function showDevices() {
  const select = $("send-to");
  select.replaceChildren();
  const session = $("send-session").value;
  if (!session) return;
  const { entries } = await rpc("directory/List", { session });
  for (const entry of entries) {
    if (entry.deviceId === device.deviceId) continue;
    select.append(option(entry.deviceId, `${entry.deviceName} (${entry.presence})`));
  }
}

async function showSessions() {
  const { sessions } = await rpc("session/List");
  const select = $("send-session");
  const before = select.value;
  select.replaceChildren(...sessions.map((s) => option(s.sessionId, s.sessionName)));
  if (sessions.some((s) => s.sessionId === before)) select.value = before;
  $("nosession").hidden = sessions.length > 0;
  $("send-form").hidden = sessions.length === 0;
  await showDevices();
}

async function send(to, message) {
  const result = await rpc("SendMessage", { message: { messageId: crypto.randomUUID(), role: "ROLE_USER", ...message } }, agentPath(to));
  return result.task || result;
}

async function showTasks() {
  const tasks = await loadTasks();
  const list = $("sent");
  list.replaceChildren();
  const wanted = location.hash.startsWith("#task=") ? location.hash.slice(6) : null;
  for (const sent of tasks) {
    const card = $("task").content.firstElementChild.cloneNode(true);
    card.querySelector(".action").textContent = `To ${sent.toName}`;
    card.querySelector(".summary").textContent = sent.text;
    let task = null;
    try {
      task = await rpc("GetTask", { id: sent.id }, agentPath(sent.to));
    } catch (error) {
      card.querySelector(".answer").textContent = `Not readable: ${error.message}`;
    }
    const state = task ? stateOf(task) : "UNKNOWN";
    if (task) {
      const artifacts = task.artifacts || [];
      card.querySelector(".answer").textContent =
        textOf(task.status && task.status.message) || textOf(artifacts[artifacts.length - 1]);
    }
    card.querySelector(".meta").textContent = `${state.toLowerCase().replace("_", " ")} · ${sent.sessionName} · sent ${when(sent.sentAt)}`;
    const reply = card.querySelector(".reply");
    reply.hidden = state !== "INPUT_REQUIRED";
    reply.addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = reply.querySelector(".text");
      try {
        await send(sent.to, { taskId: sent.id, contextId: task.contextId, parts: [{ text: input.value }] });
        say("Answer sent.");
        await showTasks();
      } catch (error) {
        say(error.message);
      }
    });
    const cancel = card.querySelector(".cancel");
    cancel.hidden = !task || TERMINAL.includes(state);
    cancel.addEventListener("click", guard(async () => {
      await rpc("CancelTask", { id: sent.id }, agentPath(sent.to));
      say("Task canceled.");
      await showTasks();
    }));
    card.querySelector(".dismiss").addEventListener("click", guard(async () => {
      await saveTasks((await loadTasks()).filter((t) => t.id !== sent.id));
      card.remove();
    }));
    list.append(card);
    if (sent.id === wanted) card.scrollIntoView({ block: "center" });
  }
}

async function sendTask(event) {
  event.preventDefault();
  const to = $("send-to");
  const session = $("send-session");
  if (!to.value) throw new Error("No other device is in this session.");
  const text = $("send-text").value.trim();
  const task = await send(to.value, { contextId: session.value, parts: [{ text }] });
  const entry = {
    id: task.id,
    to: to.value,
    toName: to.selectedOptions[0].textContent.replace(/ \(.*\)$/, ""),
    sessionName: session.selectedOptions[0].textContent,
    text,
    sentAt: new Date().toISOString(),
  };
  await saveTasks([entry, ...(await loadTasks())]);
  $("send-text").value = "";
  say("Task sent. You get a notification when it ends or needs an answer.");
  await showTasks();
}

async function joinSession(event) {
  event.preventDefault();
  const link = $("join-link").value.trim();
  const code = link.includes("#") ? link.slice(link.indexOf("#") + 1) : link;
  const joined = await rpc("session/Join", { code });
  $("join-link").value = "";
  say(`Joined ${joined.sessionName || "the session"}.`);
  await showSessions();
}

// Notifications.

const standalone = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const pushable = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

async function currentSubscription() {
  const registration = await navigator.serviceWorker.getRegistration("/");
  return registration ? registration.pushManager.getSubscription() : null;
}

async function showNotify() {
  $("notify").hidden = false;
  const text = $("notify-text");
  $("notify-on").hidden = $("notify-off").hidden = true;
  if (!pushable()) {
    text.textContent = /iPhone|iPad/.test(navigator.userAgent) && !standalone()
      ? "On iPhone and iPad, add this page to your Home Screen (Share, then Add to Home Screen) and open it from there to get notifications."
      : "This browser cannot get push notifications.";
    return;
  }
  if (Notification.permission === "denied") {
    text.textContent = "Notifications are blocked for this site. Allow them in the browser's site settings.";
    return;
  }
  const subscribed = Notification.permission === "granted" && (await currentSubscription());
  text.textContent = subscribed
    ? "On. This browser is told when one of your agents asks for an approval or a task you sent ends."
    : "Get told when one of your agents asks for an approval or a task you sent ends, even with this page closed.";
  $(subscribed ? "notify-off" : "notify-on").hidden = false;
}

async function turnOn() {
  if ((await Notification.requestPermission()) !== "granted") return showNotify();
  say("Turning on notifications. The first time can take a few seconds.");
  const registration = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  await navigator.serviceWorker.ready;
  const { publicKey } = await rpc("push/Key");
  const subscription =
    (await registration.pushManager.getSubscription()) ||
    (await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: unb64(publicKey) }));
  await rpc("push/Subscribe", subscription.toJSON());
  say("Notifications are on.");
}

async function turnOff() {
  const subscription = await currentSubscription();
  if (subscription) {
    await rpc("push/Unsubscribe", { endpoint: subscription.endpoint }).catch(() => {});
    await subscription.unsubscribe();
  }
  say("Notifications are off on this browser.");
}

// Putting it together.

function show(...ids) {
  for (const id of ["invite", "nodevice", "approvals", "away", "tasks", "notify", "settings"]) $(id).hidden = !ids.includes(id);
}

async function refresh() {
  try {
    await Promise.all([showRequests(), showAway(), showSessions(), showTasks()]);
  } catch (error) {
    if (error.code === "invalid_client") {
      say("The hub no longer accepts this device. It was disabled or removed; forget it here and use a new invite link.");
      show("settings");
      return;
    }
    say(error.message);
  }
}

async function start() {
  const code = location.hash.startsWith("#enr_") ? location.hash.slice(1) : null;
  device = await loadDevice();
  if (!device && code) {
    show("invite");
    $("label").focus();
    return;
  }
  if (!device) {
    show("nodevice");
    return;
  }
  if (location.pathname !== "/app" || (location.hash && !location.hash.startsWith("#task="))) {
    history.replaceState(null, "", "/app");
  }
  $("who").textContent = `Signed in as ${device.deviceName}`;
  show("approvals", "away", "tasks", "notify", "settings");
  await Promise.all([refresh(), showNotify()]);
}

function guard(work) {
  return async (event) => {
    const button = event.target;
    button.disabled = true;
    try {
      await work(event);
    } catch (error) {
      say(error.message);
    } finally {
      button.disabled = false;
    }
  };
}

document.addEventListener("DOMContentLoaded", () => {
  $("enroll-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.target.querySelector("button");
    button.disabled = true;
    try {
      await enroll(location.hash.slice(1), $("label").value.trim());
      say(`This browser is now ${device.deviceName}.`);
      await start();
    } catch (error) {
      say(error.message);
      button.disabled = false;
    }
  });
  $("refresh").addEventListener("click", guard(refresh));
  $("tasks-refresh").addEventListener("click", guard(showTasks));
  $("away-toggle").addEventListener("click", guard(toggleAway));
  $("send-session").addEventListener("change", () => showDevices().catch((error) => say(error.message)));
  $("send-form").addEventListener("submit", (event) => sendTask(event).catch((error) => say(error.message)));
  $("join-form").addEventListener("submit", (event) => joinSession(event).catch((error) => say(error.message)));
  $("notify-on").addEventListener("click", guard(async () => { await turnOn(); await showNotify(); }));
  $("notify-off").addEventListener("click", guard(async () => { await turnOff(); await showNotify(); }));
  $("forget").addEventListener("click", guard(async () => {
    if (!confirm("Forget this device in this browser? You need a new invite link to add it again.")) return;
    if (pushable()) await turnOff().catch(() => {});
    await dropDevice();
    device = token = null;
    $("who").textContent = "";
    say("Forgotten. Disable it on the hub too: a2a device disable NAME.");
    show("nodevice");
  }));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && device) refresh();
  });
  start().catch((error) => say(error.message));
});
