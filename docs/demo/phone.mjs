// Drives /app on a phone-sized browser for the README: enrolls the browser as alice.phone, waits
// for the laptop's permission request, approves it with a note, and saves screenshots and a video.
// Run by record-phone.sh; needs Playwright (npm i -g playwright && npx playwright install chromium).
const { chromium } = await import(process.env.PLAYWRIGHT ?? "playwright"); // global installs: set PLAYWRIGHT
import { writeFileSync } from "node:fs";

const [link, out] = process.argv.slice(2);
const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 390, height: 760 },
  deviceScaleFactor: 2,
  isMobile: true,
  hasTouch: true,
  colorScheme: "dark",
  recordVideo: { dir: `${out}/video`, size: { width: 390, height: 760 } },
});
const page = await context.newPage();
await page.goto(link);
await page.waitForTimeout(800);
await page.getByRole("button", { name: "Use this browser" }).click();
await page.locator("#approvals").waitFor();
writeFileSync(`${out}/phone-ready`, "");
const card = page.locator("#requests li").first();
for (let i = 0; !(await card.isVisible()); i++) {
  if (i > 60) throw new Error(`no request after 30 s: ${await page.locator("#status").textContent()}`);
  await page.waitForTimeout(500);
  await page.locator("#refresh").click();
}
await page.waitForTimeout(1200);
await page.screenshot({ path: `${out}/phone-approval.png` });
await page.locator(".note").first().pressSequentially("ok, staging only", { delay: 60 });
await page.waitForTimeout(600);
await card.locator(".approve").click();
await page.waitForTimeout(1500);
await context.close();
await browser.close();
