/* Read-only Trace/Context/Guide plus Host-controlled tool view. Shared Workbench SSE. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const ui = window.AtlasProduct;
  const api = "/api/workbench/v1/observe";
  const modeNames = {static_dag:"Static DAG", planned_dag:"Planned DAG",
    main_direct:"Main-driven Direct", main_dynamic:"Main-driven Dynamic"};
  const labels = {yes:"已核验", no:"未满足", unknown:"Unknown", na:"N/A", not_captured:"Not captured"};
  const sourceNames = {historical_replay:"Historical Replay · 真实归档",
    offline_substitute:"Deterministic Execution · no real Provider", normal_run:"Workbench run · Provider provenance unknown"};
  const params = new URLSearchParams(location.search);
  let view = params.get("view") || "overview", selected = params.get("node") || "";
  let selectedRequest = params.get("request") || "";
  let runId = params.get("run") || "", data = null, list = [], stream = null, token = 0;
  let guide = null, normalSelection = null, busy = false, refreshNeeded = false;
  let pendingEvents = [];
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = ui.text(text);
    if (cls) node.className = cls;
    return node;
  };
  const show = (value) => value == null ? "Unknown" : typeof value === "object" ?
    Array.isArray(value) ? value.map(show).join(", ") || "无" : JSON.stringify(value) : String(value);
  function button(text, action, cls) {
    const b = el("button", text, cls); b.type = "button"; b.onclick = action; return b;
  }
  function block(title, cls = "") {
    const n = el("section", null, "obs-card " + cls); n.append(el("h2", title)); return n;
  }
  function fields(values) {
    return ui.fields(values);
  }
  function source(value) { return el("small", "来源 · " + show(value), "obs-source"); }
  function disclosure(title, content, open = false) {
    const d = el("details"); d.open = open; d.append(el("summary", title), content); return d;
  }
  async function get(url) {
    const res = await fetch(url, {cache:"no-store"});
    if (!res.ok) throw new Error("只读 API " + res.status + " · 数据不可用");
    return res.json();
  }
  function error(e) { $("obs-error").hidden = false; $("obs-error").textContent = e.message; }
  function url() {
    const q = new URLSearchParams();
    if (view !== "overview") q.set("view", view);
    if (runId) q.set("run", runId);
    if (selected) q.set("node", selected);
    if (selectedRequest) q.set("request", selectedRequest);
    history.replaceState(null, "", location.pathname + (q.size ? "?" + q : ""));
  }
  async function switchView(next) {
    view = ["trace","context","guide","tools"].includes(next) ? next : "overview";
    $("wb-overview").hidden = view !== "overview";
    $("observability").hidden = view === "overview";
    $("obs-picker").hidden = view === "guide";
    $("obs-title").textContent = ui.text({trace:"Agent Trace Analyzer", context:"Context Inspector",
      guide:"Mode Guide",tools:"MCP Tools & Human Review"}[view] || "Workbench");
    for (const b of document.querySelectorAll("#product-nav button")) {
      b.setAttribute("aria-current", b.dataset.view === view ? "page" : "false");
    }
    if (view === "overview") { stream?.close(); url(); return; }
    if (view === "guide") {
      stream?.close();
      try { guide ||= await get(api + "/guide"); renderGuide(); } catch (e) { error(e); }
    } else {
      if (!runId && normalSelection) { runId = normalSelection.runId; selected = normalSelection.nodeId || ""; }
      if (!list.length) await catalog();
      if (runId && (!data || data.id !== runId)) await open(runId);
      else render();
    }
    url();
  }
  async function catalog() {
    $("obs-error").hidden = true;
    try {
      const out = await get(api + "/runs"); list = out.items;
      $("obs-run").replaceChildren(el("option", "选择运行…"));
      $("obs-run").firstChild.value = "";
      for (const r of list) {
        const o = el("option", (r.source_kind === "historical_replay" ? "Replay · " : "Run · ") +
          r.title + " · " + (modeNames[r.mode] || "Unknown"));
        o.value = r.id; $("obs-run").append(o);
      }
      $("obs-run").value = runId;
    } catch (e) { error(e); }
  }
  async function open(id) {
    if (!id) return;
    const mine = ++token; runId = id; stream?.close(); stream = null;
    pendingEvents = [];
    $("obs-error").hidden = true;
    $("obs-connection").textContent = ui.text("加载中…");
    $("obs-content").replaceChildren(el("p", "正在读取受控运行记录…", "obs-empty"));
    try {
      const out = await get(api + "/runs/" + encodeURIComponent(id));
      if (mine !== token) return;
      data = out;
      if (!data.nodes.some(n => n.node_id === selected)) selected = "";
      if (!data.requests.some(r => r.request_id === selectedRequest &&
        (!selected || r.node_id === selected))) selectedRequest = "";
      $("obs-run").value = id;
      render(); url();
      if (data.source_kind !== "historical_replay" && data.history_kind === "journal") {
        await liveHistory(mine);
        if (mine === token && !["completed","failed","cancelled","interrupted"].includes(data.status)) connect(mine);
      }
    } catch (e) { if (mine === token) { data = null; error(e); $("obs-connection").textContent = ui.text("读取失败"); } }
  }
  async function liveHistory(mine) {
    try {
      const out = await get("/api/workbench/v1/runs/" + encodeURIComponent(runId) + "/replay?limit=200");
      if (mine !== token) return;
      data.timeline = out.events.map(e => ({label:e.event_type + " · " + e.source,
        at:e.occurred_at || e.recorded_at, source:e.event_id,
        timestamp_basis:e.occurred_at ? "event" : "journal recorded time"}));
      if (out.next_after) data.limitations.push("时间线仅展示本次读取的前 200 条；完整事件仍在原 Replay API。");
      render();
    } catch (e) { error(e); }
  }
  function connect(mine) {
    stream = new EventSource("/api/workbench/v1/runs/" + encodeURIComponent(runId) +
      "/stream?after=" + encodeURIComponent(data.cursor));
    $("obs-connection").textContent = ui.text("SSE · 连接中");
    stream.onopen = () => { if (mine === token) $("obs-connection").textContent = ui.text("SSE · 已连接"); };
    stream.addEventListener("workbench", async (event) => {
      if (mine !== token) return;
      const message = JSON.parse(event.data);
      if (message.run_id !== data.run_id) { stream.close(); error(new Error("Run identity mismatch")); return; }
      refreshNeeded = true;
      pendingEvents.push(message);
      if (busy) return;
      busy = true;
      try {
        while (refreshNeeded && mine === token) {
          refreshNeeded = false;
          const arrived = pendingEvents.splice(0);
          const out = await get(api + "/runs/" + encodeURIComponent(runId));
          if (mine !== token) break;
          const timeline = data.timeline || [];
          data = out; data.timeline = timeline;
          data.timeline.push(...arrived.map(e=>({label:e.event_type, at:e.occurred_at || e.recorded_at,
            source:e.event_id, timestamp_basis:"journal observation"})));
          render();
          if (["completed","failed","cancelled","interrupted"].includes(data.status)) {
            stream?.close(); $("obs-connection").textContent = ui.text("SSE · 终态已保存");
          }
        }
      } catch (e) { error(e); } finally { busy = false; }
    });
    stream.addEventListener("reset", () => { stream.close(); error(new Error("游标失效，请刷新运行记录。")); });
    stream.onerror = () => { if (mine === token) $("obs-connection").textContent = ui.text("SSE · 连接中断 / 重连"); };
  }
  function selectNode(id) { selected = id; selectedRequest = ""; url(); render(); }
  function runHeader() {
    const n = block(data.title, "obs-run-summary");
    const badge = el("span", sourceNames[data.source_kind] || data.source_kind, "obs-badge");
    n.prepend(badge);
    if(data.source_kind === "historical_replay")n.append(el("small","Original evidence text","muted"));
    const started = data.nodes.filter(x => x.started === true).length;
    n.append(fields({"Run":data.run_id, "Task":data.task_id, "Mode":modeNames[data.mode],
      "状态":data.status, "实际启动节点（有证据）":started,
      "模型请求记录":data.request_count === undefined ? data.requests.length : data.request_count,
      "Duration":data.resources.duration_ms,
      "输入 / 输出 Token":[data.resources.prompt_tokens, data.resources.completion_tokens],
      "标准化 USD":data.resources.standardized_usd, "实际账单":"Unknown"}));
    n.append(disclosure("身份、证据范围与缺档", fields({Execution:data.execution,
      Config:data.config, Binding:data.binding, "批次":data.batch_status,
      "限制":data.limitations, "原件索引":data.sources})));
    return n;
  }
  function render() {
    if (view === "overview" || view === "guide") return;
    if (view === "tools") {
      window.AtlasToolGovernance?.mount($("obs-content"),data,async(id)=>{await catalog();await open(id);},()=>switchView("trace"));
      return;
    }
    $("obs-node").replaceChildren(el("option", "全部节点")); $("obs-node").firstChild.value = "";
    if (!data) { $("obs-content").replaceChildren(el("p", "选择一个正常运行或真实 Replay。缺失字段显示 Unknown。", "obs-empty")); return; }
    for (const n of data.nodes) { const o = el("option", n.title || n.node_id); o.value = n.node_id; $("obs-node").append(o); }
    $("obs-node").value = selected;
    $("obs-request").replaceChildren(el("option", "全部请求"));
    $("obs-request").firstChild.value = "";
    for (const req of data.requests.filter(r=>!selected || r.node_id===selected)) {
      const o=el("option", req.request_id+" · "+req.role+" · "+req.status);
      o.value=req.request_id; $("obs-request").append(o);
    }
    $("obs-request").value = selectedRequest;
    $("obs-connection").textContent = ui.text(data.source_kind === "historical_replay" ? "只读归档 · 不订阅 SSE" : "Workbench Journal");
    $("obs-content").replaceChildren(runHeader(), view === "context" ? contextPanel() : tracePanel());
    $("obs-content").dataset.run = data.id;
  }
  function tracePanel() {
    const root = el("div", null, "obs-trace-layout"), main = el("div"), side = el("aside", null, "obs-node-detail");
    if (data.source_kind !== "historical_replay" && /^wb-[a-f0-9]{24}$/.test(data.run_id)) {
      main.append(window.WorkbenchResult.panel(data.run_id, data.status));
    }
    const graph = block("执行关系");
    if (data.mode === "planned_dag") {
      const steps = el("div", null, "obs-pipeline");
      for (const [name, value] of [["Planner / Proposal",data.plan.proposal_ir_valid ?? data.plan.state],
        ["Host admission",data.plan.proposal_accepted ?? data.plan.state],
        ["Compile / Freeze",data.plan.plan_digest ? "frozen" : "Unknown"],
        ["Worker DAG",data.nodes.filter(n => n.role === "worker" && n.started).length],
        ["Final Oracle",data.verification.oracle]]) steps.append(el("div", name + " · " + show(value)));
      graph.append(steps, source("plan_evidence / frozen plan; nodes require actual execution evidence"));
    }
    if (data.mode === "main_direct") {
      graph.append(el("p", "单 Main 原生循环 → 模型 / 工具轮次 → 最终结果。没有 Worker 或委派波次。"));
    }
    if (data.mode === "main_dynamic") {
      graph.append(el("p", data.rounds.length ? "Main 提案 → Router 决策 → 实际 Worker → Main 后续决策" :
        "未记录 Worker 委派。Main 直接路径；不生成虚构 Worker。"));
      graph.append(dynamicWaves());
      for (const w of data.rounds) graph.append(disclosure("轮次 " + w.round_id + " · " + show(w.decision),
        fields({"实际 Worker":w.workers, "实际重叠证据":w.actual_overlap, "准入原因":w.reason_codes, "来源":w.source}), true));
    }
    if(data.mode !== "main_dynamic") graph.append(graphView());
    graph.append(el("p", "蓝色实线：执行依赖　紫色虚线：内容绑定　金色点线：实际委派　灰色虚框：未执行 / 尚无启动证据", "muted"));
    const relations = el("div", null, "obs-relations");
    for (const e of data.edges) relations.append(el("p", (e.kind === "binding" ? "正文 " : e.kind === "delegation" ? "委派 " : "依赖 ") +
      show(e.source_node) + " → " + show(e.target_node) + (e.input_slot ? " / " + e.input_slot : ""),
    e.kind === "binding" ? "binding" : ""));
    graph.append(disclosure("依赖与内容绑定明细", relations));
    main.append(graph, diagnostics(), governance(), timeline());
    const node = data.nodes.find(n => n.node_id === selected);
    side.append(nodeDetails(node));
    root.append(main, side); return root;
  }
  function graphView() {
    const wrap = el("div", null, "obs-graph");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const nodes = data.nodes, width = 750, positions = new Map();
    const levels = new Map();
    for (const n of nodes) levels.set(n.node_id, n.role === "planner" ? 0 : Number(n.round || n.wave_level || 0) + (data.mode === "planned_dag" ? 1 : 0));
    for (let i = 0; i < nodes.length; i++) for (const e of data.edges) {
      if (levels.has(e.source_node) && levels.has(e.target_node) && e.source_node !== e.target_node) {
        levels.set(e.target_node, Math.min(nodes.length, Math.max(levels.get(e.target_node), levels.get(e.source_node) + 1)));
      }
    }
    const groups = new Map();
    for (const n of nodes) { const l = levels.get(n.node_id); if (!groups.has(l)) groups.set(l, []); groups.get(l).push(n); }
    let y = 24;
    for (const [, group] of [...groups].sort((a,b) => a[0]-b[0])) {
      group.forEach((n,i) => positions.set(n.node_id, {x:20+i*(710/group.length), y, w:Math.min(320,690/group.length)})); y += 105;
    }
    svg.setAttribute("viewBox", "0 0 " + width + " " + Math.max(140,y));
    svg.setAttribute("role","img"); svg.setAttribute("aria-label","执行依赖与内容绑定图");
    function shape(tag, attrs) { const e = document.createElementNS(svg.namespaceURI, tag);
      for (const [k,v] of Object.entries(attrs)) e.setAttribute(k,String(v)); return e; }
    for (const e of data.edges) {
      const a=positions.get(e.source_node), b=positions.get(e.target_node); if (!a||!b) continue;
      svg.append(shape("path",{d:"M"+(a.x+a.w/2)+","+(a.y+68)+" L"+(b.x+b.w/2)+","+b.y,
        class:e.kind === "binding" ? "obs-binding-line": e.kind === "delegation" ? "obs-delegation-line":"obs-exec-line"}));
    }
    for (const n of nodes) {
      const p=positions.get(n.node_id), g=shape("g",{tabindex:0,role:"button",
        "aria-label":n.node_id+" "+n.state,"data-node":n.node_id,
        class:"obs-svg-node "+(n.started === true ? "started":"unstarted")+(selected === n.node_id ? " selected":"")});
      g.append(shape("rect",{x:p.x,y:p.y,width:p.w,height:68,rx:8}));
      const title=shape("text",{x:p.x+12,y:p.y+25}); title.textContent=(n.title||n.node_id).slice(0,30);
      const state=shape("text",{x:p.x+12,y:p.y+49,class:"obs-svg-state"}); state.textContent=n.role+" · "+show(n.state);
      g.append(title,state); g.onclick=()=>selectNode(n.node_id);
      g.onkeydown=(e)=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();selectNode(n.node_id);}}; svg.append(g);
    }
    const controls=el("div",null,"product-nav");let zoom=1;
    const scale=()=>{svg.style.width=(zoom*100)+"%";};
    controls.append(button("Zoom out",()=>{zoom=Math.max(.7,zoom-.2);scale();}),button("Fit",()=>{zoom=1;scale();}),button("Zoom in",()=>{zoom=Math.min(3,zoom+.2);scale();}));
    wrap.append(controls,svg); return wrap;
  }
  function dynamicWaves() {
    const root=el("div",null,"dynamic-waves");
    root.append(el("small","Logical handoff order; repeated Main cards select the same Agent, not new Agents.","muted"));
    const main=data.nodes.find(n=>n.role==="main");
    const mainButton=(label)=>{const b=button(label,()=>main&&selectNode(main.node_id),"wave-main");b.disabled=!main;return b;};
    root.append(mainButton("Main decision"));
    for(const round of data.rounds) {
      const wave=el("section",null,"worker-wave");wave.dataset.round=round.round_id;
      wave.append(el("strong",ui.text("Actual worker wave")+" · "+round.round_id+" · "+show(round.decision)));
      const nodes=data.nodes.filter(n=>n.started===true && round.workers.includes(n.node_id));
      const workers=el("div",null,"wave-workers");
      for(const n of nodes){const b=button((n.title||n.node_id)+" · "+ui.text(n.state),()=>selectNode(n.node_id));b.dataset.node=n.node_id;workers.append(b);}
      if(!nodes.length)workers.append(el("p","No workers started"));
      wave.append(workers,el("small",round.actual_overlap===true ? "Observed overlap":"Concurrency not captured"));
      root.append(wave,mainButton("Return to Main"));
    }
    return root;
  }
  function nodeDetails(n) {
    const card=block(n ? n.title || n.node_id : "节点详情");
    if (!n) { card.append(el("p","点击执行图中的节点，查看请求、工具与上下文。")); return card; }
    const requests=data.requests.filter(r=>r.node_id===n.node_id);
    card.append(fields({Node:n.node_id,Agent:n.worker_id,Role:n.role,State:n.state,
      "有启动证据":n.started,Objective:n.objective,"失败原因":n.reason_code,"输出摘要":n.output_digest,
      "前驱":data.edges.filter(e=>e.target_node===n.node_id).map(e=>e.source_node),
      "后继":data.edges.filter(e=>e.source_node===n.node_id).map(e=>e.target_node),
      "请求记录":data.request_count === null ? null : requests.length,
      "工具授权":n.granted_tools,"读路径":n.read_paths,"写路径":n.write_paths}));
    card.append(source(n.source),button("查看此节点 Context →",()=>switchView("context"),"primary"));
    for(const r of requests) card.append(requestCard(r));
    const calls=(data.actions.calls||[]).filter(c=>[c.node_id,c.worker_id].includes(n.node_id));
    card.append(disclosure("实际工具操作 · "+calls.length,fields(Object.fromEntries(calls.map((c,i)=>[i+1,c])))));
    return card;
  }
  function requestCard(r) {
    const c=el("div",null,"obs-request");
    c.append(fields({"Request":r.request_id,"状态":r.status,"角色":r.role,
      "输入 / 输出 Token":[r.input_tokens,r.output_tokens],"Cache hit / miss":[r.cache_hit_tokens,r.cache_miss_tokens],
      "Duration":r.duration_ms,"标准化 USD":r.standardized_usd,"传输证据":r.evidence_type,
      "SDK 正文":r.sdk_body,"Provider response":r.provider_response_id}),source(r.source));
    c.append(button("查看请求输入结构 →",()=>{
      selected=r.node_id; selectedRequest=r.request_id; switchView("context");
    }));
    return disclosure("Request "+r.request_id+" · "+show(r.status),c);
  }
  function diagnostics() {
    const c=block("异常定位与证据边界");
    if (!data.diagnostics.length) c.append(el("p","未登记确定性异常归因。最终结果不用于反推完整因果链。","muted"));
    for(const d of data.diagnostics) { const n=el("div",null,"obs-diagnostic");
      n.append(el("strong",d.stage+" · "+d.owner),el("p",d.summary),source(d.source));c.append(n); }
    c.append(fields({"Public Tests":data.verification.public,"Independent Oracle":data.verification.oracle,
      "产物 / 机制":data.mechanism,"业务失败码":data.verification.reason}));
    return c;
  }
  function governance() {
    const c=block("工具、补丁与 Sandbox");
    if (data.governance?.events?.length) {
      c.append(el("p","MCP / 人工审批：批准不等于执行成功；dispatch 之前的拒绝不是工具执行。"));
      for(const e of data.governance.events) c.append(el("p",[e.at,e.kind,e.tool_id,e.state,e.reason,e.effect_state].filter(Boolean).join(" · "),"mcp-trace-event"));
      c.append(button("打开工具与审批",()=>switchView("tools")));
    }
    c.append(el("p","封存 ≠ 业务正确；Public Tests ≠ Independent Oracle。Unknown 不等于已回收。","muted"),
      disclosure("查看治理记录",fields({"工具操作":data.actions.calls,"单 Writer 合同":data.actions.expected_writers,
        "补丁封存":data.actions.seal,"Sandbox":data.sandbox,"未发送请求":data.denials})));
    return c;
  }
  function timeline() {
    const c=block("事件时间线"),ol=el("ol",null,"obs-timeline");
    if(!data.timeline.length)c.append(el("p","Not captured · 没有事件时间线。"));
    for(const e of data.timeline) { const li=el("li");
      const time=el("time",e.at?ui.time(e.at):"逻辑顺序 · 无时间戳");time.title=e.at||"";
      li.append(time,el("span",e.label),source(e.source));
      if(e.node_id)li.append(button("节点",()=>selectNode(e.node_id)));ol.append(li); }
    c.append(ol);return c;
  }
  function contextPanel() {
    const root=el("div",null,"obs-context-layout"), refs=data.context.filter(c=>
      (!selected||c.consumer===selected) && (!selectedRequest||c.request_id===selectedRequest));
    const refsBox=block("ContextBlock / ContextRef · "+refs.length);
    refsBox.append(el("p","五个阶段分别核验。正文摘要存在不能代替授权或 SDK 送达；Main 原生历史与 Context Plane 分开显示。","muted"));
    if(!refs.length)refsBox.append(el("p",data.mode==="main_direct" ? "N/A · Direct 的原生 Main 历史不伪装成 ContextBlock。请求结构见下方。" :
      "Unknown / Not published · 此范围没有允许公开的 Context 引用记录。","obs-empty"));
    for(const c of refs) {
      const card=el("article",null,"obs-context-ref");card.dataset.ref=c.ref_id;
      card.append(el("h3",c.kind+" → "+c.consumer),fields({Source:c.producer||c.kind,Consumer:c.consumer,Required:c.required}));
      const chain=el("div",null,"obs-chain");
      for(const [key,title] of [["requested","Requested"],["granted","Host granted"],["resolved","Resolved"],
        ["rendered","Rendered"],["sdk_delivered","SDK delivered"]]) {
        const st=c.stages[key]||{state:"unknown"};
        const n=el("div",null,"obs-stage "+st.state);n.append(el("strong",title),el("span",labels[st.state]||st.state),
          source(st.source)); chain.append(n);
      }
      card.append(chain,disclosure("Technical identity",fields({Block:c.block_id,Ref:c.ref_id,Scope:c.scope,Version:c.version,Digest:c.digest,
        Producer:c.producer,Consumer:c.consumer,Required:c.required,"Bytes":c.bytes,
        "Render 顺序":c.render_order,"生命周期":c.lifecycle,"正文访问":c.body_access,
        "关联 Request":c.request_id,"渲染整体与 SDK 摘要匹配":c.whole_render_matches_sdk})));
      const flow=el("div",null,"obs-flow");
      flow.append(el("span",c.producer|| (c.kind==="fixed_evidence" ? "Public source / Evidence Handle":"Unknown producer")),
        el("span","→ ContextBlock → ContextRef →"),button(c.consumer,()=>{selected=c.consumer;selectedRequest="";switchView("trace");}));
      if(c.producer&&data.nodes.some(n=>n.node_id===c.producer))flow.prepend(button("查看来源节点",()=>{selected=c.producer;selectedRequest="";switchView("trace");}));
      card.append(flow,el("p",c.diagnostic),source(c.source));
      if(c.body != null) card.append(disclosure("允许公开的固定资料正文",el("pre",c.body)));
      else card.append(el("p","正文未公开；不提供原始私有消息下载。","muted"));
      refsBox.append(card);
    }
    const input=block("实际请求输入结构");
    input.append(el("p","按归档消息顺序展示角色与 UTF-8 字节。不是 Token 分账；不重建缺失 SDK 原文。","muted"));
    for(const req of data.requests.filter(r=>(!selected||r.node_id===selected) &&
      (!selectedRequest||r.request_id===selectedRequest))) {
      const n=el("div");n.append(requestCard(req));
      if(!req.input_sections.length)n.append(el("p","Not captured · SDK 消息结构未保存。"));
      for(const section of req.input_sections)n.append(el("p","#"+section.order+" · "+section.role+" · "+
        section.kind+" · "+section.bytes+" bytes","obs-input-row"));
      input.append(n);
    }
    root.append(refsBox,input,diagnostics());return root;
  }
  function renderGuide() {
    const original=guide; if(ui.english() && guide.en)guide={...guide,...guide.en,modes:guide.modes.map(m=>({...m,...m.en}))};
    const root=el("div",null,"obs-guide");root.append(el("p",guide.intro,"obs-lead"));
    const rules=block("从任务结构出发");for(const rule of guide.rules)rules.append(el("p",rule));root.append(rules);
    const table=el("table"),head=el("tr");head.append(el("th","比较维度"));
    for(const m of guide.modes)head.append(el("th",m.name));table.append(head);
    for(const [key,label] of Object.entries({decomposition:"任务分解",topology:"拓扑确定",planner:"额外 Planner",
      dynamic:"运行时委派",repeat:"重复任务",context:"上下文交付",cost:"协调成本"})) {
      const tr=el("tr");tr.append(el("th",label));for(const m of guide.modes)tr.append(el("td",m[key]));table.append(tr);
    }
    const scroll=el("div",null,"obs-table-scroll");scroll.append(table);root.append(scroll);
    const cards=el("div",null,"obs-guide-grid");
    for(const m of guide.modes) {
      const c=block(m.name);c.append(el("p",m.tagline,"obs-lead"),el("p",m.decision));
      const flow=el("div",null,"obs-pipeline");for(const step of m.flow)flow.append(el("span",step));c.append(flow);
      for(const [key,title] of [["inputs","必要输入"],["benefits","优势"],["limits","限制"]]) {
        const ul=el("ul");for(const row of m[key])ul.append(el("li",row));c.append(el("h3",title),ul);
      }
      c.append(el("h3","实际入口（不会执行）"),el("pre",m.entry),el("p",m.entryNote),source(m.source),
        button("打开真实 Replay →",async()=>{selected="";selectedRequest="";runId=m.example;await switchView("trace");await open(m.example);},"primary"));
      cards.append(c);
    }
    root.append(cards);for(const limit of guide.limits)root.append(el("p",limit,"muted"));
    $("obs-content").replaceChildren(root);
    guide=original;
  }
  function startCards() {
    const box=$("product-start");box.replaceChildren(el("h2","Start exploring"),el("p","View real archived runs; replay never starts a task."));
    const cards=el("div",null,"start-cards");
    for(const [name,id] of [["Static DAG","replay-v1-048"],["Planned DAG","replay-wp0-075"],["Main-driven Direct","replay-v1-004"],["Main-driven Dynamic","replay-v1-018"]])cards.append(button(name,()=>{selected="";selectedRequest="";runId=id;switchView("trace");}));
    cards.append(button("Local MCP tools",()=>switchView("tools")));box.append(cards);
  }
  $("obs-run").onchange=()=>{selected="";selectedRequest="";open($("obs-run").value);};
  $("obs-node").onchange=()=>selectNode($("obs-node").value);
  $("obs-request").onchange=()=>{selectedRequest=$("obs-request").value;switchView("context");};
  $("obs-refresh").onclick=async()=>{await catalog();if(runId)await open(runId);};
  for(const b of document.querySelectorAll("#product-nav button"))b.onclick=()=>switchView(b.dataset.view);
  document.addEventListener("workbench-selection",e=>{normalSelection=e.detail;});
  document.addEventListener("workbench-language",()=>{startCards();switchView(view);if(view!=="overview"&&view!=="guide")catalog();});
  startCards();
  switchView(view);
})();
