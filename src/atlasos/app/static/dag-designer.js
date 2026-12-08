(() => {
  "use strict";
  const {t} = window.WorkbenchLocale;
  const modal = document.getElementById("dag-designer");
  const drafts = new Map();
  const roles = ["general_worker", "research_worker", "data_worker", "coding_worker"];
  function element(tag, text, cls) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function button(text, action) {
    const el = element("button", text);
    el.type = "button";
    el.onclick = action;
    return el;
  }
  function field(parent, name, control) {
    const label = element("label");
    label.append(element("span", t(name)), control);
    parent.append(label);
  }
  function choice(value, label) {
    const option = element("option", label);
    option.value = value;
    return option;
  }
  function node(id, title, role, objective, deps = []) {
    return {id, title, role, objective, deps, reads: [], writes: []};
  }
  function initial(profile) {
    const writing = profile.task_type === "coding";
    const nodes = [node("inspect", t("Analyze"), "research_worker", t("Analyze the following task: {goal}"))];
    if (writing && profile.design_paths?.write.length !== 0) {
      const path = profile.design_paths?.write[0];
      nodes[0].title = t("Inspect files");
      nodes[0].reads = path ? [path] : [];
      nodes.push(node("implement", t("Implement"), "coding_worker",
        t("Implement the requested change using the assigned files: {goal}"), ["inspect"]));
      nodes[1].reads = path ? [path] : [];
      nodes[1].writes = path ? [path] : [];
    }
    if (writing && !nodes[0].reads.length && profile.design_paths?.read.length) {
      nodes[0].reads = [profile.design_paths.read[0]];
    }
    nodes.push(node("final", t("Summarize"), "general_worker",
      t("Answer the user using the upstream results: {goal}"), [nodes.at(-1).id]));
    return {nodes, final: "final"};
  }
  function layers(nodes) {
    const done = new Set(), waves = [];
    while (done.size < nodes.length) {
      const ready = nodes.filter(n => !done.has(n.id) && n.deps.every(id => done.has(id)));
      if (!ready.length) return null;
      waves.push(ready);
      ready.forEach(n => done.add(n.id));
    }
    return waves;
  }
  function compile(draft, goal) {
    const {nodes, final} = draft;
    const fail = msg => { throw new Error(t(msg)); };
    const waves = layers(nodes);
    if (new Set(nodes.map(n=>n.title.trim())).size !== nodes.length) fail("Choose a distinct title for each node.");
    if (!waves) fail("Dependencies contain a cycle.");
    if (nodes.some(n => n.id !== final && !nodes.some(other => other.deps.includes(n.id))) ||
        nodes.some(n => n.deps.includes(final))) fail("Every node must lead to the final node.");
    if (nodes.filter(n => n.writes.length).length > 1) fail("Only one node may write files.");
    const edges = [], bindings = [];
    const specs = nodes.map(n => {
      const objective = n.objective.trim().replaceAll("{goal}", () => goal);
      if (!n.title.trim() || !objective || objective.length > 4000)
        fail("Enter a title and a task of up to 4000 characters for each node.");
      if (n.id === final && (n.reads.length || n.writes.length)) fail("The final node must use upstream results only.");
      if (n.writes.length && n.role !== "coding_worker") fail("Select coding_worker for the writer.");
      for (const id of n.deps) {
        edges.push({source_node:id, target_node:n.id});
        bindings.push({source_kind:"task_output", producer_node:id, consumer_node:n.id,
          input_slot:"from_" + id.replaceAll("-", "_")});
      }
      return {node_id:n.id, title:n.title.trim(), objective, profile_alias:n.role,
        workspace_intent:{mode:n.writes.length ? "write_paths" : "read_only",
          read_paths:[...new Set([...n.reads,...n.writes])], paths:n.writes}};
    });
    return {nodes:specs, execution_edges:edges, context_bindings:bindings, final_node:final};
  }
  function open(profile, entry, onSave) {
    const draft = structuredClone(entry.graph);
    let selected = draft.nodes[0].id;
    let next = 1, observer;
    modal.replaceChildren();
    const head = element("header", null, "section-header");
    const close = button(t("Close"), () => modal.close());
    const heading = element("h2", t("Static DAG designer"));
    heading.id = "dag-title";
    head.append(heading, close);
    const columns = element("div", null, "dag-columns");
    const left = element("div", null, "dag-left");
    const board = element("div", null, "dag-board");
    const detail = element("div", null, "dag-detail");
    const error = element("p", "", "dag-error");
    error.setAttribute("role", "alert");
    const footer = element("footer", null, "section-header");
    const add = button(t("Add node"), () => {
      while (draft.nodes.some(n => n.id === "task-" + next)) next++;
      const id = "task-" + next++;
      draft.nodes.push(node(id, t("New node") + " " + id.slice(5), "general_worker", "{goal}"));
      draft.nodes.find(n => n.id === draft.final).deps.push(id);
      selected = id;
      render();
    });
    const apply = button(t("Use this graph"), () => {
      try {
        compile(draft, document.querySelector('#run-form [name=goal]').value.trim() || "{goal}");
        entry.graph = draft;
        onSave();
        modal.close();
      } catch (e) { error.textContent = e.message; }
    });
    apply.className = "primary";
    footer.append(add, apply);
    left.append(board);
    columns.append(left, detail);
    modal.append(head, columns, error, footer);
    function draw() {
      observer?.disconnect();
      board.replaceChildren();
      const layout = element("div", null, "dag-layout");
      const canvas = element("canvas");
      canvas.setAttribute("aria-hidden","true");
      layout.append(canvas);
      const cards = new Map();
      for (const wave of layers(draft.nodes) || [draft.nodes]) {
        const row = element("div", null, "dag-wave");
        for (const n of wave) {
          const card = button("", () => { selected = n.id; render(); });
          card.className = "dag-node";
          card.setAttribute("aria-pressed", String(selected === n.id));
          card.append(element("strong", n.title || n.id), element("small", n.id === draft.final ? t("Final node") : n.role));
          row.append(card);
          cards.set(n.id, card);
        }
        layout.append(row);
      }
      board.append(layout);
      function paint() {
        const bounds = layout.getBoundingClientRect();
        if (!bounds.width || !bounds.height) return;
        canvas.width = Math.ceil(bounds.width * devicePixelRatio);
        canvas.height = Math.ceil(bounds.height * devicePixelRatio);
        const ctx = canvas.getContext("2d");
        ctx.scale(devicePixelRatio, devicePixelRatio);
        ctx.strokeStyle = "#86baff";
        ctx.lineWidth = 2;
        for (const n of draft.nodes) for (const dep of n.deps) {
          const a = cards.get(dep).getBoundingClientRect(), b = cards.get(n.id).getBoundingClientRect();
          const x = a.right - bounds.left, y = a.top + a.height / 2 - bounds.top;
          const x2 = b.left - bounds.left, y2 = b.top + b.height / 2 - bounds.top;
          const mid = (x + x2) / 2;
          ctx.beginPath(); ctx.moveTo(x,y); ctx.bezierCurveTo(mid,y,mid,y2,x2,y2);
          ctx.moveTo(x2-5,y2-3); ctx.lineTo(x2,y2); ctx.lineTo(x2-5,y2+3); ctx.stroke();
        }
      }
      observer = new ResizeObserver(paint);
      observer.observe(layout);
      paint();
    }
    function editPaths(n, key, paths) {
      const label = key === "reads" ? "Readable files" : "Writable files";
      if (paths == null) {
        const input = element("textarea");
        input.placeholder = t("One approved relative path per line");
        input.value = n[key].join("\n");
        input.oninput = () => { n[key] = [...new Set(input.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean))]; };
        field(detail, label, input);
      } else if (paths.length) {
        checks(label, paths.map(p=>[p,p]), n[key]);
      }
    }
    function checks(title, values, chosen) {
      const group = element("fieldset");
      group.append(element("legend", t(title)));
      for (const [id,label] of values) {
        const line = element("label", null, "dag-check");
        const check = element("input");
        check.type = "checkbox";
        check.checked = chosen.includes(id);
        check.onchange = () => {
          if (check.checked) chosen.push(id); else chosen.splice(chosen.indexOf(id), 1);
          error.textContent = layers(draft.nodes) ? "" : t("Dependencies contain a cycle.");
          draw();
        };
        line.append(check, document.createTextNode(label));
        group.append(line);
      }
      detail.append(group);
    }
    function render() {
      const n = draft.nodes.find(item => item.id === selected);
      error.textContent = "";
      detail.replaceChildren();
      const title = element("input");
      title.maxLength = 120;
      title.value = n.title;
      title.oninput = () => { n.title = title.value; draw(); };
      field(detail, "Node title", title);
      const objective = element("textarea");
      objective.value = n.objective; objective.rows = 3; objective.maxLength = 4000;
      objective.oninput = () => { n.objective = objective.value; };
      field(detail, "Node task ({goal} inserts the run goal)", objective);
      const role = element("select");
      role.append(...roles.map(r => choice(r,r))); role.value = n.role;
      role.onchange = () => { n.role = role.value; render(); };
      field(detail, "Worker role", role);
      const others = draft.nodes.filter(item => item.id !== n.id);
      if (others.length) checks("Wait for and receive output from", others.map(item=>[item.id,item.title]), n.deps);
      if (profile.task_type === "coding" && n.id !== draft.final) {
        editPaths(n, "reads", profile.design_paths?.read);
        if (n.role === "coding_worker" || n.writes.length) editPaths(n,"writes",profile.design_paths?.write);
      }
      const last = element("select");
      for (const item of draft.nodes) {
        const option = choice(item.id,item.title);
        option.disabled = Boolean(item.reads.length || item.writes.length);
        last.append(option);
      }
      last.value = draft.final;
      last.onchange = () => { draft.final = last.value; render(); };
      field(detail,"Final node",last);
      const remove = button(t("Remove node"), () => {
        draft.nodes = draft.nodes.filter(item=>item.id !== n.id);
        draft.nodes.forEach(item=>{ item.deps = item.deps.filter(id=>id !== n.id); });
        selected = draft.final; render();
      });
      remove.disabled = n.id === draft.final;
      detail.append(remove);
      add.disabled = draft.nodes.length >= 8;
      draw();
    }
    modal.onclose = () => observer?.disconnect();
    modal.showModal();
    render();
    close.focus();
  }
  window.WorkbenchDesigner = {
    mount(parent, profile, advancedInput) {
      if (!drafts.has(profile.id)) drafts.set(profile.id, {graph:initial(profile), advanced:false, json:""});
      const entry = drafts.get(profile.id);
      const summary = element("p", null, "muted");
      const useDesign = () => {
        entry.advanced = false;
        advanced.checked = false;
        update();
      };
      const design = button(t("Edit graph"), () => open(profile, entry, useDesign));
      const advanced = element("input");
      advanced.type = "checkbox"; advanced.checked = entry.advanced;
      const label = element("label",null,"dag-check");
      label.append(advanced, document.createTextNode(t("Use Plan IR JSON")));
      const update = () => {
        summary.textContent = entry.graph.nodes.map(n=>n.title).join(" · ");
        design.hidden = summary.hidden = advanced.checked;
        advancedInput.closest("label").hidden = !advanced.checked;
        advancedInput.disabled = !advanced.checked;
        advancedInput.required = advanced.checked;
      };
      advancedInput.value = entry.json;
      advancedInput.oninput = () => { entry.json = advancedInput.value; };
      advanced.onchange = () => {
        entry.advanced = advanced.checked;
        if (advanced.checked && !entry.json) {
          try {
            entry.json = JSON.stringify(compile(entry.graph, document.querySelector('#run-form [name=goal]').value || "{goal}"), null, 2);
          } catch {
            entry.json = "";
          }
          advancedInput.value = entry.json;
        }
        update();
      };
      parent.append(design,summary,label); update();
      return {
        open:()=>open(profile,entry,useDesign),
        build:goal=>advanced.checked ? JSON.parse(advancedInput.value) : compile(entry.graph,goal)
      };
    }
  };
})();
