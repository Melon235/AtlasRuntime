"use strict";

const rail = document.querySelector("#cases");
const page = document.querySelector("#case");
const number = new Intl.NumberFormat("zh-CN");
const displayCount = (n) => number.format(n);
const brief = (id) => (id || "Unknown").slice(0, 14);
const outcome = (s) => ({passed: "通过", failed: "失败"}[s] || "Unknown");

function el(tag, content, cls) {
  const item = document.createElement(tag);
  if (content != null) item.textContent = content;
  if (cls) item.className = cls;
  return item;
}

function digest(id, full = false) {
  const item = el("code", full ? id || "Unknown" : brief(id));
  if (id) item.title = id;
  return item;
}

function source(paths, label = "来源定位") {
  const details = el("details", null, "source-list");
  details.append(el("summary", label));
  const body = el("div", null, "details-body");
  for (const path of [...new Set(paths)]) body.append(el("code", path));
  details.append(body);
  return details;
}

function table(label, columns, rows, rowIdentifiers = []) {
  const wrap = el("div", null, "table-scroll");
  const element = el("table");
  element.append(el("caption", label));
  const headings = element.createTHead().insertRow();
  for (const text of columns) {
    const head = el("th", text);
    head.scope = "col";
    headings.append(head);
  }
  const body = element.createTBody();
  for (const [index, row] of rows.entries()) {
    const line = body.insertRow();
    if (rowIdentifiers[index]) line.id = rowIdentifiers[index];
    for (const value of row) {
      const cell = line.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "Unknown";
    }
  }
  wrap.append(element);
  return wrap;
}

function hero(data, item) {
  const section = el("section", null, "hero");
  const meta = el("div", null, "kicker");
  meta.append(el("strong", item.condition), el("span", "历史实测"), el("span", "·"),
    el("span", "LLM-generated Planned DAG"));
  section.append(meta, el("h1", item.title), el("p", item.summary));
  section.append(source([
    "Execution " + data.historical.execution,
    "Binding " + data.historical.binding,
    "Run " + item.run,
    "Frozen plan " + item.plan,
    item.node_source,
  ], "历史执行身份与档案"));
  return section;
}

function statusCard(label, value, cls, detail, locations) {
  const card = el("div", null, "status");
  card.append(el("small", label), el("strong", value, cls), el("span", detail, "explain"),
    source(locations));
  return card;
}

function statusGrid(item) {
  const grid = el("section", null, "status-grid");
  grid.setAttribute("aria-label", "四项证据状态");
  const missing = item.nodes.filter((n) => n.required_input === "missing");
  const knownBodies = item.edges.filter((e) => e.body_verified);
  const coding = !!item.coding;
  const contextSources = [...new Set(item.nodes.flatMap((n) => n.sources))];
  const states = [
    ["必要资料", coding ? "Unknown" : missing.length ? "缺 2 组资料" : "已核对可见",
      coding ? "unknown" : missing.length ? "missing" : "visible",
      coding ? "Worker 请求正文未归档" : missing.length ? "replicas · demand" : "按节点目标与实际请求核对",
      missing.length ? missing.flatMap((n) => n.sources) : contextSources],
    ["Context 传输", coding ? "正文 Unknown" : knownBodies.length + " / " + item.edges.length + " 正文送达",
      coding ? "unknown" : "delivered", coding ? "节点渲染摘要已归档" : "绑定、版本与请求摘要已关联",
      coding ? contextSources : knownBodies.flatMap((e) => e.sources)],
    ["上游产物", coding ? "封存通过" : missing.length ? "内容不完整" : "产物与机制通过",
      coding || !missing.length ? "pass" : "failed",
      coding ? "1 份更改 · 1 名 Writer" : missing.length ? "capacity 与 residual 均为空" : "两份分片收据均通过汇总校验",
      coding ? [item.coding.seal_source] : [item.condition + "/result.json#/nodes",
        item.condition + "/result.json#/target_mechanism"]],
    ["最终 Oracle", outcome(item.oracle.oracle), item.oracle.oracle === "passed" ? "pass" : "failed",
      item.oracle.reason || "独立行为验收", [item.oracle.source]],
  ];
  for (const state of states) grid.append(statusCard(...state));
  return grid;
}

function nodeDetails(item, detail) {
  const panel = el("div");
  panel.append(el("h2", "节点证据"), el("h3", detail.key));
  panel.append(el("p", detail.input_note, "detail-block"), el("p", detail.artifact, "detail-block"));
  const refList = el("div", null, "context-list");
  for (const ref of detail.refs) {
    const refItem = el("code", ref.block_id + " · v" + ref.version);
    refItem.title = ref.digest;
    refList.append(refItem);
  }
  panel.append(refList, source([
    "Render " + detail.render_fingerprint,
    ...detail.refs.map((r) => r.block_id + " / " + r.digest),
    ...detail.sources,
  ], "渲染与引用摘要"));
  const linked = item.requests.filter((r) => detail.requests.includes(r.response_id));
  const links = el("p", "实际请求", "detail-block request-links");
  for (const request of linked) {
    const link = el("a", "#" + request.attempt);
    link.href = "#request-" + request.attempt;
    links.append(link);
  }
  panel.append(links);
  return panel;
}

function graphPanel(item) {
  const area = el("div", null, "evidence");
  const panel = el("section", null, "panel");
  const inspector = el("section", null, "panel");
  inspector.setAttribute("aria-live", "polite");
  const title = el("div", null, "panel-title");
  title.append(el("h2", "冻结执行图"), el("span", "按调度波次", "identity-value"));
  panel.append(title);
  const graph = el("div", null, "graph");
  const controls = [];
  const waves = [...new Set(item.nodes.map((node) => node.wave))];
  function select(detail) {
    for (const [button, key] of controls) button.setAttribute("aria-pressed", String(key === detail.key));
    inspector.replaceChildren(nodeDetails(item, detail));
  }
  for (const wave of waves) {
    if (wave !== waves[0]) {
      const arrow = el("span", "→", "connector");
      arrow.setAttribute("aria-hidden", "true");
      graph.append(arrow);
    }
    const lane = el("div", null, "wave");
    lane.append(el("div", "波次 " + (wave + 1), "wave-title"));
    const members = el("div", null, "wave-nodes");
    for (const node of item.nodes.filter((entry) => entry.wave === wave)) {
      const control = el("button", null, "node");
      control.type = "button";
      control.append(el("code", node.key), el("small", node.requests.length + " 次请求"));
      control.addEventListener("click", () => select(node));
      controls.push([control, node.key]);
      members.append(control);
    }
    lane.append(members);
    graph.append(lane);
  }
  const edges = el("ul", null, "edge-list");
  for (const edge of item.edges) {
    const row = el("li");
    row.append(el("code", (edge.producer || "固定证据") + " → " + edge.consumer));
    row.append(el("span", edge.slot, "slot"));
    row.append(el("em", edge.body_verified ? "正文已对证" : "正文 Unknown", edge.body_verified ? "delivered" : "unknown"));
    row.append(source([
      ...edge.sources,
      ...edge.responses.map((id) => "Consumer response " + id),
      ...(edge.reference ? [edge.reference.block_id + " v" + edge.reference.version + " / " + edge.reference.digest] : []),
    ], "绑定来源"));
    edges.append(row);
  }
  panel.append(graph, edges, source([item.node_source], "计划来源"));
  area.append(panel, inspector);
  select(item.nodes.find((node) => node.key === (item.coding?.writer.node_id || "admission-worksheet"))
    || item.nodes.at(-1));
  return area;
}

function codingPanel(item) {
  const coding = item.coding;
  if (!coding) return null;
  const panel = el("section", null, "panel");
  panel.append(el("h2", "授权、封存与独立验收"));
  const tiles = el("div", null, "coding-grid");
  const writer = el("div", null, "tile");
  writer.append(el("span", "唯一 Writer · " + coding.writer.decision),
    el("strong", coding.writer.node_id), el("code", coding.writer.tool + " · " + coding.writer.path),
    source([coding.writer.decision_source, coding.writer.source, coding.writer.request_source]));
  const patch = el("div", null, "tile");
  patch.append(el("span", "封存补丁"), el("strong", "csv_parser.py"), digest(coding.patch, true),
    source([coding.seal_source]));
  const publicRun = coding.verifiers.find((v) => v.verifier === "g3-public");
  const oracleRun = coding.verifiers.find((v) => v.verifier === "g3-behavior");
  const validation = [
    ["公开 JUnit", coding.public_tests.executed + " / " + coding.public_tests.collected + " "
      + outcome(coding.public_tests.status), publicRun],
    ["独立行为 Oracle", outcome(item.oracle.oracle), oracleRun],
  ];
  tiles.append(writer, patch);
  for (const [label, result, evidence] of validation) {
    const tile = el("div", null, "tile");
    tile.append(el("span", label), el("strong", result, "pass"), digest(evidence.output_sha256, true),
      source([evidence.source, "Sandbox " + evidence.sandbox]));
    tiles.append(tile);
  }
  const reads = el("details", null, "calls");
  reads.append(el("summary", coding.counts.read + " 次读取 · " + coding.counts.write + " 次写入 · "
    + coding.sandbox_absent + " 个历史 Sandbox absent"), table("历史授权动作",
    ["节点", "工具", "路径", "执行", "证据"],
    coding.actions.map((a) => [a.node_id, a.tool, a.path, a.status, source([a.source, a.call_id])])));
  panel.append(tiles, reads);
  return panel;
}

function requestsPanel(item) {
  const panel = el("section", null, "panel");
  panel.append(el("h2", "实际模型请求"));
  const usage = el("div", null, "usage");
  const quantities = [
    ["请求", item.usage.requests], ["输入", item.usage.prompt_tokens], ["输出", item.usage.completion_tokens],
    ["Hit", item.usage.cache_hit_tokens], ["Miss", item.usage.cache_miss_tokens],
  ];
  for (const [label, value] of quantities) {
    const content = el("span", label + " ");
    content.append(el("strong", displayCount(value)));
    usage.append(content);
  }
  usage.append(el("span", "标准化 USD " + item.usage.cost), el("span", "实际账单 Unknown"));
  panel.append(usage, table("历史实际模型请求",
    ["序号", "角色 · 节点", "In / Out", "Hit / Miss", "归档正文", "传输证据"],
    item.requests.map((r) => [
      "#" + r.attempt, r.role + " · " + r.agent,
      displayCount(r.prompt_tokens) + " / " + displayCount(r.completion_tokens),
      displayCount(r.cache_hit_tokens) + " / " + displayCount(r.cache_miss_tokens),
      el("span", r.archive_body ? "已对证" : "Unknown", r.archive_body ? "delivered" : "unknown"),
      source([r.source, "Provider response " + r.response_id, "SDK SHA-256 " + r.transport_digest],
        brief(r.transport_digest)),
    ]), item.requests.map((r) => "request-" + r.attempt)));
  return panel;
}

function mechanismPanel(data) {
  const panel = el("section", null, "panel");
  panel.append(el("h2", "相近失败的判定字段"));
  panel.append(el("p", "三例正文均送达。冻结机制先检查语义，提前返回的原因码保留如下。", "related-note"));
  panel.append(table("历史机制与业务失败",
    ["案例", "正文到达", "冻结机制", "具体产物差异", "来源"],
    data.related_failures.map((r) => [
      r.condition, r.body_verified_count + " / " + r.binding_count,
      el("code", r.mechanism.reason), r.note, source(r.sources),
    ])));
  return panel;
}

function offlinePanel(data) {
  const o = data.offline;
  const panel = el("section", null, "panel offline-panel");
  panel.append(el("div", "离线替身 · SDK 请求对照", "kicker"), el("h2", "075 的节点资料投影检查"));
  panel.append(el("p", "原提案与归档回复用于截获。以下只核验输入，Oracle 未重评。", "offline-note"));
  panel.append(source(["Adapter commit " + o.commit, "Offline run " + o.run, "Offline plan " + o.plan, o.source],
    "离线执行身份与来源"));
  panel.append(table("075 离线输入对照", ["节点", "公开资料选择", "局部变动", "离线 SDK 摘要"],
    o.nodes.map((row) => [
      row.node, row.public_source_selectors.join(", ") || "现有前驱",
      row.composer_changed_task_only ? "资料已到请求" : "保持原任务",
      source(["Baseline " + row.offline_baseline_sdk_sha256, "Composed " + row.offline_composed_sdk_sha256,
        "Task " + row.task_ref.digest, "Version " + row.task_ref.version,
        "Scope " + row.task_ref.scope.run_id], brief(row.offline_composed_sdk_sha256)),
    ])));
  return panel;
}

function render(data) {
  const selected = new URLSearchParams(location.search).get("case");
  const item = data.cases.find((row) => row.condition === selected) || data.cases[0];
  for (const record of data.cases) {
    const link = el("a", null, "case-link");
    link.href = "?case=" + encodeURIComponent(record.condition);
    if (item === record) link.setAttribute("aria-current", "page");
    const text = el("span");
    text.append(el("strong", record.title), el("small", "Oracle " + outcome(record.oracle.oracle)));
    link.append(el("code", record.condition), text);
    rail.append(link);
  }
  const elements = [hero(data, item), statusGrid(item)];
  if (item.coding) elements.push(codingPanel(item));
  elements.push(graphPanel(item), requestsPanel(item));
  if (item.condition === data.offline.condition) elements.push(mechanismPanel(data), offlinePanel(data));
  page.replaceChildren(...elements);
  page.setAttribute("aria-busy", "false");
}

fetch("/api/replay/cases", {method: "GET", credentials: "omit"})
  .then((response) => {
    if (!response.ok) throw new Error("Archive load failed");
    return response.json();
  })
  .then(render)
  .catch(() => {
    const error = el("p", "归档案例暂不可读。请检查本地 Replay 静态数据。", "error");
    error.setAttribute("role", "alert");
    page.replaceChildren(error);
    page.setAttribute("aria-busy", "false");
  });
