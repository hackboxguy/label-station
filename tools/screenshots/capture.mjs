// Capture README screenshots from a running demo instance via the Chrome DevTools Protocol.
//
//   chromium --headless=new --remote-debugging-port=9333 about:blank &
//   node tools/screenshots/capture.mjs http://127.0.0.1:8099 docs/screenshots
//
// Needs Node 22+ (built-in WebSocket/fetch). Emoji need a colour emoji font (e.g. Noto Color Emoji).
import { writeFileSync } from "node:fs";

const [, , base = "http://127.0.0.1:8099", outDir = "docs/screenshots", cdp = "http://127.0.0.1:9333"] = process.argv;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function page(url, { width = 1280, height = 900, mobile = false } = {}) {
  const target = await (await fetch(`${cdp}/json/new?about:blank`, { method: "PUT" })).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener("open", r));
  let id = 0;
  const pending = new Map();
  ws.addEventListener("message", (m) => {
    const d = JSON.parse(m.data);
    if (pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
  });
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: mobile ? 2 : 1, mobile });
  await send("Page.navigate", { url });
  await sleep(2500);
  return {
    js: async (expr) => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true })).result?.result?.value,
    attach: async (selector, path) => {
      const doc = await send("DOM.getDocument", { depth: -1 });
      const q = await send("DOM.querySelector", { nodeId: doc.result.root.nodeId, selector });
      await send("DOM.setFileInputFiles", { nodeId: q.result.nodeId, files: [path] });
    },
    shot: async (name) => {
      const r = await send("Page.captureScreenshot", { format: "png" });
      writeFileSync(`${outDir}/${name}`, Buffer.from(r.result.data, "base64"));
      console.log("wrote", `${outDir}/${name}`);
    },
    close: async () => { ws.close(); await fetch(`${cdp}/json/close/${target.id}`); },
  };
}

const deviceUrl = `${base}/?t=device&hostname=nas-01&model=Fujitsu%20TX1320&mac=901b0eabcd01&serial=YM4K012345&ip=192.168.1.10`;

// Create tab: device label on the Brother's detected 62 mm roll
let p = await page(deviceUrl, { height: 860 });
await p.shot("create.png");
await p.close();

// Create tab on a phone: food label
p = await page(`${base}/?t=food&item=Tomato%20soup&note=2%20portions`, { width: 390, height: 844, mobile: true });
await p.js(`window.scrollTo(0, document.querySelector('.preview-card').offsetTop - 70)`);
await sleep(500);
await p.shot("create-phone.png");
await p.close();

// Create tab: Image / logo label from an SVG icon
p = await page(`${base}/?t=image&caption=Garden%20shed`, { height: 620 });
{
  const { fileURLToPath } = await import("node:url");
  const svg = fileURLToPath(new URL("./house.svg", import.meta.url));
  await p.attach(".img-drop input[type=file]", svg);
  await sleep(2500);
}
await p.shot("image.png");
// ... and its icon library
await p.js(`[...document.querySelectorAll('.img-actions button')].find((b) => b.textContent.startsWith('Icon library')).click()`);
await sleep(1500);
await p.shot("icons.png");
await p.close();

// Batch tab: network devices as barcode labels, with a column mapping
p = await page(`${base}/#batch`, { height: 900 });
const csv = "hostname,model,mac,ip\\nnas-01,Fujitsu,90:1B:0E:AB:CD:01,192.168.1.10\\nesp-kitchen-light,Espressif,48:55:19:17:00:21,192.168.1.21\\ncamera-garden,Reolink,EC:71:DB:00:00:30,192.168.1.30";
await p.js(`(() => {
  const s = document.querySelector('#b-template'); s.value = 'serial'; s.dispatchEvent(new Event('change'));
  const t = document.querySelector('#b-text'); t.value = "${csv}"; t.dispatchEvent(new Event('input'));
})()`);
await sleep(2000);
for (const [field, column] of [["Serial", "mac"], ["Product", "hostname"]]) {
  await p.js(`(() => { for (const l of document.querySelectorAll('#b-map-grid label'))
    if (l.querySelector('span').textContent.startsWith('${field}')) { const s = l.querySelector('select'); s.value = '${column}'; s.dispatchEvent(new Event('change')); } })()`);
  await sleep(1500);
}
await p.shot("batch.png");
await p.close();

// Network tab: scan result with a few devices ticked
p = await page(`${base}/#network`, { height: 1000 });
await p.js(`(() => { const rows = document.querySelectorAll('#n-table tbody tr'); [1, 2, 3].forEach((i) => rows[i]?.click()); })()`);
await sleep(500);
await p.shot("network.png");
await p.close();

// Printers tab
p = await page(`${base}/#printers`, { height: 560 });
await p.shot("printers.png");
await p.close();

// History tab
p = await page(`${base}/#history`, { height: 600 });
await p.shot("history.png");
await p.close();
