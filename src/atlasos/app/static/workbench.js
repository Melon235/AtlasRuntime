(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const apiRoot = "/api/workbench/v1";
  const terminal = new Set(["completed", "failed", "cancelled", "interrupted"]);
  const historyItems = [];
  let capabilities = null;
  let historyOffset = null;
  let historyUnavailable = false;
  let active = null;
  let snapshot = null;
  let view = "Live";
  let events = [];
  let stream = null;
  let reconnectTimer = null;
  let loadToken = 0;
  let statusText = "Loading runs";
  let noticeText = "";
  let replayBase = null;
  let cataloguePromise = null;
  const artifactCache = new Map();
  const {applyEvent, loadSnapshot, replay} = globalThis.WorkbenchProjection;
  const locale = globalThis.WorkbenchLocale;
  const {t} = locale;
  const modes = {static_dag: "Static DAG", planned_dag: "Planned DAG",
    main_direct: "Main-driven Direct", main_dynamic: "Main-driven Dynamic"};
  const tabs = ["Selection", "Context", "Actions", "Budget", "Sandbox", "Evidence"];
  const localizedValues = new Set(["availability", "background_status", "budget_usage", "cleanup",
    "context_protocol", "decision", "history", "kind", "lifecycle", "observation_scope", "oracle",
    "outcome", "patch", "planning", "protocol", "public_tests", "role", "runtime", "source_kind",
    "state", "status", "transport", "usage_basis", "usage_status"]);
  const display = (value, field = "") => {
    if (Array.isArray(value)) return value.length ? value.join(", ") : t("None");
    if (value == null) return t("Unknown");
    if (typeof value === "boolean") return t(value ? "Yes" : "No");
    if (field === "event_source") return locale.source(value);
    return localizedValues.has(field) && typeof value === "string" ? locale.value(value) : String(value);
  };
  let pane = "Selection";
  let selected = null;
  let selectedContext = null;
  let comparison = null;
  let patchFile = null;
  let timer = null;
  let timelineFilter = "";
  let zoom = 1;
  let showExecution = true;
  let showBindings = true;
  const expandedSections = new Map();
  let formError = null;

  function el(tag, value, className) {
    const node = document.createElement(tag);
    if (value !== undefined && value !== null) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function ui(tag, key, className) {
    const node = el(tag, t(key), className);
    node.dataset.i18n = key;
    return node;
  }

  function changeLanguage(value) {
    document.documentElement.lang = locale.setLanguage(value);
    document.title = "AtlasRuntime · " + t("Run workspace");
    $("language").value = locale.language();
    $("form-language").value = locale.language();
    for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
    for (const node of document.querySelectorAll("[data-i18n-value]")) node.textContent = locale.value(node.dataset.i18nValue);
    for (const node of document.querySelectorAll("[data-i18n-aria]")) node.setAttribute("aria-label", t(node.dataset.i18nAria));
    for (const node of document.querySelectorAll("[data-profile-id]")) {
      node.textContent = profileLabel(node.dataset.profileId, node.dataset.label);
    }
    for (const node of $("run-form").querySelectorAll("[data-field-label]")) {
      node.textContent = locale.field(node.dataset.fieldLabel);
    }
    for (const node of $("run-form").querySelectorAll("[data-field][data-value]")) {
      node.textContent = display(node.dataset.value, node.dataset.field);
    }
    if (formError) $("form-error").textContent = errorText(formError);
    render();
    document.dispatchEvent(new CustomEvent("workbench-language"));
  }

  function button(label, click, pressed) {
    const node = el("button", label);
    node.type = "button";
    node.addEventListener("click", click);
    if (pressed !== undefined) node.setAttribute("aria-pressed", pressed);
    return node;
  }

  function status(value) {
    const node = el("span", display(value, "state"), "status");
    node.dataset.state = value || "unknown";
    return node;
  }

  function facts(parent, fields) {
    const list = el("dl");
    for (const [label, value] of Object.entries(fields)) {
      const term = el("dt", locale.field(label));
      const definition = el("dd", display(value, label));
      term.dataset.fieldLabel = label;
      definition.dataset.field = label;
      if (value != null && !Array.isArray(value)) definition.dataset.value = String(value);
      list.append(term, definition);
    }
    parent.append(list);
  }

  function objectFacts(parent, item, exclusions = []) {
    facts(parent, Object.fromEntries(Object.entries(item).filter(([key]) => !exclusions.includes(key))));
  }

  function section(parent, title, text) {
    parent.append(ui("h3", title));
    if (text) parent.append(ui("p", text, "muted"));
  }

  function stop() {
    clearInterval(timer);
    timer = null;
    $("pause").disabled = true;
    $("play").disabled = snapshot?.sequence >= (events.at(-1)?.sequence || 0);
  }

  function history() {
    const filter = $("history-filter").value;
    const items = historyItems.filter((item) => !filter || item.status === filter);
    $("run-count").textContent = t("{count} loaded", {count: items.length});
    $("more-runs").hidden = historyOffset === null;
    $("reload-history").hidden = !historyUnavailable;
    $("history").replaceChildren(...items.map((item) => {
      const label = modes[item.mode] ? t(modes[item.mode]) : item.legacy_mode || t("Historical run");
      const node = button("", () => openRun(item.run_id));
      node.dataset.runId = item.run_id;
      node.append(el("strong", label), el("code", item.run_id), status(item.status));
      if (item.project_name) node.append(el("span", item.project_name));
      node.setAttribute("aria-current", String(item.run_id === active));
      return node;
    }));
    if (!items.length && !historyUnavailable && statusText !== "Loading runs") {
      $("history").append(ui("p", "No matching runs.", "muted"));
    }
  }

  function header() {
    const info = snapshot?.state.run;
    $("run-heading").dataset.view = view;
    $("run-heading").replaceChildren(ui("h1", snapshot ? modes[info?.mode] || "Historical execution" : "Run workspace"),
      el("span", snapshot ? snapshot.run_id + " · " + t(view) + " · " : "", "mono"),
      ...(snapshot ? [status(info?.status), el("span", info?.started_at ? " · " + info.started_at : "", "muted")] : []));
    if (info?.project_name) $("run-heading").append(el("span",
      t("Run project") + " · " + info.project_name + (info.project_commit ? " · " + info.project_commit.slice(0, 12) : "")));
    $("connection").dataset.status = statusText;
    const translatedStatus = t(statusText);
    if ($("connection").textContent !== translatedStatus) $("connection").textContent = translatedStatus;
    $("live").disabled = !snapshot || snapshot.history_kind !== "journal" || view === "Live" && !!stream;
    $("replay").disabled = !snapshot || snapshot.history_kind !== "journal";
    $("cancel").hidden = view !== "Live" || !info || !["available", "requested"].includes(info.cancel);
    $("cancel").disabled = info?.cancel === "requested";
    const notice = $("notice");
    const content = noticeText ? errorText(noticeText)
      : info?.cancel === "requested" ? t("Cancellation requested. Waiting for Runtime cleanup.")
      : info?.error ? errorText(info.error) : "";
    if (notice.textContent !== content) notice.textContent = content;
    notice.title = (typeof noticeText === "object" ? noticeText.message : info?.error?.message) || "";
    notice.hidden = !content;
  }

  function selectItem(kind, id) {
    selected = {kind, id};
    if (snapshot) document.dispatchEvent(new CustomEvent("workbench-selection", {
      detail: {runId: snapshot.run_id, nodeId: id}
    }));
    pane = "Selection";
    inspection();
    const current = Array.from($("orchestration").querySelectorAll("[data-selection]"));
    for (const item of current) item.setAttribute("aria-pressed", String(item.dataset.selection === id));
  }

  function disclosure(key, label, initiallyOpen = false) {
    const detail = el("details");
    detail.open = expandedSections.get(key) ?? initiallyOpen;
    detail.addEventListener("toggle", () => {
      if (detail.isConnected) expandedSections.set(key, detail.open);
    });
    const summary = el("summary", label);
    summary.dataset.focusKey = key;
    detail.append(summary);
    return detail;
  }

  function graphView(container, graph) {
    const controls = el("div", null, "toolbar");
    const changeGraph = (label, update, pressed) => {
      const control = button(t(label), () => { update(); render(); }, pressed);
      control.dataset.focusKey = label;
      return control;
    };
    controls.append(changeGraph("Execution edges", () => { showExecution = !showExecution; }, showExecution),
      changeGraph("Context bindings", () => { showBindings = !showBindings; }, showBindings),
      changeGraph("Zoom out", () => { zoom = Math.max(.65, zoom - .15); }),
      changeGraph("Zoom in", () => { zoom = Math.min(1.65, zoom + .15); }));
    container.append(controls);
    const scroller = el("div", null, "graph-scroll");
    scroller.tabIndex = 0;
    scroller.setAttribute("role", "region");
    scroller.setAttribute("aria-label", t("Scrollable execution graph"));
    const diagram = el("div", null, "graph");
    const canvas = el("canvas");
    canvas.setAttribute("aria-hidden", "true");
    diagram.append(canvas);
    scroller.append(diagram);
    container.append(scroller);
    const layers = new Map(graph.nodes.map((node) => [node.node_id, 0]));
    for (let pass = 0; pass < graph.nodes.length; pass++) {
      for (const edge of graph.edges) {
        if (layers.has(edge.source_node) && layers.has(edge.target_node)) {
          layers.set(edge.target_node, Math.min(graph.nodes.length - 1,
            Math.max(layers.get(edge.target_node), layers.get(edge.source_node) + 1)));
        }
      }
    }
    const rowCounts = new Map();
    const positions = new Map();
    const spacing = 218 * zoom;
    const width = 165 * zoom;
    const rowHeight = Math.max(94, 104 * zoom);
    for (const node of [...graph.nodes].sort((a, b) => a.node_id.localeCompare(b.node_id))) {
      const layer = layers.get(node.node_id);
      const row = rowCounts.get(layer) || 0;
      rowCounts.set(layer, row + 1);
      const x = 20 + layer * spacing;
      const y = 24 + row * rowHeight;
      positions.set(node.node_id, {x, y});
      const item = button("", () => selectItem("node", node.node_id), selected?.id === node.node_id);
      item.className = "node";
      item.dataset.selection = node.node_id;
      item.title = node.title + " · " + node.node_id;
      Object.assign(item.style, {left: x + "px", top: y + "px", width: width + "px"});
      item.append(el("strong", node.title), status(node.state));
      if (node.is_final) item.append(ui("small", "Final", "node-final"));
      diagram.append(item);
    }
    canvas.width = Math.max(300, Math.ceil(Math.max(0, ...layers.values()) * spacing + width + 48));
    canvas.height = Math.max(155, Math.ceil(Math.max(1, ...rowCounts.values()) * rowHeight + 45));
    diagram.style.width = canvas.width + "px";
    diagram.style.height = canvas.height + "px";
    const context = canvas.getContext("2d");
    context.font = "11px Consolas, monospace";
    for (const edge of graph.edges) {
      const from = positions.get(edge.source_node);
      const to = positions.get(edge.target_node);
      const data = edge.kind === "binding";
      if (!from || !to || (data ? !showBindings : !showExecution)) continue;
      const offset = data ? 47 : 18;
      context.strokeStyle = data ? "#e7adf1" : "#8dc8ff";
      context.fillStyle = context.strokeStyle;
      context.setLineDash(data ? [5, 4] : []);
      context.beginPath();
      context.moveTo(from.x + width, from.y + offset);
      context.lineTo(to.x - 3, to.y + offset);
      context.stroke();
      context.setLineDash([]);
      context.beginPath();
      context.moveTo(to.x - 3, to.y + offset);
      context.lineTo(to.x - 10, to.y + offset - 3);
      context.lineTo(to.x - 10, to.y + offset + 3);
      context.fill();
      if (data && edge.output_port) context.fillText(edge.output_port, from.x + width + 2, from.y + offset - 5);
    }
  }

  function orchestration() {
    const area = $("orchestration");
    const {plan, graph, main, run} = snapshot.state;
    const runMode = run?.mode;
    area.replaceChildren();
    if (run && /^wb-[a-f0-9]{24}$/.test(snapshot.run_id)) {
      area.append(window.WorkbenchResult.panel(snapshot.run_id, run.status));
    }
    if (!run) area.append(ui("p", "Run state unavailable at this sequence.", "muted empty-state"));
    if (plan) {
      section(area, "Planner and compilation");
      const planbox = el("div", null, "pill-row");
      const stages = ["preparing", "proposing", "proposal_received", "validating", "compiling", "frozen"];
      const observed = new Set(events.filter((event) => event.sequence <= snapshot.sequence)
        .filter((event) => event.event_type === "plan.updated").map((event) => event.payload.state));
      for (const stage of stages) {
        const state = observed.has(stage) || stage === plan.state ? "observed" : "unobserved";
        if (plan.origin !== "planner" && ["proposing", "proposal_received"].includes(stage)) continue;
        planbox.append(el("span", locale.value(stage) + " · " + locale.value(state),
          state === "observed" ? "status" : "muted"));
      }
      area.append(planbox, status(plan.state));
      if (plan.proposal_nodes && plan.state !== "frozen") facts(area, {proposal_nodes: plan.proposal_nodes});
      if (plan.plan_digest) facts(area, {frozen_digest: plan.plan_digest, snapshot_commit: plan.snapshot_commit});
      for (const item of plan.diagnostics) {
        const message = el("p", errorText(item));
        message.title = item.message;
        area.append(message);
      }
    }
    if (graph) {
      section(area, "Execution graph");
      graphView(area, graph);
    } else if (runMode === "static_dag" || runMode === "planned_dag") {
      area.append(ui("p", plan?.state === "rejected" ? "Plan rejected. No execution graph was issued."
        : "Execution graph is unavailable at this sequence.", "muted"));
    }
    if (main) {
      section(area, "Main agent loop");
      facts(area, {main: main.main_id, model_requests_observed: main.requests?.length});
      for (const request of main.requests || []) {
        const item = button("", () => selectItem("request", request.request_id), selected?.id === request.request_id);
        item.dataset.selection = request.request_id;
        item.className = "trace-item";
        item.append(el("code", request.request_id), status(request.status));
        area.append(item);
      }
      if (runMode === "main_dynamic") {
        section(area, "Delegation rounds");
        if (!main.rounds?.length) area.append(ui("p", "Delegation evidence unavailable or no delegation was observed.", "muted"));
        for (const round of main.rounds || []) {
          const detail = disclosure("round:" + round.round_id,
            round.round_id + " · " + display(round.decision, "decision"));
          facts(detail, {parent: round.parent_id});
          for (const worker of round.workers) {
            const item = button("", () => selectItem("worker", worker.worker_id),
              selected?.id === worker.worker_id);
            item.dataset.selection = worker.worker_id;
            item.className = "trace-item";
            item.append(el("code", worker.worker_id), status(worker.state));
            detail.append(item);
          }
          area.append(detail);
        }
      }
    } else if (runMode === "main_direct" || runMode === "main_dynamic") {
      area.append(ui("p", "Waiting for Main execution evidence.", "muted"));
    }
    if (!graph && !main && snapshot.history_kind === "legacy_snapshot") {
      section(area, "Recorded summary", "Only a recorded snapshot is available for this run.");
    }
  }

  function contextPane(area, context) {
    if (!context?.views?.length) {
      section(area, "Context evidence", context?.protocol === "legacy"
        ? "Legacy context. Unified Context View unavailable." : "Context metadata unavailable.");
      return;
    }
    section(area, "Context provenance");
    const views = context.views;
    const current = views.find((item) => item.view_id === selectedContext) || views.at(-1);
    const controls = el("div", null, "toolbar");
    for (const item of views) {
      const control = button(item.view_id, () => {
        selectedContext = item.view_id;
        render();
      }, item === current);
      control.dataset.focusKey = "context:" + item.view_id;
      controls.append(control);
    }
    area.append(controls);
    objectFacts(area, current, ["refs"]);
    for (const ref of current.refs) {
      const block = disclosure("ref:" + current.view_id + ":" + ref.ref_id,
        (ref.block_id || ref.ref_id) + " · " + display(ref.grant?.outcome, "outcome"), true);
      objectFacts(block, ref, ["grant"]);
      if (ref.grant) objectFacts(block, ref.grant);
      area.append(block);
    }
    if (views.length > 1) {
      const other = views.find((item) => item.view_id === comparison && item !== current)
        || views.find((item) => item !== current);
      const compare = button(t("Compare with {view}", {view: other.view_id}), () => {
        comparison = comparison === other.view_id ? null : other.view_id;
        render();
      }, comparison === other.view_id);
      compare.dataset.focusKey = "compare:" + other.view_id;
      area.append(compare);
      if (comparison === other.view_id) {
        section(area, "Context comparison");
        const key = (ref) => ref.block_id ? [ref.block_id, ref.producer, ref.source_kind].join("/") : null;
        const left = new Map(other.refs.filter(key).map((ref) => [key(ref), ref]));
        const right = new Map(current.refs.filter(key).map((ref) => [key(ref), ref]));
        const rows = {};
        for (const identity of new Set([...left.keys(), ...right.keys()])) {
          const a = left.get(identity), b = right.get(identity);
          rows[identity] = !a ? t("Added") : !b ? t("Removed") :
            ["version", "digest", "resolved", "rendered"].some((name) => a[name] !== b[name])
            || a.grant?.outcome !== b.grant?.outcome
              ? t("Changed v{from} → v{to}", {from: a.version, to: b.version}) : t("Unchanged");
        }
        for (const [identity, change] of Object.entries(rows)) {
          area.append(el("p", identity + " · " + change, "mono"));
        }
        facts(area, {previous_view_fingerprint: other.view_fingerprint,
          selected_view_fingerprint: current.view_fingerprint,
          previous_rendered_fingerprint: other.rendered_fingerprint,
          selected_rendered_fingerprint: current.rendered_fingerprint,
          previous_observed_prompt_tokens: other.observed_prompt_tokens,
          selected_observed_prompt_tokens: current.observed_prompt_tokens});
      }
    }
  }

  function evidencePane(area, state) {
    const evidence = state.evidence;
    section(area, "Execution report");
    facts(area, {runtime: state.run?.status, planning: state.plan?.state,
      context_protocol: state.context?.protocol, tool_calls: state.actions?.calls?.length,
      budget_usage: state.budget?.usage_status, patch: evidence?.patch_state, public_tests: evidence?.tests?.state,
      oracle: evidence?.oracle?.state, semantic_verified: evidence?.oracle?.semantically_verified,
      cleanup: state.sandbox?.cleanup});
    if (state.run?.error) facts(area, {reason: state.run.error.code, detail: state.run.error.message});
    if (evidence?.tests) {
      section(area, "Public tests");
      objectFacts(area, evidence.tests);
    }
    if (evidence?.oracle) {
      section(area, "Independent Oracle");
      objectFacts(area, evidence.oracle);
    }
    for (const item of evidence?.artifacts || []) {
      const artifactLabel = {patch: "Workspace patch", test_summary: "Public test summary",
        oracle_summary: "Independent Oracle summary"}[item.kind];
      if (artifactLabel) section(area, artifactLabel);
      else area.append(el("h3", item.label));
      objectFacts(area, item, ["label"]);
      const cacheKey = snapshot.run_id + "/" + item.artifact_id + "/" + item.digest;
      const artifact = artifactCache.get(cacheKey);
      if (item.availability === "available" && artifact === undefined) {
        area.append(button(t(item.kind === "patch" ? "Open patch" : "Open summary"), async (event) => {
          event.currentTarget.disabled = true;
          try {
            const result = await request(runPath(snapshot.run_id) + "/artifacts/" + encodeURIComponent(item.artifact_id));
            if (result.artifact.digest !== item.digest) throw new Error("Artifact identity has changed.");
            artifactCache.set(cacheKey, result);
          } catch {
            artifactCache.set(cacheKey, null);
          }
          if (pane === "Evidence" && snapshot) inspection();
        }));
        continue;
      }
      if (!artifact || item.availability !== "available") {
        area.append(ui("p", "Artifact unavailable", "status"));
        continue;
      }
      if (artifact.format === "safe_summary") {
        const summary = el("pre", artifact.text);
        summary.tabIndex = 0;
        area.append(summary);
        continue;
      }
      const blocks = artifact.text.split(/(?=^diff --git )/m).filter(Boolean);
      const files = blocks.map((diff) => {
        const lines = diff.match(/[^\n]*\n|[^\n]+$/g) || [];
        const file = lines.find((line) => line.startsWith("+++ b/"))?.slice(6).trimEnd() || "";
        return {file, lines, added: lines.filter((line) => /^\+(?!\+\+)/.test(line)).length,
          removed: lines.filter((line) => /^-(?!--)/.test(line)).length};
      });
      for (const row of files) {
        const control = button((row.file || t("Patch")) + " +" + row.added + " −" + row.removed, () => {
          patchFile = row.file;
          render();
        }, (patchFile || files[0].file) === row.file);
        control.dataset.focusKey = "patch:" + row.file;
        area.append(control);
      }
      const chosen = files.find((row) => row.file === patchFile) || files[0];
      if (chosen) {
        const diff = el("pre");
        diff.setAttribute("role", "region");
        diff.setAttribute("aria-label", t("Unified diff"));
        diff.className = "diff";
        diff.tabIndex = 0;
        for (const line of chosen.lines) diff.append(el("span", line,
          line.startsWith("+") ? "diff-add" : line.startsWith("-") ? "diff-remove" : null));
        area.append(diff);
      }
    }
    if (state.limitations.length > 0) {
      section(area, "Evidence limitations");
      for (const cause of state.limitations) {
        area.append(el("p", locale.source(cause.area) + " · " + cause.reason_code, "muted"));
      }
    }
  }

  function inspection() {
    const area = $("inspection");
    const state = snapshot.state;
    area.replaceChildren();
    $("tabs").replaceChildren(...tabs.map((label) => {
      const tab = button(t(label), () => {
        pane = label;
        inspection();
        $("inspection").parentElement.scrollTop = 0;
        $("tabs").querySelector("[data-panel='" + label + "']")?.focus();
      }, pane === label);
      tab.dataset.panel = label;
      return tab;
    }));
    if (pane === "Context") return contextPane(area, state.context);
    if (pane === "Evidence") return evidencePane(area, state);
    if (pane === "Actions") {
      section(area, "Tool and action timeline");
      if (!state.actions) area.append(ui("p", "Action evidence unavailable at this sequence.", "muted"));
      else if (!state.actions.calls?.length) area.append(ui("p", "No calls recorded at this sequence.", "muted"));
      for (const call of state.actions?.calls || []) {
        area.append(el("h3", call.tool + " · " + locale.value(call.decision)));
        objectFacts(area, call);
      }
      if (state.actions) section(area, "Durable Action Ledger",
        state.actions.ledger?.length ? "" : "No Ledger entries recorded at this sequence.");
      for (const entry of state.actions?.ledger || []) objectFacts(area, entry);
      return;
    }
    if (pane === "Budget" || pane === "Sandbox") {
      const data = state[pane.toLowerCase()];
      section(area, pane === "Budget" ? "Request budget and metrics" : "Sandbox and workspace");
      if (data) {
        if (pane === "Budget" && data.usage_status) {
          const summary = el("div", null, "usage-summary");
          summary.dataset.usage = data.usage_status;
          const usageLabel = {reported: "Fully reported", partial: "Partially reported", unknown: "Unknown usage"};
          summary.append(ui("strong", usageLabel[data.usage_status] || "Unknown usage"));
          if (data.used_tokens != null && data.usage_status === "reported") {
            summary.append(el("span", t("{count} Tokens", {count: data.used_tokens}), "usage-amount"));
          } else if (data.usage_status === "partial") {
            summary.append(el("span", data.known_subtotal_tokens == null
              ? t("Known subtotal unavailable; total unknown.")
              : t("Known subtotal: {count} tokens; total unknown.", {count: data.known_subtotal_tokens})));
          }
          area.append(summary);
        }
        if (pane === "Budget" && data.usage_status && data.usage_status !== "reported") {
          const total = data.used_tokens;
          objectFacts(area, {...data, used_tokens: null, estimated_cost_usd_micros: null}, ["buckets"]);
          if (data.usage_status === "partial" && data.usage_basis !== "provider_observations" && total != null) {
            facts(area, {settled_request_tokens: total});
          }
        } else objectFacts(area, data, ["buckets"]);
        for (const bucket of data.buckets || []) objectFacts(area, bucket);
      } else area.append(ui("p", "Evidence unavailable at this sequence.", "muted"));
      return;
    }
    const node = selected?.kind === "node" ? state.graph?.nodes.find((item) => item.node_id === selected.id) : null;
    const worker = selected?.kind === "worker"
      ? state.main?.rounds?.flatMap((round) => round.workers).find((item) => item.worker_id === selected.id) : null;
    const request = selected?.kind === "request"
      ? state.main?.requests?.find((item) => item.request_id === selected.id) : null;
    if (node) {
      area.append(el("h3", node.title));
      facts(area, {state: node.state, actual_worker: node.worker_id, duration_ms: node.duration_ms,
        reason: node.reason_code, blocked_by: node.blocked_by, published_ports: node.published_ports,
        result_available: node.result_available});
      section(area, "Frozen specification");
      facts(area, {node_id: node.node_id, profile: node.profile_alias, tools: node.granted_tools,
        read_paths: node.read_paths, write_paths: node.write_paths, output_ports: node.output_ports});
      for (const edge of state.graph.edges.filter((item) => item.target_node === node.node_id && item.kind === "binding")) {
        facts(area, {binding: edge.input_slot, source: edge.source_node || edge.evidence_id, producer_port: edge.output_port});
      }
    } else if (worker || request) {
      section(area, worker ? "Worker details" : "Model request");
      objectFacts(area, worker || request);
    } else {
      section(area, "Run evidence", "Choose a node or worker to inspect its recorded details.");
      facts(area, {profile: state.run?.profile_id, history: snapshot.history_kind});
    }
  }



  function errorText(error) {
    if (typeof error === "string") return t(error);
    if (error.code) return (locale.error(error.code) || t("Workbench request failed.")) + " · " + error.code;
    return t(error.key || "Workbench request failed.");
  }

  function uiError(key) {
    return Object.assign(new Error(key), {key});
  }

  const runPath = (id) => "/runs/" + encodeURIComponent(id);

  async function request(path, options) {
    const response = await fetch(apiRoot + path, {cache: "no-store", ...options});
    let data;
    try { data = await response.json(); } catch { throw uiError("Workbench request failed."); }
    if (!response.ok) {
      throw Object.assign(new Error(data.error?.message), {code: data.error?.code});
    }
    return data;
  }

  function disconnect() {
    stream?.close();
    stream = null;
    clearTimeout(reconnectTimer);
  }

  function mergeEvents(items) {
    const combined = new Map(events.map((item) => [item.event_id, item]));
    for (const item of items) combined.set(item.event_id, item);
    events = [...combined.values()].sort((a, b) => a.sequence - b.sequence);
  }

  async function historyPage(reset = false) {
    let page;
    try {
      page = await request("/runs?limit=50&offset=" + (reset ? 0 : historyOffset || 0));
      historyUnavailable = false;
    } catch (error) {
      historyUnavailable = true;
      history();
      throw error;
    }
    if (reset) historyItems.length = 0;
    const keys = new Set(historyItems.map((item) => item.run_id));
    for (const item of page.items) if (!keys.has(item.run_id)) historyItems.push(item);
    historyOffset = page.next_offset;
    history();
  }

  function recordStatus() {
    const run = snapshot?.state.run;
    if (!run) return;
    const index = historyItems.findIndex((item) => item.run_id === run.run_id);
    if (index === -1) historyItems.unshift(run);
    else historyItems[index] = run;
  }

  function monitor(detail, token) {
    if (detail.history_kind !== "journal" || terminal.has(detail.state.run?.status)) return;
    const source = new EventSource(apiRoot + runPath(detail.run_id) + "/stream?after=" +
      encodeURIComponent(detail.cursor));
    stream = source;
    source.onopen = () => {
      if (token !== loadToken || stream !== source) return;
      statusText = "Live";
      header();
    };
    const reset = () => {
      if (token !== loadToken || stream !== source) return;
      disconnect();
      statusText = "Reconnecting";
      noticeText = "Connection interrupted. The last confirmed snapshot is still visible.";
      header();
      reconnectTimer = setTimeout(() => openRun(detail.run_id, {preserve: true}), 750);
    };
    source.addEventListener("workbench", (message) => {
      if (token !== loadToken || stream !== source || view !== "Live") return;
      try {
        const event = JSON.parse(message.data);
        if (message.lastEventId !== event.event_id) throw new Error("Unexpected SSE identity");
        const next = applyEvent(snapshot, event);
        if (next === snapshot) return;
        snapshot = next;
        mergeEvents([event]);
        recordStatus();
        if (terminal.has(snapshot.state.run?.status)) {
          disconnect();
          statusText = "Stream complete";
        }
        render();
      } catch {
        reset();
      }
    });
    source.addEventListener("reset", reset);
    source.onerror = reset;
  }

  async function replayPages(id, through, token) {
    const base = runPath(id) + "/replay";
    const entries = [];
    let next = null;
    let baseline;
    let watermark = through;
    do {
      const query = new URLSearchParams({limit: "200"});
      if (next) query.set("after", next);
      if (watermark) query.set("through", watermark);
      const value = await request(base + "?" + query);
      if (token !== loadToken) return null;
      if (!baseline) baseline = loadSnapshot(value.baseline);
      if (watermark && value.through !== watermark) throw uiError("Replay watermark changed.");
      if (next && value.baseline.cursor !== next) throw uiError("Replay page is out of sequence.");
      watermark = value.through;
      entries.push(...value.events);
      if (next && value.next_after === next) throw uiError("Replay page did not advance.");
      next = value.next_after;
    } while (next);
    return {baseline, entries};
  }

  async function openRun(id, {preserve = false, submitted = null} = {}) {
    disconnect();
    stop();
    const token = ++loadToken;
    active = id;
    view = "Live";
    replayBase = null;
    if (!preserve) {
      snapshot = null;
      events = [];
      selected = null;
      selectedContext = null;
      comparison = null;
      patchFile = null;
      pane = "Selection";
    }
    noticeText = "";
    statusText = "Loading snapshot";
    render();
    if (!preserve) expandedSections.clear();
    try {
      const detail = loadSnapshot(submitted || await request(runPath(id)));
      if (token !== loadToken) return;
      snapshot = detail;
      view = detail.history_kind === "legacy_snapshot" ? "History" : "Live";
      statusText = view === "History" ? "Historical snapshot"
        : terminal.has(detail.state.run?.status) ? "Stream complete" : "Connecting";
      const url = "/workbench/runs/" + encodeURIComponent(id);
      if (location.pathname !== url) window.history.replaceState(null, "", url);
      recordStatus();
      render();
      monitor(detail, token);
      if (detail.sequence > 0 && detail.history_kind === "journal") {
        replayPages(id, detail.cursor, token).then((partial) => {
          if (partial && token === loadToken) {
            mergeEvents(partial.entries);
            timeline();
          }
        }).catch(() => {
          if (token === loadToken) {
            noticeText = "Earlier events are temporarily unavailable.";
            header();
          }
        });
      }
    } catch (error) {
      if (token !== loadToken) return;
      statusText = "Backend unavailable";
      noticeText = error;
      header();
    }
  }

  async function openReplay() {
    const id = active;
    if (!id || !snapshot) return;
    const previous = snapshot;
    const watermark = snapshot.cursor;
    disconnect();
    stop();
    const token = ++loadToken;
    statusText = "Loading replay";
    header();
    try {
      const page = await replayPages(id, watermark, token);
      if (!page || token !== loadToken) return;
      replayBase = page.baseline;
      events = page.entries;
      view = "Replay";
      statusText = "Replay";
      noticeText = "";
      setSequence(0);
    } catch (error) {
      if (token === loadToken) {
        statusText = "Replay unavailable";
        noticeText = error;
        header();
        if (view === "Live") monitor(previous, token);
      }
    }
  }

  function setSequence(value) {
    if (!replayBase) return;
    snapshot = replay(replayBase, events, value);
    render();
    const list = $("events");
    const current = list.querySelector("[aria-current=step]");
    if (current) {
      const row = current.getBoundingClientRect();
      const bounds = list.getBoundingClientRect();
      if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom + 5;
      else if (row.top < bounds.top) list.scrollTop += row.top - bounds.top - 5;
    }
  }

  function timeline() {
    const list = $("events");
    const options = [...new Set(events.map((item) => item.source))];
    $("event-filter").replaceChildren(new Option(t("All"), ""),
      ...options.map((source) => new Option(locale.source(source), source)));
    $("event-filter").value = timelineFilter;
    const relevant = events.filter((item) => (view === "Replay" || item.sequence <= snapshot?.sequence)
      && (!timelineFilter || item.source === timelineFilter));
    list.replaceChildren(...relevant.map((item) => {
      const row = el("li");
      const control = button("", async () => {
        stop();
        if (view !== "Replay") await openReplay();
        if (view === "Replay") setSequence(item.sequence);
      });
      control.dataset.focusKey = item.event_id;
      control.append(el("code", String(item.sequence)), el("span", locale.event(item.event_type)),
        el("small", locale.source(item.source)));
      control.title = [item.event_type, item.source, item.occurred_at || item.recorded_at].filter(Boolean).join(" · ");
      if (view === "Replay" && snapshot?.sequence === item.sequence) control.setAttribute("aria-current", "step");
      row.append(control);
      return row;
    }));
    if (!relevant.length) list.append(ui("li", snapshot?.history_kind === "legacy_snapshot"
      ? "Snapshot only." : "No events loaded.", "muted"));
    $("transport").hidden = view !== "Replay";
    $("seek").max = events.at(-1)?.sequence || 0;
    $("seek").value = snapshot?.sequence || 0;
    $("position").value = (snapshot?.sequence || 0) + " / " + ($("seek").max || 0);
    const atEnd = snapshot?.sequence >= Number($("seek").max);
    $("play").disabled = Boolean(timer) || atEnd;
    $("pause").disabled = !timer;
    $("step").disabled = atEnd;
  }

  function render() {
    if (snapshot) document.dispatchEvent(new CustomEvent("workbench-selection", {
      detail: {runId: snapshot.run_id, nodeId: selected?.id}
    }));
    const data = document.activeElement?.dataset || {};
    const key = ["focusKey", "selection", "panel", "runId"].find((item) => data[item]);
    for (const summary of document.querySelectorAll("details > summary[data-focus-key]")) {
      expandedSections.set(summary.dataset.focusKey, summary.parentElement.open);
    }
    const graph = $("orchestration").querySelector(".graph-scroll");
    const oldScroll = graph ? [graph.scrollLeft, graph.scrollTop] : null;
    const oldTimelineScroll = $("events").scrollTop;
    const side = $("inspection").parentElement;
    const oldInspectorScroll = side.scrollTop;
    header();
    history();
    timeline();
    if (snapshot) {
      orchestration();
      inspection();
    } else {
      $("orchestration").replaceChildren(ui("p", "Select a run to inspect its execution.", "muted empty-state"));
      $("inspection").replaceChildren(ui("p", "No run selected.", "muted"));
      $("tabs").replaceChildren();
    }
    if (oldScroll) $("orchestration").querySelector(".graph-scroll")?.scrollTo(...oldScroll);
    $("events").scrollTop = oldTimelineScroll;
    side.scrollTop = oldInspectorScroll;
    if (key) {
      const replacement = [...document.querySelectorAll("[data-focus-key], [data-selection], [data-panel], [data-run-id]")]
        .find((item) => item.dataset[key] === data[key]);
      replacement?.focus({preventScroll: true});
    }
  }

  $("live").addEventListener("click", () => { if (active) openRun(active, {preserve: true}); });
  $("replay").addEventListener("click", openReplay);
  $("cancel").addEventListener("click", async () => {
    if (!active || view !== "Live") return;
    const id = active;
    $("cancel").disabled = true;
    try {
      await request(runPath(id) + "/cancel", {method: "POST"});
    } catch (error) {
      if (id === active) {
        noticeText = error;
        header();
      }
    }
  });
  $("seek").addEventListener("input", () => setSequence(Number($("seek").value)));
  $("step").addEventListener("click", () => {
    stop();
    setSequence(Math.min(events.at(-1)?.sequence || 0, snapshot.sequence + 1));
  });
  $("play").addEventListener("click", () => {
    stop();
    timer = setInterval(() => {
      if (!snapshot || snapshot.sequence >= (events.at(-1)?.sequence || 0)) stop();
      else setSequence(snapshot.sequence + 1);
    }, 500);
    timeline();
  });
  $("pause").addEventListener("click", stop);
  $("history-filter").addEventListener("change", history);
  $("event-filter").addEventListener("change", (event) => {
    timelineFilter = event.target.value;
    timeline();
    $("event-filter").focus();
  });
  function loadHistory(reset) {
    const hadHistoryError = historyUnavailable;
    return historyPage(reset).then(() => {
      if (hadHistoryError) noticeText = "";
      if (!active) statusText = "Ready";
      history();
      header();
    }).catch((error) => {
      if (!active) statusText = "Backend unavailable";
      noticeText = error;
      header();
    });
  }
  $("more-runs").addEventListener("click", () => loadHistory(false));
  $("reload-history").addEventListener("click", () => loadHistory(true));

  const form = $("run-form");
  let designer = null;
  const currentMode = () => capabilities?.modes.find((item) =>
    item.mode === form.mode.value && item.task_type === form.task_type.value);
  const canLaunch = (item) => item?.features.some((feature) =>
    feature.key === "launch" && feature.status === "SUPPORTED_WITH_CONDITIONS");

  function profileLabel(id, label) {
    const builtIn = {workflow: "Research and review", direct: "Direct coding", dynamic: "Dynamic coding"};
    for (const [prefix, key] of [["Design · ", "Custom graph · {fixture}"], ["Plan · ", "Plan · {fixture}"], ["Governed coding · ", "Governed coding · {fixture}"]]) {
      if (label.startsWith(prefix)) return t(key, {fixture: label.slice(prefix.length)});
    }
    return Object.hasOwn(builtIn, id) && label === builtIn[id] ? t(label) : label;
  }

  function formLabel(key, field = false) {
    const label = el("label");
    const name = field ? el("span", locale.field(key)) : ui("span", key);
    if (field) name.dataset.fieldLabel = key;
    label.append(name);
    return label;
  }

  function projectCreator(target) {
    const details = el("details");
    const input = el("input");
    input.maxLength = 64;
    const label = formLabel("Project name");
    label.append(input);
    const create = button(t("Create project"), async () => {
      if (create.disabled) return;
      create.disabled = true;
      try {
        const project = await request("/projects", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({name: input.value.trim()})});
        await refreshCapabilities();
        formError = null;
        $("form-error").textContent = "";
        formOptions(false, "project:" + form.mode.value + ":" + project.id);
      } catch (error) {
        formError = error;
        $("form-error").textContent = errorText(error);
      } finally { create.disabled = false; }
    });
    create.dataset.i18n = "Create project";
    input.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); create.click(); }
    });
    details.append(ui("summary", "New project"), label, create);
    target.append(details);
  }

  function formOptions(preserveChoice = false, preferredProfile = null) {
    const current = form.elements.namedItem("profile_id")?.value;
    const item = currentMode();
    designer = null;
    const target = $("submit-options");
    target.replaceChildren();
    form.querySelector('[type="submit"]').disabled = !canLaunch(item);
    const projectMode = item?.task_type === "coding" && capabilities.projects_enabled;
    if (projectMode) projectCreator(target);
    if (!canLaunch(item) || !item.profiles.length) {
      target.append(ui("p", "No Host profile is available for this mode and task type.", "muted"));
      return;
    }
    const profileControl = formLabel(projectMode ? "Run project" : "Host profile");
    const profiles = el("select");
    profiles.name = "profile_id";
    for (const profile of item.profiles) {
      const label = profile.project_name || (projectMode && profile.fixtures.length === 1
        ? profile.fixtures[0] : profileLabel(profile.id, profile.label));
      const option = el("option", label);
      option.value = profile.id;
      if (!projectMode) option.dataset.profileId = profile.id;
      option.dataset.label = profile.label;
      profiles.append(option);
    }
    if (item.profiles.some(p => p.id === preferredProfile)) profiles.value = preferredProfile;
    if (preserveChoice && item.profiles.some((profile) => profile.id === current)) profiles.value = current;
    profiles.addEventListener("change", () => formOptions(true));
    profileControl.append(profiles);
    target.append(profileControl);

    const profile = item.profiles.find((row) => row.id === profiles.value);
    facts(target, {model: profile.model, context_protocol: profile.context_protocol});
      if (item.task_type === "mcp") {
        form.querySelector('[type="submit"]').disabled = true;
        const link = el("a", "打开 Tools & Approvals，选择 Host 配置的本地工具");
        link.href = "/workbench?view=tools";
        target.append(link);
        return;
      }
      if (profile.fixtures.length) {
      const label = formLabel("Approved fixture or workspace");
      const select = el("select");
      select.name = "fixture_id";
      for (const fixture of profile.fixtures) {
        const option = el("option", fixture);
        option.value = fixture;
        select.append(option);
      }
      label.append(select);
      if (projectMode && profile.fixtures.length === 1) label.hidden = true;
      target.append(label);
    } else if (item.mode !== "static_dag" || item.task_type !== "no_tools") {
      form.querySelector('[type="submit"]').disabled = true;
      target.append(ui("p", "No workspace has been approved for this profile.", "muted"));
    }
    for (const [name, value, max] of [
      ["budget_tokens", profile.budget_default, 2000000],
      ["max_turns", profile.max_turns_default, 40]
    ]) {
      if (value === null) continue;
      const label = formLabel(name, true);
      const input = el("input");
      Object.assign(input, {name, type: "number", min: "1", max: String(max), value: String(value), required: true});
      label.append(input);
      target.append(label);
    }
    if (profile.graph_required) {
      const label = formLabel("Static graph · Plan IR v1 (JSON)");
      const input = el("textarea");
      Object.assign(input, {name: "graph", rows: 8, required: true, spellcheck: false,
        placeholder: '{"nodes":[{"node_id":"final","title":"Summarize","objective":"Summarize the task","profile_alias":"general_worker"}],"final_node":"final"}'});
      label.append(input);
      target.append(label);
      if (!profile.project_name) designer = window.WorkbenchDesigner.mount(target, profile, input);
      else input.closest("label").hidden = true;
    }
    if (profile.project_name) {
      const submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      const hint = ui("p", "Loading project…", "muted");
      target.append(hint);
      return request("/projects/" + encodeURIComponent(profile.fixtures[0])).then(info => {
        if (!hint.isConnected) return;
        const commit = el("input");
        Object.assign(commit, {type: "hidden", name: "project_commit", value: info.commit});
        target.append(commit);
        hint.textContent = t("Starting version") + " · " + info.commit.slice(0, 12) + " · " +
          t("Each run uses its own sandbox.");
        if (profile.graph_required) {
          designer = window.WorkbenchDesigner.mount(target, {...profile, design_paths:info},
            form.elements.namedItem("graph"));
        }
        submit.disabled = false;
      }).catch(error => {
        if (hint.isConnected) hint.textContent = errorText(error);
      });
    }
  }

  function taskTypes() {
    const types = capabilities.modes.filter((item) => item.mode === form.mode.value);
    form.task_type.replaceChildren(...types.map((item) => {
      const option = el("option", locale.value(item.task_type));
      option.dataset.i18nValue = item.task_type;
      option.value = item.task_type;
      return option;
    }));
    const coding = capabilities.projects_enabled && types.find(item => item.task_type === "coding");
    if (coding) form.task_type.value = coding.task_type;
    else if (types.some(canLaunch)) form.task_type.value = types.find(canLaunch).task_type;
    formOptions();
  }

  function refreshCapabilities() {
    cataloguePromise = request("/capabilities").then((value) => {
      capabilities = value;
      $("design-static").hidden = !value.modes.some(item => item.mode === "static_dag" &&
        canLaunch(item) && item.profiles.some(profile => profile.graph_required));
      return value;
    });
    return cataloguePromise;
  }

  form.mode.addEventListener("change", taskTypes);
  form.task_type.addEventListener("change", () => formOptions());
  $("new-run").addEventListener("click", async () => {
    try {
      await refreshCapabilities();
      taskTypes();
      formError = null;
      $("form-error").textContent = "";
      $("submission").showModal();
    } catch (error) {
      cataloguePromise = null;
      noticeText = error;
      header();
    }
  });
  $("design-static").addEventListener("click", async () => {
    const options = capabilities.modes.filter(item => item.mode === "static_dag" && canLaunch(item)
      && item.profiles.some(p => p.graph_required));
    const item = options.find(item => item.task_type === "coding") || options[0];
    if (!item) return;
    form.mode.value = "static_dag";
    taskTypes();
    form.task_type.value = item.task_type;
    formOptions();
    form.elements.namedItem("profile_id").value = item.profiles.find(p => p.graph_required).id;
    const ready = formOptions(true);
    formError = null;
    $("form-error").textContent = "";
    $("submission").showModal();
    await ready;
    if (designer) designer.open();
  });
  $("close-form").addEventListener("click", () => $("submission").close());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const control = form.querySelector('[type="submit"]');
    if (control.disabled) return;
    const values = Object.fromEntries(new FormData(form));
    formError = null;
    $("form-error").textContent = "";
    try {
      if (designer) {
        try { values.graph = designer.build(values.goal); }
        catch (error) { throw uiError(error instanceof SyntaxError ? "Enter valid Plan IR JSON." : error.message); }
      }
      for (const key of ["budget_tokens", "max_turns"]) if (Object.hasOwn(values, key)) values[key] = Number(values[key]);
      control.disabled = true;
      const detail = await request("/runs", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(values)});
      $("submission").close();
      await openRun(detail.run_id, {submitted: detail});
    } catch (error) {
      formError = error;
      $("form-error").textContent = errorText(error);
    } finally {
      control.disabled = false;
    }
  });

  for (const id of ["language", "form-language"]) {
    $(id).addEventListener("change", (event) => changeLanguage(event.target.value));
  }
  changeLanguage(locale.language());
  refreshCapabilities().catch(() => {
    cataloguePromise = null;
    statusText = "Backend unavailable";
    header();
  });
  loadHistory(true);
  const deepLink = /^\/workbench\/runs\/([^/]+)$/.exec(location.pathname);
  if (deepLink) openRun(decodeURIComponent(deepLink[1]));
})();
