(function (root) {
  "use strict";
  const domains = new Set([
    "run", "plan", "graph", "main", "context", "actions", "budget", "sandbox", "evidence", "limitations", "observations", "governance"
  ]);
  const terminal = new Set(["completed", "failed", "cancelled", "interrupted"]);
  const clone = (value) => structuredClone(value);

  function parseCursor(value) {
    const match = /^([A-Za-z0-9_-]{1,80}):([0-9]{1,16})$/.exec(value);
    if (!match) throw new Error("INVALID_CURSOR");
    const sequence = Number(match[2]);
    if (!Number.isSafeInteger(sequence) || String(sequence) !== match[2]) {
      throw new Error("INVALID_CURSOR");
    }
    return {generation: match[1], sequence};
  }

  function loadSnapshot(snapshot) {
    const parsed = parseCursor(snapshot.cursor);
    if (snapshot.schema_version !== 1 || snapshot.sequence !== parsed.sequence ||
        (snapshot.state.run && snapshot.state.run.run_id !== snapshot.run_id)) {
      throw new Error("INVALID_SNAPSHOT");
    }
    return clone(snapshot);
  }

  function applyEvent(snapshot, message) {
    if (snapshot.history_kind !== "journal") throw new Error("SNAPSHOT_ONLY");
    const current = parseCursor(snapshot.cursor);
    const next = parseCursor(message.event_id);
    if (message.schema_version !== 1 || message.run_id !== snapshot.run_id ||
        next.generation !== current.generation || next.generation !== message.generation ||
        message.sequence !== next.sequence || next.sequence === 0) {
      throw new Error("CURSOR_MISMATCH");
    }
    if (next.sequence <= current.sequence) return snapshot;
    if (next.sequence !== current.sequence + 1) throw new Error("EVENT_GAP");
    if (terminal.has(snapshot.state.run?.status)) throw new Error("EVENT_AFTER_TERMINAL");
    const domain = message.event_type.replace(/\.updated$/, "");
    if (!domains.has(domain) || message.event_type !== domain + ".updated") {
      throw new Error("UNSUPPORTED_EVENT");
    }
    if (domain === "run" && message.payload?.run_id !== message.run_id) {
      throw new Error("RUN_ID_MISMATCH");
    }
    return {
      ...snapshot,
      cursor: message.event_id,
      sequence: message.sequence,
      state: {...snapshot.state, [domain]: clone(message.payload)}
    };
  }

  function replay(baseline, events, until = Infinity) {
    let snapshot = loadSnapshot(baseline);
    for (const event of events) {
      if (event.sequence > until) break;
      snapshot = applyEvent(snapshot, event);
    }
    return snapshot;
  }

  const api = Object.freeze({parseCursor, loadSnapshot, applyEvent, replay});
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.WorkbenchProjection = api;
})(globalThis);
