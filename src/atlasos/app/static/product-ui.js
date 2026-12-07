/* Display helpers only. No execution, authorization or input reconstruction. */
(() => {
  "use strict";
  const words = {
    "offline_substitute":"确定性执行 · 无真实 Provider", "normal_run":"工作台运行 · Provider 来源未记录", "historical_replay":"历史回放",
    "Deterministic Execution · no real Provider":"确定性执行 · 无真实 Provider", "Workbench run · Provider provenance unknown":"工作台运行 · Provider 来源未记录",
    "Overview":"总览", "Trace":"执行轨迹", "Context":"上下文", "Mode Guide":"模式指南", "Tools & Approvals":"工具与审批",
    "Unknown":"未知", "N/A":"不适用", "Not captured":"未记录", "Copy":"复制", "Copied":"已复制", "Copy failed":"复制失败，请手动选择",
    "Technical identity":"技术身份", "Duration":"耗时", "Source":"来源", "Consumer":"消费者", "Producer":"生产者", "Required":"必需", "Scope":"范围", "Version":"版本", "Kind":"类型", "State":"状态", "Role":"角色", "Objective":"目标",
    "Requested":"已请求", "Host granted":"Host 授权", "Resolved":"已解析", "Rendered":"已渲染", "SDK delivered":"SDK 送达",
    "Agent Trace Analyzer":"Agent 执行轨迹", "Context Inspector":"上下文检查器", "MCP Tools & Human Review":"MCP 工具与人工审批",
    "completed":"已完成", "passed":"通过", "succeeded":"成功", "failed":"失败", "running":"运行中", "queued":"排队中", "cancelled":"已取消", "waiting_approval":"等待审批", "PENDING":"待审批", "APPROVED":"已批准", "REJECTED":"已拒绝", "ALLOW":"允许", "DENY":"拒绝", "REQUIRE_HUMAN":"需人工审批", "read_only":"只读", "true":"是", "false":"否",
    "Logical handoff order; repeated Main cards select the same Agent, not new Agents.":"逻辑交接顺序；重复的 Main 卡片指向同一 Agent，并非新 Agent。",
    "this Run / local tool note":"本次 Run / 本地工具便笺", "replace the local note and append one local write record":"替换本地便笺并追加一条本地写入记录", "Private values are not published; exact action digest binds the input.":"私有参数不公开；精确动作摘要绑定输入。",
    "Start exploring":"开始探索", "View real archived runs; replay never starts a task.":"查看真实历史运行；回放不会启动任务。", "Local MCP tools":"本地 MCP 工具", "Original evidence text":"原始证据文字", "Fit":"适应宽度", "Zoom in":"放大", "Zoom out":"缩小",
    "Main decision":"Main 决策", "Actual worker wave":"实际 Worker 波次", "No workers started":"未启动 Worker", "Observed overlap":"已观测时间重叠", "Concurrency not captured":"并发证据未记录", "Return to Main":"返回 Main", "Select node":"选择节点",
    "Review exact local action":"核对本地动作", "Target":"目标", "Value to write":"待写入内容", "Effect":"影响", "Local input is visible for review. Do not enter secrets.":"本地输入会显示供审批，请勿输入秘密。", "Operation details unavailable; inspect trusted Host records before approving.":"未公开操作详情；批准前需核对可信 Host 记录。",
  };
  const zh = {
    "offline_substitute":"Deterministic Execution · no real Provider", "normal_run":"Workbench run · Provider provenance unknown", "historical_replay":"Historical Replay",
    "已核验":"Verified", "未满足":"Not satisfied", "无":"None", "只读":"Read only", "选择运行…":"Select run…", "全部节点":"All nodes", "全部请求":"All requests", "刷新运行":"Refresh runs", "加载中…":"Loading…", "读取失败":"Read failed",
    "Historical Replay · 真实归档":"Historical Replay · archived real run", "Offline substitute · 离线替身":"Offline substitute · local deterministic run", "Workbench run · 正常运行":"Workbench run · normal execution",
    "正在读取受控运行记录…":"Reading indexed run records…", "SSE · 连接中":"SSE · connecting", "SSE · 已连接":"SSE · connected", "SSE · 终态已保存":"SSE · terminal state saved", "SSE · 连接中断 / 重连":"SSE · disconnected / reconnecting", "游标失效，请刷新运行记录。":"Cursor expired. Refresh the run.",
    "选择一个正常运行或真实 Replay。缺失字段显示 Unknown。":"Select a normal run or historical Replay. Missing fields remain Unknown.", "只读归档 · 不订阅 SSE":"Read-only archive · no SSE subscription", "状态":"Status", "实际启动节点（有证据）":"Started nodes (observed)", "模型请求记录":"Model request records", "输入 / 输出 Token":"Input / output tokens", "标准化 USD":"Standardized USD", "实际账单":"Actual bill", "身份、证据范围与缺档":"Identity, evidence coverage and missing records", "批次":"Batch", "限制":"Limitations", "原件索引":"Source index",
    "执行关系":"Execution relationships", "单 Main 原生循环 → 模型 / 工具轮次 → 最终结果。没有 Worker 或委派波次。":"Single Main loop → model / tool turns → final result. No workers or delegation waves.", "Main 提案 → Router 决策 → 实际 Worker → Main 后续决策":"Main proposal → Router decision → actual workers → next Main decision", "未记录 Worker 委派。Main 直接路径；不生成虚构 Worker。":"No recorded worker delegation. Main direct path; no synthetic workers.", "实际 Worker":"Actual workers", "实际重叠证据":"Observed overlap", "准入原因":"Admission reasons", "来源":"Source", "依赖与内容绑定明细":"Dependencies and content bindings", "蓝色实线：执行依赖　紫色虚线：内容绑定　金色点线：实际委派　灰色虚框：未执行 / 尚无启动证据":"Solid blue: execution dependency · dashed purple: content binding · dotted gold: delegation · grey dashed: unstarted / no start evidence",
    "节点详情":"Node details", "点击执行图中的节点，查看请求、工具与上下文。":"Select a node to inspect requests, tools and context.", "有启动证据":"Start observed", "失败原因":"Failure reason", "输出摘要":"Output digest", "前驱":"Predecessors", "后继":"Successors", "请求记录":"Request records", "工具授权":"Tool grants", "读路径":"Read paths", "写路径":"Write paths", "查看此节点 Context →":"Inspect this node's Context →", "角色":"Role", "传输证据":"Transport evidence", "SDK 正文":"SDK body", "查看请求输入结构 →":"Inspect request input structure →",
    "异常定位与证据边界":"Failure location and evidence limits", "未登记确定性异常归因。最终结果不用于反推完整因果链。":"No deterministic attribution recorded. The final outcome does not establish a full causal chain.", "产物 / 机制":"Artifact / mechanism", "业务失败码":"Business failure code", "工具、补丁与 Sandbox":"Tools, patches and Sandbox", "打开工具与审批":"Open tools and approvals", "封存 ≠ 业务正确；Public Tests ≠ Independent Oracle。":"Sealing ≠ business correctness; Public Tests ≠ Independent Oracle.", "MCP / 人工审批：批准不等于执行成功；dispatch 之前的拒绝不是工具执行。":"MCP / human review: approval is not execution success; rejection before dispatch is not execution.",
    "事件时间线":"Event timeline", "Not captured · 没有事件时间线。":"Not captured · no event timeline.", "逻辑顺序 · 无时间戳":"Logical order · no timestamp", "节点":"Node", "五个阶段分别核验。正文摘要存在不能代替授权或 SDK 送达；Main 原生历史与 Context Plane 分开显示。":"Each stage is verified independently. A body digest does not prove authorization or SDK delivery. Native Main history is separate from the Context Plane.", "N/A · Direct 的原生 Main 历史不伪装成 ContextBlock。请求结构见下方。":"N/A · Direct's native Main history is not a ContextBlock. Request structure appears below.", "Unknown / Not published · 此范围没有允许公开的 Context 引用记录。":"Unknown / Not published · no public Context reference records in this selection.", "Render 顺序":"Render order", "生命周期":"Lifecycle", "正文访问":"Body access", "关联 Request":"Linked request", "渲染整体与 SDK 摘要匹配":"Whole render matches SDK digest", "查看来源节点":"Inspect producer node", "允许公开的固定资料正文":"Public fixed-evidence body", "正文未公开；不提供原始私有消息下载。":"Body not published; private raw messages are not downloadable.", "实际请求输入结构":"Actual request input structure", "按归档消息顺序展示角色与 UTF-8 字节。不是 Token 分账；不重建缺失 SDK 原文。":"Archived message order, roles and UTF-8 bytes; not token attribution. Missing SDK bodies are not reconstructed.", "Not captured · SDK 消息结构未保存。":"Not captured · SDK message structure was not saved.",
    "从任务结构出发":"Choose by task structure", "比较维度":"Dimension", "任务分解":"Decomposition", "拓扑确定":"Topology", "额外 Planner":"Extra planner", "运行时委派":"Runtime delegation", "重复任务":"Repeated tasks", "上下文交付":"Context delivery", "协调成本":"Coordination cost", "必要输入":"Required inputs", "优势":"Strengths", "实际入口（不会执行）":"Real entry points (not executed)", "打开真实 Replay →":"Open real Replay →",
    "MCP 工具治理 / 人工审批":"MCP tool governance / human review", "仅可信 Host 配置可启动 Server。工具发现不授予权限；人工批准不能覆盖 Host 拒绝。MCP Server 在 Host 上运行，不具有 Worker Sandbox 隔离保证。":"Only trusted Host configuration can start a server. Discovery grants no permission; human approval cannot override Host denial. MCP servers run on the Host, without Worker Sandbox isolation.", "Host 未启用 MCP profile。启动时显式使用 --local-mcp 可启用本地确定性运行；网页不能配置任意命令或地址。":"No Host MCP profile enabled. Start with --local-mcp to enable the local deterministic execution. The page cannot configure arbitrary commands or addresses.", "传输":"Transport", "授权依据":"Authority", "运行允许读取":"Run allowed read", "请求写入审批":"Request write approval", "检查 Host 权限拒绝":"Check Host permission denial", "检查 Server 异常":"Check server error", "READ_ONLY：运行、批准、拒绝及取消均不可用。":"READ_ONLY: run, approve, reject and cancel are disabled.", "选择 MCP Run 可查看实际发现结果与审批。":"Select an MCP run to inspect discovery and approvals.", "Server 隔离":"Server isolation", "在 Trace 查看":"View in Trace", "取消运行":"Cancel run", "实际发现的工具":"Discovered tools", "连接观测":"Connection observed", "Closed · 已关闭连接":"Closed · connection closed", "Ready · 已发现工具":"Ready · tools discovered", "Not captured · 当前 Run 尚无 MCP 发现记录。":"Not captured · no MCP discovery in this run.", "工具身份":"Tool identity", "参数名":"Parameter names", "人工审批":"Human review", "描述":"Description", "人工审批 · 决定与执行分列":"Human review · decision is separate from execution", "当前没有已记录的审批请求。":"No recorded approval requests.", "授权范围 digest":"Authorization scope digest", "请求时间":"Requested at", "参数":"Parameters", "批准此动作":"Approve this action", "拒绝此动作":"Reject this action", "真实事件与执行结果":"Observed events and execution results", "没有 dispatch 记录不能显示已执行。已发出但结果不确定时保留 Unknown，不宣称撤销副作用。":"No dispatch record means execution is unproven. Uncertain outcomes remain Unknown; side effects are not claimed to be undone.",
  };
  const english = () => window.WorkbenchLocale.language() === "en-US";
  function text(value) {
    const s = String(value);
    if (!english()) return words[s] || s;
    if (zh[s]) return zh[s];
    for (const [a,b] of [["来源 · ","Source · "],["当前 Run · ","Current run · "],["实际工具操作 · ","Actual tool operations · "],["轮次 ","Round "],["正文 ","Content "],["委派 ","Delegation "],["依赖 ","Dependency "]]) if(s.startsWith(a)) return b+s.slice(a.length);
    return s;
  }
  function duration(ms) {
    if(ms == null || !Number.isFinite(Number(ms)))return text("Unknown");
    const seconds=Number(ms)/1000;
    return seconds < 1 ? Number(ms).toFixed(0)+" ms" : seconds < 60 ? seconds.toFixed(2)+" s" : Math.floor(seconds/60)+" min "+(seconds%60).toFixed(1)+" s";
  }
  function time(value) { const date=new Date(value); return !value || Number.isNaN(+date) ? text(value || "Unknown") : date.toLocaleString(english()?"en-US":"zh-CN",{hour12:false}); }
  function valueNode(value, key="") {
    const n=document.createElement("span"), full=value == null ? text("Unknown") : Array.isArray(value) ? value.map(v=>v==null?text("Unknown"):String(v)).join(", ") || text("无") : typeof value==="object" ? JSON.stringify(value) : String(value);
    if(/duration|耗时/i.test(key) && value != null) {n.textContent=duration(value);n.title=full+" ms";return n;}
    if(/^\d{4}-\d{2}-\d{2}T/.test(full)) {n.textContent=time(full);n.title=full;return n;}
    if(full.length>32 && (/digest|hash|^Run$|^Node$|^Ref$|^Block$|^Request$|Execution|Binding|Config|approval_id|call_id/i.test(key)||/^[a-f\d]{40,}$/.test(full))) {
      const d=document.createElement("details"),s=document.createElement("summary"),code=document.createElement("code"),b=document.createElement("button");
      d.className="compact-identity";s.textContent=full.slice(0,12)+"…"+full.slice(-6);code.textContent=full;b.type="button";b.textContent=text("Copy");
      b.onclick=async()=>{try{await navigator.clipboard.writeText(full);b.textContent=text("Copied");}catch{b.textContent=text("Copy failed");}};
      d.append(s,code,b);return d;
    }
    n.textContent=text(full);return n;
  }
  function fields(obj) {
    const dl=document.createElement("dl");dl.className="obs-fields";
    for(const [k,v] of Object.entries(obj)){const dt=document.createElement("dt"),dd=document.createElement("dd");dt.textContent=text(k);dd.append(valueNode(v,k));dl.append(dt,dd);}
    return dl;
  }
  function translateChrome() {
    for(const b of document.querySelectorAll("#product-nav button")){b.dataset.label ||= b.textContent;b.textContent=text(b.dataset.label);}
    const b=document.getElementById("obs-refresh"); if(b)b.textContent=text("刷新运行");
  }
  window.AtlasProduct={text,english,duration,time,fields,translateChrome};
  document.addEventListener("workbench-language",translateChrome);
  translateChrome();
})();
