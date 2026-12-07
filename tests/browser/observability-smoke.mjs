/** Verify WP1 Trace / Context / Guide and normal offline SSE and capture images with local Chromium. */
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";

const root = process.cwd();
const evidence = resolve(process.env.ATLAS_OBSERVABILITY_BROWSER_OUTPUT || ".pytest_cache/observability-browser");
mkdirSync(evidence, {recursive: true});
const scratch = mkdtempSync(join(evidence, "_local-"));
const python = process.env.ATLAS_TEST_PYTHON || join(root, ".venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const browser = [
  process.env.ATLAS_TEST_CHROMIUM,
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/chromium",
].filter(Boolean).find(existsSync);
assert(browser, "Set ATLAS_TEST_CHROMIUM to a local Chromium executable.");

async function until(read, label) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const out = await read();
    if (out) return out;
    await delay(50);
  }
  throw new Error("Timed out waiting for " + label);
}

const server = spawn(python, ["-I", "-B", "-c", [
  "import pathlib, socket, sys, uvicorn",
  "sys.path[:0] = [str(pathlib.Path.cwd() / 'src'), str(pathlib.Path.cwd())]",
  "import asyncio, atlasos",
  "from anycode.types import TextBlock",
  "from tests.helpers.support_graph_coding_tools import ScriptedWorker",
  "from atlasos.app.web import create_app",
  "from atlasos.app.workbench import WorkbenchProfile",
  "class SlowOffline(ScriptedWorker):",
  "    async def chat(self, messages, options):",
  "        await asyncio.sleep(1)",
  "        return await super().chat(messages, options)",
  "def factory(agent): return SlowOffline([TextBlock(text='Offline observed result')], [])",
  "profile = WorkbenchProfile('offline', 'static_dag', 'no_tools', 'Offline browser run', adapter_factory=factory, context_protocol='unified_v1')",
  "pathlib.Path(sys.argv[1]).parent.joinpath('import.txt').write_text(atlasos.__file__, encoding='utf-8')",
  "sock = socket.socket()",
  "sock.bind(('127.0.0.1', 0))",
  "sock.listen(128)",
  "print(sock.getsockname()[1], flush=True)",
  "app = create_app(runs_root=pathlib.Path(sys.argv[1]), read_only=False, provider='deterministic', sandbox_enabled=False, workbench_profiles=(profile,))",
  "uvicorn.Server(uvicorn.Config(app, log_level='warning')).run(sockets=[sock])",
].join("\n"), join(scratch, "runs")], {
  windowsHide: true,
  env: {...process.env, ATLASOS_RUN_LIVE_TESTS: "0", ATLASOS_RUN_LIVE_SANDBOX: "0"},
});
let port = "";
let serverErrors = "";
server.stdout.on("data", (chunk) => { port += chunk; });
server.stderr.on("data", (chunk) => { serverErrors += chunk; });
let chrome;
let socket;
try {
  const service = await until(() => {
    if (server.exitCode !== null) throw new Error(serverErrors);
    return /^\d+$/.test(port.trim()) && "http://127.0.0.1:" + port.trim();
  }, "local replay server");

  await until(async () => {
    try {
      return (await fetch(service + "/api/workbench/v1/observe/runs", {signal: AbortSignal.timeout(1500)})).ok;
    } catch {
      return false;
    }
  }, "read-only replay API readiness");
  chrome = spawn(browser, [
    "--headless=new", "--disable-background-networking", "--disable-component-update",
    "--no-first-run", "--no-default-browser-check", "--disable-gpu",
    "--remote-debugging-port=0", "--user-data-dir=" + join(scratch, "chrome"), "about:blank",
  ], {windowsHide: true, stdio: "ignore"});
  const marker = join(scratch, "chrome", "DevToolsActivePort");
  const debuggerPort = await until(() => existsSync(marker) &&
    readFileSync(marker, "utf8").split(/\r?\n/)[0], "local headless Chrome");
  const targets = await (await fetch("http://127.0.0.1:" + debuggerPort + "/json/list",
    {signal: AbortSignal.timeout(5000)})).json();
  const target = targets.find((item) => item.type === "page");
  assert(target);
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((done, fail) => {
    const timer = setTimeout(() => fail(new Error("Chromium WebSocket timed out.")), 5000);
    socket.addEventListener("open", () => { clearTimeout(timer); done(); }, {once: true});
    socket.addEventListener("error", () => {
      clearTimeout(timer); fail(new Error("Chromium WebSocket failed."));
    }, {once: true});
  });

  let sequence = 0;
  const pending = new Map();
  const requests = [];
  const exceptions = [];
  socket.addEventListener("message", ({data}) => {
    const msg = JSON.parse(data);
    if (msg.method === "Network.requestWillBeSent" && /^https?:/.test(msg.params.request.url)) {
      requests.push(msg.params.request);
    }
    if (msg.method === "Runtime.exceptionThrown") exceptions.push(msg.params.exceptionDetails.text);
    const handler = pending.get(msg.id);
    if (handler) {
      pending.delete(msg.id);
      clearTimeout(handler.timer);
      if (msg.error) handler.reject(new Error(msg.error.message));
      else handler.resolve(msg.result);
    }
  });
  function send(method, params = {}) {
    const id = ++sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error("Chromium CDP command timed out: " + method));
      }, 12000);
      pending.set(id, {resolve, reject, timer});
      socket.send(JSON.stringify({id, method, params}));
    });
  }
  async function evaluate(expression) {
    const result = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
    return result.result.value;
  }

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Page.addScriptToEvaluateOnNewDocument", {source:"localStorage.setItem('atlas.workbench.language', 'en-US')"});
  await send("Network.enable");
  await send("Emulation.setDeviceMetricsOverride", {
    width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false,
  });

  const actions = [];
  async function navigate(path) {
    await send("Page.navigate", {url: service + path});
    await until(() => evaluate("document.readyState === 'complete'"), path);
  }
  async function loaded(id) {
    await until(() => evaluate("document.querySelector('#obs-content')?.dataset.run === " +
      JSON.stringify(id)), "run " + id);
    assert.equal(await evaluate("document.querySelector('#obs-error').hidden"), true);
  }
  async function screenshot(name) {
    const picture = await send("Page.captureScreenshot", {format:"png"});
    writeFileSync(join(evidence, name + ".png"), Buffer.from(picture.data, "base64"));
    actions.push({action:"screenshot", name});
  }
  await navigate("/workbench");
  assert(await evaluate("document.querySelector('#wb-overview').hidden === false"));
  actions.push({action:"opened existing Overview"});
  assert(await evaluate("document.querySelectorAll('.start-cards button').length===5"));
  await screenshot("overview-en");
  for (const id of ["replay-v1-048","replay-wp0-075","replay-v1-004","replay-v1-018",
    "replay-phase6-075","replay-wp0-078","replay-v1-050","replay-v2-008","replay-v1-007","replay-v2-003"]) {
    await navigate("/workbench?view=trace&run=" + id);
    await loaded(id);
    const body = await evaluate("document.querySelector('#observability').innerText");
    if(id==='replay-v1-048') {
      await evaluate("document.querySelector('.obs-run-summary .compact-identity').open=true");
      const identity=await evaluate("document.querySelector('.obs-run-summary .compact-identity code').textContent");
      assert(identity.startsWith('f6-') && identity.length>30);
      await evaluate("[...document.querySelectorAll('.obs-graph button')].find(b=>b.textContent==='Zoom in').click()");
      assert.equal(await evaluate("document.querySelector('.obs-graph svg').style.width"),'120%');
      await evaluate("[...document.querySelectorAll('.obs-graph button')].find(b=>b.textContent==='Fit').click()");
      assert.equal(await evaluate("document.querySelector('.obs-graph svg').style.width"),'100%');
    }
    if(id==='replay-v1-018') {
      assert.equal(await evaluate("document.querySelectorAll('.worker-wave').length"),2);
      assert.equal(await evaluate("document.querySelectorAll('.wave-workers [data-node]').length"),3);
      assert(await evaluate("document.querySelector('.worker-wave').innerText.includes('Observed overlap')"));
    }
    assert(body.includes("Historical Replay"));
    assert(body.includes("Unknown"));
    await evaluate("document.querySelector('.obs-svg-node, .wave-workers [data-node], .wave-main').dispatchEvent(new MouseEvent('click',{bubbles:true}))");
    assert(await evaluate("document.querySelector('.obs-node-detail').innerText.includes('Inspect this node')"));
    actions.push({action:"opened trace and selected actual node", id});
    if (["replay-v1-048","replay-wp0-075","replay-v1-004","replay-v1-018","replay-v2-008"].includes(id))
      await screenshot(id);
  }
  await navigate("/workbench?view=context&run=replay-wp0-075&node=capacity-ledger");
  await loaded("replay-wp0-075");
  assert(await evaluate("document.querySelectorAll('.obs-context-ref').length === 2"));
  assert(await evaluate("document.querySelector('.obs-chain').innerText.includes('SDK delivered')"));
  const publicText = await evaluate("document.querySelector('#obs-content').innerText");
  assert(publicText.includes("Host granted") && publicText.includes("Technical identity"));
  await screenshot("context-delivery");
  await evaluate("[...document.querySelectorAll('.obs-flow button')].find(b=>b.textContent==='capacity-ledger').click()");
  assert(await evaluate("document.querySelector('#obs-title').textContent === 'Agent Trace Analyzer'"));
  await evaluate("[...document.querySelectorAll('.obs-node-detail button')].find(b=>b.textContent.includes('Context')).click()");
  assert(await evaluate("document.querySelector('#obs-node').value === 'capacity-ledger'"));
  await evaluate("document.querySelector('#obs-request').value='2'; document.querySelector('#obs-request').dispatchEvent(new Event('change'))");
  assert(await evaluate("document.querySelectorAll('.obs-context-ref').length === 2"));
  assert(await evaluate("document.querySelectorAll('.obs-input-row').length === 2"));
  actions.push({action:"request-scoped Context selection", request_id:"2"});
  actions.push({action:"Context to Trace preserves run and node"});
  await navigate("/workbench?view=context&run=replay-wp0-078");
  await loaded("replay-wp0-078");
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('遗漏 audit')"));
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('Not captured')"));
  await screenshot("context-model-omission");
  await navigate("/workbench?view=guide");
  await until(() => evaluate("document.querySelectorAll('.obs-guide-grid .obs-card').length === 4"), "Mode Guide");
  await screenshot("mode-guide");
  assert(await evaluate("document.querySelector('.obs-guide').innerText.includes('Known workflow')"));
  assert(await evaluate("!/[\\u4e00-\\u9fff]/.test([...document.querySelectorAll('.obs-guide p,.obs-guide li,.obs-guide td')].map(e=>e.innerText).join(''))"));
  await evaluate("document.querySelector('#language').value='zh-CN'; document.querySelector('#language').dispatchEvent(new Event('change'))");
  await until(()=>evaluate("document.querySelector('.obs-guide')?.innerText.includes('已知流程')"), "Chinese guide");
  await screenshot("mode-guide-zh");
  await evaluate("document.querySelector('#language').value='en-US'; document.querySelector('#language').dispatchEvent(new Event('change'))");
  await until(()=>evaluate("document.querySelector('.obs-guide')?.innerText.includes('Known workflow')"), "English guide");
  for (let i = 0; i < 4; i++) {
    await navigate("/workbench?view=guide");
    await until(() => evaluate("document.querySelectorAll('.obs-guide-grid .primary').length === 4"), "guide links");
    await evaluate("document.querySelectorAll('.obs-guide-grid .primary')[" + i + "].click()");
    await until(() => evaluate("document.querySelector('#obs-title').textContent === 'Agent Trace Analyzer' && document.querySelector('.obs-svg-node, .wave-main') != null"), "guide replay");
    actions.push({action:"guide opens readonly example", modeIndex:i});
  }

  // This explicit POST starts only an OFFLINE scripted Workbench run.
  const start = await evaluate("fetch('/api/workbench/v1/runs', {method:'POST'," +
    "headers:{'Content-Type':'application/json'},body:JSON.stringify({mode:'static_dag'," +
    "task_type:'no_tools',profile_id:'offline',goal:'Offline product event verification'" +
    "})}).then(async r=>{if(!r.ok)throw Error(await r.text());return r.json()})");
  await navigate("/workbench?view=trace&run=" + start.run_id);
  await loaded(start.run_id);
  await until(() => evaluate("document.querySelector('#obs-content').innerText.includes('Deterministic Execution')"), "offline source");
  await until(() => evaluate("document.querySelector('#obs-content').innerText.includes('completed') && document.querySelector('#obs-content').innerText.includes('observations.updated')"), "normal SSE terminal");
  await screenshot("normal-offline-sse");
  actions.push({action:"normal offline run updated via existing SSE", run_id:start.run_id});
  assert(await evaluate("!document.querySelector('#obs-content').innerText.includes('Historical Replay')"));
  await send("Emulation.setDeviceMetricsOverride", {width:390,height:844,deviceScaleFactor:1,mobile:true});
  await navigate("/workbench?view=context&run=replay-wp0-075");
  await loaded("replay-wp0-075");
  assert(await evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"));
  await screenshot("context-mobile");
  assert.deepEqual(exceptions, []);
  assert(requests.every(r=>r.url.startsWith(service + "/")));
  assert.equal(requests.filter(r=>r.method !== "GET").length, 1);
  writeFileSync(join(evidence, "browser-result.json"), JSON.stringify({
    status:"passed", actions, exceptions, local_http_requests:requests.length,
    offline_submissions:1, historical_reexecution:0, provider_requests:0, real_sandbox_operations:0,
  }, null, 2));
  console.log("Trace / Context / Guide, 10 real Replays, node links, mobile, offline Run + SSE passed.");
} finally {
  socket?.close();
  chrome?.kill();
  server.kill();
}
