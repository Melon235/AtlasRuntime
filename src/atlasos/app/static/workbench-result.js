(() => {
  "use strict";
  const {t} = window.WorkbenchLocale;
  const terminal = new Set(["completed", "failed", "interrupted", "cancelled"]);
  let cachedId, pending;
  function load(id) {
    if (cachedId !== id || !pending) {
      cachedId = id;
      pending = fetch("/api/workbench/v1/runs/" + encodeURIComponent(id) + "/result",
        {cache: "no-store"}).then(async response => {
          if (response.status === 403) return {restricted: true};
          if (!response.ok) throw new Error("RESULT_UNAVAILABLE");
          return response.json();
        }).catch(error => {
          if (cachedId === id) pending = null;
          throw error;
        });
    }
    return pending;
  }
  function append(parent, tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  window.WorkbenchResult = {
    panel(id, status) {
      const card = document.createElement("section");
      card.className = "wb-result";
      append(card, "h2", t("Final result"));
      if (!terminal.has(status)) {
        append(card, "p", t("The result will appear when the run finishes."));
        return card;
      }
      const body = append(card, "div", t("Loading result…"));
      load(id).then(value => {
        body.replaceChildren();
        if (value.restricted) {
          append(body, "p", t("Private run results are available in the local execution Workbench."));
          return;
        }
        if (!value.recorded) {
          append(body, "p", t("This run has no saved final answer or file list."));
          return;
        }
        if (value.answer) {
          append(body, "pre", value.answer);
          const download = append(body, "button", t("Download answer (.txt)"));
          download.type = "button";
          download.onclick = () => {
            const url = URL.createObjectURL(new Blob([value.answer], {type: "text/plain;charset=utf-8"}));
            const link = document.createElement("a");
            link.href = url;
            link.download = id + "-answer.txt";
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          };
        } else append(body, "p", t("No final answer was returned."));
        append(body, "h3", t("Output files"));
        if (value.files.length) {
          const list = append(body, "ul", "");
          for (const path of value.files) append(list, "li", path);
        } else append(body, "p", t("No output files recorded."));
      }).catch(() => {
        body.textContent = t("Could not load the result. Refresh to retry.");
      });
      return card;
    }
  };
})();
