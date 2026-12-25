// Browser tests for /app against a real hub on localhost: WCAG 2.2 AA with axe-core on every
// screen at phone and desktop widths, no console errors, and the phone approving and denying a
// laptop's permission request with a note that reaches the agent.
// Needs `a2a` and `a2a-hub` (server extra) on PATH and Chromium for Playwright:
//   cd tests/web && npm ci && npx playwright install chromium && PATH=../../.venv/bin:$PATH npm test
import { AxeBuilder } from "@axe-core/playwright";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const PORT = 18000 + Math.floor(Math.random() * 2000);
const HUB = `http://localhost:${PORT}`;
const WORK = mkdtempSync(join(tmpdir(), "a2a-web-"));
const ENV = {
  ...process.env,
  A2A_HUB_URL: HUB,
  A2A_DATA_DIR: join(WORK, "hub"),
  A2A_PORT: String(PORT),
  A2A_CONFIG: join(WORK, "laptop.yaml"),
  A2A_KEY: join(WORK, "laptop.pem"),
  A2A_STATE_DIR: join(WORK, "state"),
  HOME: WORK, // the PostToolUse note lands in ~/.a2a/state/notes
};
const PHONE = { viewport: { width: 390, height: 760 }, isMobile: true, hasTouch: true, colorScheme: "dark" };
const DESKTOP = { viewport: { width: 1280, height: 800 } };

let hub, browser, phone, page;
const errors = [];

const run = (cmd, args, input) => execFileSync(cmd, args, { env: ENV, input, encoding: "utf8" });
const json = (cmd, args) => JSON.parse(run(cmd, args));

async function axe(target, label) {
  const { violations } = await new AxeBuilder({ page: target })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  assert.deepEqual(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(", ")}`), [], label);
}

function watch(target) {
  target.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  target.on("pageerror", (e) => errors.push(String(e)));
}

// Runs the laptop's Claude Code permission hook for `command` and resolves with its stdout.
function hook(command, sessionId) {
  const child = spawn("a2a", ["hook", "permission", "--agent", "claude"], { env: ENV });
  let out = "";
  child.stdout.on("data", (d) => (out += d));
  child.stdin.end(JSON.stringify({ session_id: sessionId, tool_name: "Bash", tool_input: { command } }));
  return new Promise((resolve) => child.on("close", () => resolve(out)));
}

async function card(text) {
  const item = page.locator("#requests li", { hasText: text });
  for (let i = 0; !(await item.isVisible()); i++) {
    assert.ok(i < 60, `no request after 30 s: ${await page.locator("#status").textContent()}`);
    await page.waitForTimeout(500);
    await page.locator("#refresh").click();
  }
  return item;
}

before(async () => {
  hub = spawn("a2a-hub", ["serve"], { env: ENV, stdio: "ignore" });
  for (let i = 0; ; i++) {
    try {
      if ((await fetch(`${HUB}/healthz`)).ok) break;
    } catch {}
    assert.ok(i < 100, "hub did not start");
    await new Promise((r) => setTimeout(r, 200));
  }
  run("a2a", ["enroll", json("a2a-hub", ["owner", "create", "alice"]).invite, "--name", "laptop-claude"]);
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
  hub?.kill();
  rmSync(WORK, { recursive: true, force: true });
});

test("the page for a browser with no device passes axe at phone and desktop widths", async () => {
  for (const options of [PHONE, DESKTOP]) {
    const context = await browser.newContext(options);
    const p = await context.newPage();
    watch(p);
    await p.goto(`${HUB}/app`);
    await p.locator("#nodevice").waitFor();
    await axe(p, `no device, ${options.viewport.width} px`);
    await context.close();
  }
  assert.deepEqual(errors, []);
});

test("the invite page passes axe and enrolls the browser as a device", async () => {
  phone = await browser.newContext(PHONE);
  page = await phone.newPage();
  watch(page);
  await page.goto(json("a2a-hub", ["owner", "code", "alice"]).invite);
  await page.locator("#invite").waitFor();
  await axe(page, "invite");
  await page.getByRole("button", { name: "Use this browser" }).click();
  await page.locator("#approvals").waitFor();
  await axe(page, "approvals, empty");
  const devices = json("a2a", ["device", "list"]).devices.map((d) => d.deviceName);
  assert.ok(devices.includes("alice.phone"), devices.join(", "));
  // Away mode needs a device with notifications on. Headless Chromium has no push service, so
  // register a stand-in subscription; the hub's push to it fails and is only logged.
  const id = json("a2a", ["device", "list"]).devices.find((d) => d.deviceName === "alice.phone").deviceId;
  run("python3", ["-c", "import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);c.execute('INSERT INTO push_subscriptions VALUES (?,?,?,?,0)',('https://push.invalid/t',sys.argv[2],'k','a'));c.commit()", join(WORK, "hub", "hub.db"), id]);
  run("a2a", ["away", "on"]);
  assert.deepEqual(errors, []);
});

test("approving with a note lets the laptop's command run and hands Claude the note", async () => {
  const answer = hook("git push origin staging", "s1");
  const item = await card("git push origin staging");
  await axe(page, "approvals, one request");
  await item.locator(".note").fill("ok, staging only");
  await item.locator(".approve").click();
  assert.equal(JSON.parse(await answer).hookSpecificOutput.decision.behavior, "allow");
  const after = JSON.parse(run("a2a", ["hook", "--event", "PostToolUse"], JSON.stringify({ session_id: "s1" })));
  assert.match(after.hookSpecificOutput.additionalContext, /ok, staging only/);
  assert.equal(run("a2a", ["hook", "--event", "PostToolUse"], JSON.stringify({ session_id: "s1" })), "");
});

test("denying with a note stops the command and tells the agent why", async () => {
  const answer = hook("rm -rf build", "s2");
  const item = await card("rm -rf build");
  await item.locator(".note").fill("not today");
  await item.locator(".reject").click();
  const { decision } = JSON.parse(await answer).hookSpecificOutput;
  assert.equal(decision.behavior, "deny");
  assert.match(decision.message, /not today/, JSON.stringify(decision));
  assert.deepEqual(errors, []);
});
