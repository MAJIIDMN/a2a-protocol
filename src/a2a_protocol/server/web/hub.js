// What the approval app and its service worker share: this browser's device key in IndexedDB,
// tokens signed with it, and JSON-RPC calls to the hub.
"use strict";

const EXT = "https://github.com/MAJIIDMN/a2a-protocol/ext";
const EXTENSIONS = ["approval", "push", "device", "session", "directory", "context-snapshot"].map((name) => `${EXT}/${name}/v1`).join(", ");
const ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer";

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

async function rpc(method, params = {}, path = "/a2a") {
  const response = await fetch(path, {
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
