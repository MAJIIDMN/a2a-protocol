// The approval app: this browser is a device with its own P-256 key. The private key is made
// non-extractable and kept in IndexedDB, so it signs token requests but never leaves the browser.
"use strict";

const EXT = "https://github.com/MAJIIDMN/a2a-protocol/ext";
const EXTENSIONS = ["approval", "push", "device"].map((name) => `${EXT}/${name}/v1`).join(", ");
const ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer";
const $ = (id) => document.getElementById(id);

// Base64url and the small IndexedDB store.

const b64 = (bytes) =>
  btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64 = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const b64json = (value) => b64(new TextEncoder().encode(JSON.stringify(value)));

function store(mode, work) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("a2a-hub", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("device");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction("device", mode);
      const request = work(tx.objectStore("device"));
      tx.oncomplete = () => resolve(request && request.result);
      tx.onerror = () => reject(tx.error);
    };
  });
}
const loadDevice = () => store("readonly", (s) => s.get("self"));
const saveDevice = (device) => store("readwrite", (s) => s.put(device, "self"));
const dropDevice = () => store("readwrite", (s) => s.delete("self"));

// Talking to the hub.

let device = null;
let token = null;

function say(text) {
  $("status").textContent = text || "";
}

async function accessToken() {
  if (token && token.expires > Date.now() / 1000 + 60) return token.value;
  const now = Math.floor(Date.now() / 1000);
  const header = b64json({ alg: "ES256", typ: "JWT", kid: device.deviceId });
  const claims = b64json({
    iss: device.deviceId,
    sub: device.deviceId,
    aud: `${location.origin}/oauth/token`,
    iat: now,
    exp: now + 60,
    jti: crypto.randomUUID(),
  });
  const input = new TextEncoder().encode(`${header}.${claims}`);
  const signature = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, device.privateKey, input);
  const form = new URLSearchParams({
    grant_type: "client_credentials",
    client_assertion_type: ASSERTION_TYPE,
    client_assertion: `${header}.${claims}.${b64(signature)}`,
  });
  const response = await fetch("/oauth/token", { method: "POST", body: form });
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.error_description || body.error || "the hub refused this device");
    error.code = body.error;
    throw error;
  }
  token = { value: body.access_token, expires: now + body.expires_in };
  return token.value;
}

async function rpc(method, params = {}) {
  const response = await fetch("/a2a", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${await accessToken()}`,
      "Content-Type": "application/json",
      "A2A-Version": "1.0",
      "A2A-Extensions": EXTENSIONS,
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: crypto.randomUUID(), method, params }),
  });
  const body = await response.json();
  if (body.error) {
    const error = new Error(body.error.message || "the hub refused the request");
    error.code = body.error.code;
    throw error;
  }
  return body.result;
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
  list.replaceChildren();
  for (const request of requests) {
    const card = $("request").content.firstElementChild.cloneNode(true);
    card.querySelector(".action").textContent = request.action || "Action";
    card.querySelector(".summary").textContent = request.summary || request.requestId;
    const risk = request.risk ? ` · risk ${request.risk}` : "";
    card.querySelector(".meta").textContent =
      `${request.requestedByName} in ${request.sessionName}${risk} · expires ${when(request.expiresAt)}`;
    const note = card.querySelector(".note");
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
    ? "On. This browser is told when one of your agents asks for an approval."
    : "Get told when one of your agents asks for an approval, even with this page closed.";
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
  for (const id of ["invite", "nodevice", "approvals", "notify", "settings"]) $(id).hidden = !ids.includes(id);
}

async function refresh() {
  try {
    await showRequests();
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
  if (location.pathname !== "/app" || location.hash) history.replaceState(null, "", "/app");
  $("who").textContent = `Signed in as ${device.deviceName}`;
  show("approvals", "notify", "settings");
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
