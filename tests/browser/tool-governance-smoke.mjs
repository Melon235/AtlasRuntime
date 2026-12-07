/** Real local MCP + human review, existing Workbench SSE and WP1 compatibility. */
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";

const root = process.cwd();
const evidence = resolve(process.env.ATLAS_MCP_BROWSER_OUTPUT || ".pytest_cache/mcp-browser");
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
  const deadline = Date.now() + 25000;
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
  "from atlasos.app.web import create_app",
  "pathlib.Path(sys.argv[1]).parent.joinpath('import.txt').write_text(atlasos.__file__, encoding='utf-8')",
  "sock = socket.socket()",
  "sock.bind(('127.0.0.1', 0))",
  "sock.listen(128)",
  "print(sock.getsockname()[1], flush=True)",
  "app = create_app(runs_root=pathlib.Path(sys.argv[1]), read_only=False, provider='deterministic', sandbox_enabled=False, local_mcp=True)",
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
  async function click(action) {
    await until(()=>evaluate('!!document.querySelector('+JSON.stringify('[data-action="'+action+'"]:not(:disabled)')+')'),action);
    await evaluate('document.querySelector('+JSON.stringify('[data-action="'+action+'"]')+').click()');
    actions.push({action:'clicked',target:action});
  }
  async function runId() { return evaluate("new URL(location.href).searchParams.get('run')"); }
  async function status(id,value) {
    await until(async()=>{
      const data=await (await fetch(service+'/api/workbench/v1/runs/'+id)).json();
      return data.state?.run?.status===value;
    },'backend '+value);
    await until(()=>evaluate("document.querySelector('#obs-content').innerText.includes("+JSON.stringify(value)+")"),'SSE '+value);
  }
  async function launch(scenario) {
    const old=await runId();
    await click('launch-'+scenario);
    return until(async()=>{const id=await runId();return id&&id!==old?id:false;},'new Run');
  }
  function writes(id) {
    const file=join(scratch,'runs',id,'local-mcp-state','writes.jsonl');
    return existsSync(file)?readFileSync(file,'utf8').trim().split(/\r?\n/):[];
  }
  await navigate('/workbench?view=tools');
  await until(()=>evaluate("document.querySelector('[data-action=launch-read]') != null"),'Host MCP config');
  const read=await launch('read');
  await status(read,'completed');
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('mcp_completed')"));
  await screenshot('mcp-read');
  const approved=await launch('write');
  await status(approved,'waiting_approval');
  assert.equal(writes(approved).length,0);
  await screenshot('mcp-waiting-approval');
  assert(await evaluate("document.querySelector('[data-approval]').innerText.includes('Owner approved local task')"));
  assert(await evaluate("document.querySelector('[data-approval]').innerText.includes('Value to write')"));
  await evaluate("document.querySelector('#language').value='zh-CN'; document.querySelector('#language').dispatchEvent(new Event('change'))");
  await until(()=>evaluate("document.querySelector('[data-approval]')?.innerText.includes('待写入内容')"),'Chinese approval');
  await screenshot('mcp-review-zh');
  await evaluate("document.querySelector('#language').value='en-US'; document.querySelector('#language').dispatchEvent(new Event('change'))");
  await until(()=>evaluate("document.querySelector('[data-approval]')?.innerText.includes('Value to write')"),'English approval');
  await evaluate("document.querySelector('[data-approval]').scrollIntoView({block:'center'})");
  await screenshot('mcp-approval-controls');
  await click('approved');
  await status(approved,'completed');
  assert.equal(writes(approved).length,1);
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('APPROVED')"));
  await screenshot('mcp-approved-executed');
  await evaluate("document.querySelector('[data-approval]').scrollIntoView({block:'center'})");
  await screenshot('mcp-approval-result');
  await click('show-trace');
  await until(()=>evaluate("document.querySelectorAll('.mcp-trace-event').length > 0"),'Trace governance');
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('mcp_dispatch')"));
  await screenshot('mcp-trace');
  await navigate('/workbench?view=tools&run='+approved);
  const rejected=await launch('write');
  await status(rejected,'waiting_approval');
  await click('rejected');
  await status(rejected,'failed');
  assert.equal(writes(rejected).length,0);
  assert(await evaluate("document.querySelector('#obs-content').innerText.includes('REJECTED')"));
  assert(!(await evaluate("document.querySelector('#obs-content').innerText.includes('mcp_dispatch')")));
  await screenshot('mcp-rejected-no-dispatch');
  const denied=await launch('denied');
  await status(denied,'failed');
  assert(!(await evaluate("document.querySelector('#obs-content').innerText.includes('mcp_dispatch')")));
  actions.push({action:'actual wire effects checked',read,approved,rejected,denied,write_count:1});
  await navigate('/workbench?view=trace&run=replay-v1-018');
  await loaded('replay-v1-018');
  assert(await evaluate("document.querySelector('.obs-svg-node, .wave-main') != null"));
  await navigate('/workbench?view=context&run=replay-wp0-075&node=capacity-ledger');
  await loaded('replay-wp0-075');
  assert(await evaluate("document.querySelector('.obs-chain').innerText.includes('SDK delivered')"));
  await navigate('/workbench?view=guide');
  await until(()=>evaluate("document.querySelectorAll('.obs-guide-grid .primary').length===4"),'Mode Guide');
  await evaluate("document.querySelector('.obs-guide-grid .primary').click()");
  await until(()=>evaluate("document.querySelector('.obs-svg-node, .wave-main') != null"),'guide replay');
  actions.push({action:'WP1 Trace Context Mode Guide compatibility'});
  await send('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await navigate('/workbench?view=tools&run='+approved);
  await until(()=>evaluate("document.querySelector('[data-action=show-trace]') != null"),'mobile tools');
  assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
  await screenshot('mcp-mobile');
  assert.deepEqual(exceptions,[]);
  assert(requests.every(r=>r.url.startsWith(service+'/')));
  assert(requests.some(r=>r.url.includes('/stream')));
  writeFileSync(join(evidence,'browser-result.json'),JSON.stringify({status:'passed',actions,exceptions,
    local_http_requests:requests.length,run_ids:[read,approved,rejected,denied],write_count:1,
    actual_mcp_stdio:true,provider_requests:0,real_sandbox_operations:0},null,2));
  console.log('Real MCP read, pending/approve exactly once, reject no dispatch, Host deny, SSE, Trace and WP1 compatibility passed.');
} catch(error) {
  writeFileSync(join(evidence,'browser-error.txt'),String(error.stack||error));
  throw error;
} finally {
  writeFileSync(join(evidence,'server.log'),serverErrors);
  socket?.close();chrome?.kill();server.kill();
}
