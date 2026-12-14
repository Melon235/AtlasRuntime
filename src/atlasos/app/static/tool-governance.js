/* Host-configured MCP and existing durable approvals. No arbitrary process/address configuration. */
(() => {
  "use strict";
  let config, generation = 0, draft = "Owner approved local task";
  const ui=window.AtlasProduct;
  const node = (tag, text, cls) => {
    const n = document.createElement(tag); if(text != null)n.textContent=ui.text(text);
    if(cls)n.className=cls; return n;
  };
  async function json(url, body) {
    const response=await fetch(url, body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {cache:"no-store"});
    const value=await response.json();
    if(!response.ok)throw new Error(value.error?.code || "API "+response.status);
    return value;
  }
  function card(title) { const n=node("section",null,"obs-card");n.append(node("h2",title));return n; }
  function fields(obj) {
    return ui.fields(obj);
  }
  async function mount(container, run, select, trace) {
    const mine=++generation;
    const root=node("div",null,"obs-context-layout"), intro=card("MCP 工具治理 / 人工审批");
    root.append(intro);container.replaceChildren(root);
    intro.append(node("p","服务由宿主配置。发现工具不等于获得授权，人工批准也不能覆盖宿主拒绝。本地服务运行在宿主机上，远程工具会将参数发送到配置好的 HTTPS 服务。"));
    const error=node("p",null,"obs-diagnostic");error.hidden=true;error.setAttribute("role","alert");intro.append(error);
    const button=(title, action, key)=>{
      const b=node("button",title);b.type="button";if(key)b.dataset.action=key;
      b.onclick=async()=>{b.disabled=true;error.hidden=true;error.textContent="";try{await action();}catch(e){error.hidden=false;error.textContent=e.message;}finally{b.disabled=false;}};
      return b;
    };
    try { config ||= await json("/api/workbench/v1/mcp"); }
    catch(e){error.hidden=false;error.textContent=e.message;return;}
    if(mine!==generation)return;
    if(!config.profiles.length)intro.append(node("p","启动时可用 --local-mcp 启用本地工具，或用 --remote-mcp 指定远程服务配置文件。网页不能配置命令或地址。","obs-empty"));
    for(const profile of config.profiles) {
      intro.append(fields({"Host profile":profile.id,"Server":profile.servers,"传输":profile.transport,"授权依据":profile.authority}));
      if(profile.transport==="streamable-http") {
        const tools=node("select"), args=node("textarea"), hint=node("p");
        tools.setAttribute("aria-label",profile.id+" 远程工具");
        args.setAttribute("aria-label",profile.id+" JSON 参数");
        args.rows=5;args.maxLength=16384;args.value="{}";args.spellcheck=false;
        for(const item of profile.tools) {
          const opt=node("option",item.name+" · "+item.decision);
          opt.value=item.name;tools.append(opt);
        }
        const describe=()=>{
          hint.textContent=profile.tools[tools.selectedIndex]?.description || "请按工具要求填写 JSON 对象";
        };
        tools.onchange=describe;describe();
        const start=button("提交远程工具请求",async()=>{
          let input;
          try { input=JSON.parse(args.value); } catch { throw new Error("参数需要是有效的 JSON 对象"); }
          if(!input||typeof input!=="object"||Array.isArray(input))throw new Error("参数需要是 JSON 对象");
          const started=await json("/api/workbench/v1/runs",{mode:"main_direct",task_type:"mcp",
            profile_id:profile.id,scenario:tools.value,arguments:input,goal:"Remote MCP tool request"});
          await select(started.run_id);
        },"launch-"+profile.id);
        start.disabled=config.read_only;
        intro.append(tools,hint,node("p","参数会保存在本机运行记录中。请勿输入密钥。"),args,start);
        continue;
      }
      const input=node("input");input.value=draft;input.maxLength=80;input.setAttribute("aria-label","Local note");
      input.oninput=()=>{draft=input.value;};intro.append(node("p","Local input is visible for review. Do not enter secrets."),input);
      const buttons=node("div",null,"product-nav");
      for(const [scenario,label] of [["read","运行允许读取"],["write","请求写入审批"],["denied","检查 Host 权限拒绝"],["error","检查 Server 异常"]]) {
        if(!profile.scenarios.includes(scenario))continue;
        const b=button(label,async()=>{
          const started=await json("/api/workbench/v1/runs",{mode:"main_direct",task_type:"mcp",profile_id:profile.id,
            scenario,goal:"Deterministic local tool execution",value:draft||"local task"});
          await select(started.run_id);
        },"launch-"+scenario);b.disabled=config.read_only;buttons.append(b);
      }
      intro.append(buttons);
    }
    if(config.read_only)intro.append(node("p","READ_ONLY：运行、批准、拒绝及取消均不可用。"));
    if(!run){intro.append(node("p","选择 MCP Run 可查看实际发现结果与审批。"));return;}
    const view=run.governance || {};
    const state=card("当前 Run · "+run.run_id);root.append(state);
    state.append(fields({"来源":run.source_kind,"状态":run.status,"Agent":view.events?.length?"main":null,"Server 隔离":view.events?.length?"Host process, not Sandbox":"N/A"}),button("在 Trace 查看",trace,"show-trace"));
    if(["queued","running","waiting_approval"].includes(run.status)&&view.events?.length) {
      const b=button("取消运行",async()=>{await json("/api/workbench/v1/runs/"+encodeURIComponent(run.id)+"/cancel",{});await select(run.id);},"cancel-run");
      b.disabled=config.read_only;state.append(b);
    }
    const tools=card("实际发现的工具");root.append(tools);
    for(const server of new Set((view.tools||[]).map(t=>t.server))) {
      const event=[...(view.events||[])].reverse().find(e=>e.server===server && ['mcp_ready','mcp_closed'].includes(e.kind));
      tools.append(fields({"Server":server,"连接观测":event?.kind==='mcp_closed'?'Closed · 已关闭连接':event?.kind==='mcp_ready'?'Ready · 已发现工具':'Unknown'}));
    }
    if(!view.tools?.length)tools.append(node("p","Not captured · 当前 Run 尚无 MCP 发现记录。"));
    for(const t of view.tools || []) {
      const d=node("details");d.append(node("summary",t.server+" / "+t.tool+" · "+t.decision),fields({"工具身份":t.tool_id,"Server digest":t.server_digest,"Tool digest":t.tool_digest,
        "Schema digest":t.schema_digest,"参数名":t.parameters,"人工审批":t.requires_approval,"来源":t.source,"描述":t.description}));tools.append(d);
    }
    const approvals=card("人工审批 · 决定与执行分列");root.append(approvals);
    if(!view.approvals?.length)approvals.append(node("p","当前没有已记录的审批请求。"));
    for(const a of view.approvals || []) {
      const row=node("article",null,"obs-card");row.dataset.approval=a.approval_id;
      const remote=a.profile_id?.startsWith("remote-");
      let inspected=!remote;
      row.append(node("h3",remote?"核对远程操作和参数":"Review exact local action"),fields({"状态":a.state,"Server":a.server,"Tool":a.tool_id}));
      if(remote&&a.state==="PENDING"&&!config.read_only) {
        try {
          const review=await json("/api/workbench/v1/runs/"+encodeURIComponent(run.id)+"/approvals/"+encodeURIComponent(a.approval_id)+"/review");
          if(mine!==generation)return;
          if(review.action_digest!==a.action_digest||review.server!==a.server)throw new Error();
          const details=node("pre");details.textContent=JSON.stringify(review.arguments,null,2);
          row.append(node("p",review.server+" / "+review.tool),details);
          inspected=true;
        } catch { row.append(node("p","无法核对当前操作，已禁用批准。","obs-diagnostic")); }
      }
      else if(["local_note_write","local_demo_write"].includes(a.review?.kind))row.append(fields({Target:a.review.target,"Value to write":a.review.value,Effect:a.review.effect}));
      else row.append(node("p","Operation details unavailable; inspect trusted Host records before approving.","obs-diagnostic"));
      const identity=node("details");identity.append(node("summary","Technical identity"),fields({"状态":a.state,"Run":a.run_id,"Agent/Node":a.node_id,"Server":a.server,"Tool":a.tool_id,
        "Call":a.call_id,"Host profile":a.profile_id,"Scope":a.scope,"Action digest":a.action_digest,"授权范围 digest":a.scope_digest,"请求时间":a.created_at,"参数":a.parameters}));
      row.append(identity);
      if(a.state==="PENDING")for(const [decision,label] of [["APPROVED","批准此动作"],["REJECTED","拒绝此动作"]]) {
        const b=button(label,async()=>{
          await json("/api/workbench/v1/runs/"+encodeURIComponent(run.id)+"/approvals/"+encodeURIComponent(a.approval_id),{decision,expected_version:a.version});
          await select(run.id);
        },decision.toLowerCase());b.disabled=config.read_only||run.status!=="waiting_approval"||(decision==="APPROVED"&&!inspected);row.append(b);
      }
      approvals.append(row);
    }
    const events=card("真实事件与执行结果");root.append(events);
    if(!config.read_only&&run.status==="completed"&&view.tools?.some(t=>config.profiles.some(p=>p.transport==="streamable-http"&&p.servers.includes(t.server)))) {
      const show=button("查看远程返回内容",async()=>{
        const result=await json("/api/workbench/v1/runs/"+encodeURIComponent(run.id)+"/result");
        const text=node("pre");text.textContent=result.answer??"（空结果）";show.replaceWith(text);
      },"remote-result");
      events.append(show);
    }
    for(const e of view.events || [])events.append(node("p",[ui.time(e.at),e.kind,e.tool_id,ui.text(e.state||""),e.reason,e.effect_state].filter(Boolean).join(" · "),"mcp-event"));
    for(const action of run.actions?.records || [])events.append(fields(action));
    events.append(node("p","没有 dispatch 记录不能显示已执行。已发出但结果不确定时保留 Unknown，不宣称撤销副作用。"));
  }
  window.AtlasToolGovernance={mount};
})();
