(() => {
  const dialog = document.querySelector("#version-comparison");
  const form = document.querySelector("#comparison-form");
  const fields = document.querySelector("#comparison-fields");
  const submit = document.querySelector("#comparison-submit");
  const status = document.querySelector("#comparison-status");
  const results = document.querySelector("#comparison-results");
  const before = form.elements.before_version_id;
  const after = form.elements.after_version_id;
  const kinds = { added: "추가", removed: "삭제", modified: "수정" };
  let session;

  function showStatus(message, error = false) {
    status.textContent = message;
    status.classList.toggle("is-error", error);
  }

  async function fetchData(url, controller, payload) {
    const response = await fetch(url, {
      credentials: "same-origin", signal: controller.signal,
      ...(payload ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) } : {}),
    });
    if (response.status === 401) {
      window.location.replace("/login");
      throw new Error("로그인이 필요합니다.");
    }
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "버전을 비교하지 못했습니다.");
    return data;
  }

  function versionOption(version) {
    const date = version.created_at && new Date(version.created_at).toLocaleDateString("ko-KR", { timeZone: "Asia/Seoul" });
    const text = [`버전 ${version.version_label}`, version.source_filename, date, version.is_current && "현재"].filter(Boolean);
    return new Option(text.join(" · "), version.version_id);
  }

  function renderReport(report) {
    const counts = report.counts;
    const total = counts.added + counts.removed + counts.modified;
    const notes = [total ? `${report.mode === "jar" ? "클래스·메서드" : "문단·조항"} 추가 ${counts.added}건 · 삭제 ${counts.removed}건 · 수정 ${counts.modified}건` : "확인된 변경 사항이 없습니다."];
    if (report.truncated) notes.push(`변경 내역은 최대 ${report.changes.length}건까지 표시합니다.`);
    if (report.incomplete) notes.push("일부 클래스는 색인 정보가 부족해 비교 대상에서 제외되었을 수 있습니다.");
    showStatus(notes.join(" "));
    results.replaceChildren(...report.changes.map((change) => {
      const row = document.createElement("details");
      row.className = "comparison-change";
      const summary = document.createElement("summary");
      summary.textContent = `${kinds[change.kind]} · ${change.unit} · ${change.title}`;
      row.append(summary);
      if (change.path || change.signature) {
        const path = document.createElement("p");
        path.className = "comparison-change__path";
        path.textContent = [change.path, change.signature].filter(Boolean).join(" · ");
        row.append(path);
      }
      const pair = document.createElement("div");
      pair.className = "comparison-pair";
      for (const [label, content] of [["개정 전", change.before], ["개정 후", change.after]]) {
        const column = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = label;
        const preview = document.createElement("pre");
        preview.textContent = content || "—";
        column.append(title, preview);
        pair.append(column);
      }
      row.append(pair);
      return row;
    }));
  }

  function finish(active, payload) {
    if (session !== active || active.controller.signal.aborted) return;
    if (payload.status === "queued") {
      showStatus("대형 JAR를 백그라운드에서 비교하고 있습니다. 이 창을 닫아도 작업은 계속됩니다.");
      active.timer = setTimeout(async () => {
        try {
          const id = encodeURIComponent(payload.comparison_id);
          finish(active, await fetchData(`${active.url}/version-comparisons/${id}`, active.controller));
        } catch (error) {
          if (!active.controller.signal.aborted) {
            showStatus(error.message, true);
            submit.disabled = fields.disabled = false;
          }
        }
      }, 2000);
      return;
    }
    if (payload.status === "completed") renderReport(payload.result);
    else showStatus(payload.error || "버전 비교에 실패했습니다.", true);
    submit.disabled = fields.disabled = false;
  }

  window.openVersionComparison = async (row, title) => {
    if (dialog.open) return;
    const controller = new AbortController();
    const active = { controller, url: `/api/v1/assets/${encodeURIComponent(row.asset_id)}` };
    session = active;
    document.querySelector("#comparison-document").textContent = title;
    before.replaceChildren();
    after.replaceChildren();
    results.replaceChildren();
    submit.disabled = fields.disabled = true;
    showStatus("비교할 수 있는 버전을 불러오는 중입니다.");
    dialog.showModal();
    try {
      const { items } = await fetchData(`${active.url}/versions`, controller);
      if (controller.signal.aborted) return;
      const jar = (row.parser_type || row.asset_type) === "source_code";
      const eligible = items.filter((version) => version.indexed_at && !version.metadata?.asset_reclassification_pending &&
        (!jar || /\.jar$/i.test(version.source_filename)));
      before.append(...eligible.map(versionOption));
      after.append(...eligible.map(versionOption));
      if (eligible.length < 2) {
        showStatus("비교하려면 처리가 완료된 버전이 두 개 이상 필요합니다.");
        return;
      }
      const current = eligible.findIndex((version) => version.is_current);
      after.selectedIndex = current >= 0 && current + 1 < eligible.length ? current : 0;
      before.selectedIndex = after.selectedIndex + 1;
      submit.disabled = fields.disabled = false;
      showStatus("");
    } catch (error) {
      if (!controller.signal.aborted) showStatus(error.message, true);
    }
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled || !session) return;
    if (before.value === after.value) {
      showStatus("서로 다른 두 버전을 선택해 주세요.", true);
      return;
    }
    const active = session;
    submit.disabled = fields.disabled = true;
    results.replaceChildren();
    showStatus("저장된 버전 내용을 비교하는 중입니다.");
    try {
      finish(active, await fetchData(`${active.url}/version-comparisons`, active.controller, {
        before_version_id: before.value, after_version_id: after.value,
      }));
    } catch (error) {
      if (!active.controller.signal.aborted) {
        showStatus(error.message, true);
        submit.disabled = fields.disabled = false;
      }
    }
  });

  document.querySelector("#comparison-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    session?.controller.abort();
    clearTimeout(session?.timer);
    session = null;
  });
})();
