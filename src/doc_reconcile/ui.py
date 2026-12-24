"""Local-first, zero-build verification review UI served by FastAPI.

All untrusted document content (vendor names, descriptions, check reasons,
citation snippets, extracted JSON) is rendered strictly via DOM textContent
and protected by a script-src 'self' Content-Security-Policy.
"""

UI_CSP_HEADER = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

REVIEW_UI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>doc-reconcile-core — Verification Review Console</title>
  <style>
    :root {
      --bg: #0f1419;
      --panel: #161d26;
      --panel-2: #1c2531;
      --border: #2a3647;
      --text: #e6edf3;
      --muted: #93a4b8;
      --accent: #38bdf8;
      --pass-bg: #0f2e22;
      --pass-fg: #4ade80;
      --warn-bg: #33260f;
      --warn-fg: #fbbf24;
      --fail-bg: #36141a;
      --fail-fg: #f87171;
      --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      --sans: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: var(--sans);
      font-size: 14px;
      line-height: 1.45;
    }
    header {
      padding: 14px 20px;
      border-bottom: 1px solid var(--border);
      background: var(--panel);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }
    header h1 { margin: 0; font-size: 17px; letter-spacing: 0.2px; }
    .notice {
      font-size: 12px;
      color: var(--muted);
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 4px 10px;
    }
    main {
      display: grid;
      grid-template-columns: 350px 1fr;
      gap: 16px;
      padding: 16px 20px;
      max-width: 1560px;
      margin: 0 auto;
    }
    @media (max-width: 980px) {
      main { grid-template-columns: 1fr; }
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 14px;
      margin-bottom: 14px;
    }
    .card h2 {
      margin: 0 0 10px;
      font-size: 14px;
      text-transform: uppercase;
      letter-spacing: 0.6px;
      color: var(--muted);
    }
    label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
    select, input[type="text"], input[type="file"] {
      width: 100%;
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 7px 9px;
      font-size: 13px;
    }
    .dropzone {
      border: 1.5px dashed var(--border);
      border-radius: 8px;
      padding: 16px 12px;
      text-align: center;
      background: var(--panel-2);
      cursor: pointer;
      transition: border-color 0.15s;
    }
    .dropzone.dragover { border-color: var(--accent); }
    .dropzone small { display: block; color: var(--muted); margin-top: 4px; }
    .row { display: flex; gap: 8px; align-items: center; }
    .row > * { flex: 1; }
    .row > button.compact { flex: 0 0 auto; }
    .check-row {
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 10px 0;
      font-size: 13px;
      color: var(--text);
    }
    button, a.btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      background: var(--accent);
      color: #08121a;
      font-weight: 600;
      border: none;
      border-radius: 6px;
      padding: 8px 12px;
      font-size: 13px;
      cursor: pointer;
      text-decoration: none;
    }
    button.secondary {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      font-weight: 500;
    }
    button:disabled { opacity: 0.55; cursor: not-allowed; }
    .status-msg { margin-top: 8px; font-size: 12px; color: var(--muted); min-height: 18px; }
    .status-msg.err { color: var(--fail-fg); }
    .job-list { display: flex; flex-direction: column; gap: 6px; max-height: 460px; overflow: auto; }
    .job-item {
      text-align: left;
      width: 100%;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      color: var(--text);
      cursor: pointer;
      display: block;
    }
    .job-item.active { border-color: var(--accent); }
    .job-item-top { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
    .job-name {
      font-weight: 600;
      font-size: 13px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .job-meta { font-size: 11px; color: var(--muted); margin-top: 3px; font-family: var(--mono); }
    .badge {
      display: inline-block;
      padding: 2px 7px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      font-family: var(--mono);
      white-space: nowrap;
    }
    .b-pass { background: var(--pass-bg); color: var(--pass-fg); }
    .b-warn { background: var(--warn-bg); color: var(--warn-fg); }
    .b-fail { background: var(--fail-bg); color: var(--fail-fg); }
    .b-info { background: #17273a; color: var(--accent); }
    .summary-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
      gap: 10px;
      margin-bottom: 14px;
    }
    .stat {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
    }
    .stat-k { font-size: 11px; color: var(--muted); text-transform: uppercase; }
    .stat-v { font-size: 16px; font-weight: 700; margin-top: 2px; font-family: var(--mono); }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 12px;
    }
    .filters { display: flex; gap: 6px; flex-wrap: wrap; }
    .filters button.active { background: var(--accent); color: #08121a; border-color: var(--accent); }
    .seg-card {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      margin-bottom: 12px;
    }
    .seg-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 8px;
      align-items: center;
      margin-bottom: 8px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td {
      text-align: left;
      padding: 6px 8px;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
      word-break: break-word;
    }
    th { color: var(--muted); font-weight: 600; }
    td.mono { font-family: var(--mono); }
    details { margin-top: 8px; }
    summary { cursor: pointer; color: var(--accent); font-size: 12px; }
    pre {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 10px;
      overflow: auto;
      max-height: 320px;
      font-family: var(--mono);
      font-size: 12px;
      white-space: pre-wrap;
    }
    .empty { color: var(--muted); padding: 24px 8px; text-align: center; }
  </style>
</head>
<body>
  <header>
    <h1>doc-reconcile-core — Verification Review Console</h1>
    <div class="notice">
      Decision-support review only (ALCOA+-inspired) &bull; NOT FDA 21 CFR Part 11 validated GxP software
    </div>
  </header>

  <main>
    <aside>
      <section class="card">
        <h2>Upload Document</h2>
        <form id="uploadForm">
          <div id="dropzone" class="dropzone">
            <strong id="fileLabel">Drop PDF or XLSX here, or click to select</strong>
            <small>Validated by magic bytes, ZIP-bomb bounds, and deterministic rules</small>
            <input id="fileInput" type="file" accept=".pdf,.xlsx" hidden />
          </div>

          <label for="profileSelect">Verification Profile</label>
          <select id="profileSelect" name="profile"></select>

          <label for="endpointPreset">Local LLM Endpoint</label>
          <select id="endpointPreset">
            <option value="">Server Default (.env)</option>
            <option value="http://127.0.0.1:8085/v1">Strata (http://127.0.0.1:8085/v1)</option>
            <option value="http://127.0.0.1:11434/v1">Ollama (http://127.0.0.1:11434/v1)</option>
          </select>

          <label for="modelInput">Model ID Override (optional)</label>
          <div class="row">
            <input id="modelInput" type="text" placeholder="Auto / server default" />
            <button id="detectBtn" type="button" class="secondary compact">Detect</button>
          </div>

          <label class="check-row">
            <input id="skipLlm" type="checkbox" />
            <span>Skip LLM (CPU extract &amp; Stage 0.5 split only)</span>
          </label>

          <button id="submitBtn" type="submit" style="width:100%;">Run Verification Job</button>
          <div id="uploadMsg" class="status-msg"></div>
        </form>
      </section>

      <section class="card">
        <div class="row" style="margin-bottom:8px;">
          <h2 style="margin:0;">Recent Jobs</h2>
          <button id="refreshBtn" type="button" class="secondary compact">Refresh</button>
        </div>
        <div id="jobList" class="job-list">
          <div class="empty">Loading jobs...</div>
        </div>
      </section>
    </aside>

    <section class="card">
      <div class="toolbar">
        <div>
          <h2 id="detailTitle" style="margin:0;">Verification Inspector</h2>
          <div id="detailSubtitle" class="job-meta"></div>
        </div>
        <div class="row" style="flex:0 0 auto;">
          <a id="downloadBtn" class="btn" style="display:none;" href="#">Download Sanitized .xlsx</a>
        </div>
      </div>

      <div id="summaryGrid" class="summary-grid" style="display:none;"></div>

      <div id="filterBar" class="filters" style="display:none; margin-bottom:12px;">
        <button type="button" class="secondary active" data-filter="ALL">All Checks</button>
        <button type="button" class="secondary" data-filter="FAIL">FAIL</button>
        <button type="button" class="secondary" data-filter="NEEDS_REVIEW">NEEDS_REVIEW</button>
        <button type="button" class="secondary" data-filter="PASS">PASS</button>
      </div>

      <div id="detailBody">
        <div class="empty">Upload a PDF/XLSX or select a recent job to inspect checks and citations.</div>
      </div>
    </section>
  </main>

  <script src="/ui/app.js"></script>
</body>
</html>
"""

REVIEW_UI_JS = """(function () {
  "use strict";

  const state = {
    selectedJobId: null,
    activeJob: null,
    filter: "ALL",
    pollTimer: null,
    selectedFile: null,
  };

  const el = (id) => document.getElementById(id);

  function badgeClass(status) {
    const s = String(status || "").toUpperCase();
    if (s === "PASS" || s === "PROCESSED" || s === "COMPLETED") return "badge b-pass";
    if (s === "FAIL" || s === "PROCESSED_FAIL" || s === "FAILED" || s === "MANUAL_REVIEW") {
      return "badge b-fail";
    }
    if (s === "NEEDS_REVIEW" || s === "PROCESSED_NEEDS_REVIEW") return "badge b-warn";
    return "badge b-info";
  }

  function makeBadge(text) {
    const span = document.createElement("span");
    span.className = badgeClass(text);
    span.textContent = text || "UNKNOWN";
    return span;
  }

  function setMsg(text, isErr) {
    const box = el("uploadMsg");
    box.textContent = text || "";
    box.className = isErr ? "status-msg err" : "status-msg";
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  async function loadProfiles() {
    const resp = await fetch("/profiles");
    if (!resp.ok) return;
    const data = await resp.json();
    const sel = el("profileSelect");
    clearNode(sel);
    const ordered = ["quote_normalizer", "coa_spec_verifier", "generic_summary"].filter((p) =>
      data.profiles.includes(p)
    );
    for (const p of data.profiles) {
      if (!ordered.includes(p)) ordered.push(p);
    }
    for (const p of ordered) {
      const opt = document.createElement("option");
      opt.value = p;
      opt.textContent = p;
      sel.appendChild(opt);
    }
    if (data.default_local_model) {
      el("modelInput").placeholder = "Default: " + data.default_local_model;
    }
  }

  async function detectLocalModel() {
    const baseUrl = el("endpointPreset").value;
    const q = baseUrl ? "?base_url=" + encodeURIComponent(baseUrl) : "";
    setMsg("Querying local /v1/models...", false);
    try {
      const resp = await fetch("/local-models" + q);
      const data = await resp.json();
      if (!resp.ok) {
        setMsg(data.detail || "Could not query local endpoint", true);
        return;
      }
      if (data.models && data.models.length > 0) {
        el("modelInput").value = data.models[0];
        setMsg("Detected model: " + data.models[0], false);
      } else {
        setMsg("Endpoint reachable, no models listed.", true);
      }
    } catch (err) {
      setMsg("Local model probe failed: " + String(err), true);
    }
  }

  async function loadJobs() {
    const resp = await fetch("/jobs?limit=30");
    if (!resp.ok) return;
    const jobs = await resp.json();
    const list = el("jobList");
    clearNode(list);
    if (!jobs.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "No jobs yet.";
      list.appendChild(empty);
      return;
    }
    for (const job of jobs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "job-item" + (job.job_id === state.selectedJobId ? " active" : "");

      const top = document.createElement("div");
      top.className = "job-item-top";
      const name = document.createElement("span");
      name.className = "job-name";
      name.textContent = job.original_filename || job.job_id;
      top.appendChild(name);
      top.appendChild(makeBadge(job.document_status || job.status));
      btn.appendChild(top);

      const meta = document.createElement("div");
      meta.className = "job-meta";
      meta.textContent =
        job.profile +
        " | F:" +
        job.fail_count +
        " R:" +
        job.review_count +
        " P:" +
        job.pass_count;
      btn.appendChild(meta);

      btn.addEventListener("click", () => selectJob(job.job_id));
      list.appendChild(btn);
    }
  }

  function sortChecks(checks) {
    const rank = { FAIL: 0, NEEDS_REVIEW: 1, PASS: 2 };
    return [...checks].sort((a, b) => (rank[a.status] ?? 9) - (rank[b.status] ?? 9));
  }

  function renderJobDetail(job) {
    state.activeJob = job;
    el("detailTitle").textContent = job.original_filename || "Job " + job.job_id;
    el("detailSubtitle").textContent =
      "job_id=" +
      job.job_id +
      " | profile=" +
      job.profile +
      (job.document_id ? " | document_id=" + job.document_id : "");

    const dl = el("downloadBtn");
    if (job.has_report && job.report_url) {
      dl.href = job.report_url;
      dl.style.display = "inline-flex";
    } else {
      dl.style.display = "none";
    }

    let passCnt = 0;
    let warnCnt = 0;
    let failCnt = 0;
    let pTok = 0;
    let cTok = 0;
    const exts = job.extractions || [];
    for (const ext of exts) {
      pTok += ext.prompt_tokens || 0;
      cTok += ext.completion_tokens || 0;
      for (const chk of ext.checks || []) {
        if (chk.status === "PASS") passCnt += 1;
        else if (chk.status === "FAIL") failCnt += 1;
        else if (chk.status === "NEEDS_REVIEW") warnCnt += 1;
      }
    }

    const grid = el("summaryGrid");
    clearNode(grid);
    grid.style.display = "grid";
    const stats = [
      ["Job / Doc Status", job.document_status || job.status],
      ["FAIL Checks", String(failCnt)],
      ["NEEDS_REVIEW", String(warnCnt)],
      ["PASS Checks", String(passCnt)],
      ["Segments", String(job.segment_count || 0)],
      ["Tokens (in/out)", pTok + " / " + cTok],
    ];
    for (const [k, v] of stats) {
      const box = document.createElement("div");
      box.className = "stat";
      const ke = document.createElement("div");
      ke.className = "stat-k";
      ke.textContent = k;
      const ve = document.createElement("div");
      ve.className = "stat-v";
      ve.textContent = v;
      box.appendChild(ke);
      box.appendChild(ve);
      grid.appendChild(box);
    }

    const body = el("detailBody");
    clearNode(body);

    if (job.status === "QUEUED" || job.status === "RUNNING") {
      el("filterBar").style.display = "none";
      const p = document.createElement("div");
      p.className = "empty";
      p.textContent = "Job is " + job.status + "... polling every 1.2s.";
      body.appendChild(p);
      return;
    }

    if (job.error_message) {
      const errBox = document.createElement("div");
      errBox.className = "seg-card";
      errBox.appendChild(makeBadge("FAILED"));
      const msg = document.createElement("pre");
      msg.textContent = job.error_message;
      errBox.appendChild(msg);
      body.appendChild(errBox);
    }

    if (job.triage_reason) {
      const triBox = document.createElement("div");
      triBox.className = "seg-card";
      triBox.appendChild(makeBadge("MANUAL_REVIEW"));
      const msg = document.createElement("div");
      msg.style.marginTop = "6px";
      msg.textContent = "Blocked at pre-flight triage: " + job.triage_reason;
      triBox.appendChild(msg);
      body.appendChild(triBox);
    }

    if (!exts.length) {
      el("filterBar").style.display = "none";
      if (!job.error_message && !job.triage_reason) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "No segment extractions recorded for this job.";
        body.appendChild(empty);
      }
      return;
    }

    el("filterBar").style.display = "flex";
    for (const ext of exts) {
      const card = document.createElement("div");
      card.className = "seg-card";

      const head = document.createElement("div");
      head.className = "seg-head";
      const title = document.createElement("strong");
      title.textContent =
        "Segment " +
        ext.segment_index +
        " [" +
        ext.detected_type +
        "]" +
        (ext.model_id ? " — " + ext.model_id : "");
      head.appendChild(title);
      head.appendChild(
        makeBadge(ext.skipped ? "SKIPPED" : ext.verification_status || (ext.error ? "FAILED" : "PASS"))
      );
      card.appendChild(head);

      if (ext.skipped) {
        const sk = document.createElement("div");
        sk.className = "job-meta";
        sk.textContent = "Skipped: " + (ext.skip_reason || "N/A");
        card.appendChild(sk);
      } else if (ext.error) {
        const ep = document.createElement("pre");
        ep.textContent = ext.error;
        card.appendChild(ep);
      } else {
        const checks = sortChecks(ext.checks || []).filter(
          (c) => state.filter === "ALL" || c.status === state.filter
        );
        if (checks.length) {
          const table = document.createElement("table");
          const thead = document.createElement("thead");
          const hr = document.createElement("tr");
          for (const h of ["Status", "Check", "Reason", "Expected", "Actual", "Citation"]) {
            const th = document.createElement("th");
            th.textContent = h;
            hr.appendChild(th);
          }
          thead.appendChild(hr);
          table.appendChild(thead);

          const tbody = document.createElement("tbody");
          for (const c of checks) {
            const tr = document.createElement("tr");

            const tdSt = document.createElement("td");
            tdSt.appendChild(makeBadge(c.status));
            tr.appendChild(tdSt);

            const tdName = document.createElement("td");
            tdName.className = "mono";
            tdName.textContent = c.check_name || "";
            tr.appendChild(tdName);

            const tdReason = document.createElement("td");
            tdReason.className = "mono";
            tdReason.textContent = c.reason || "";
            tr.appendChild(tdReason);

            const tdExp = document.createElement("td");
            tdExp.className = "mono";
            tdExp.textContent = c.expected || "";
            tr.appendChild(tdExp);

            const tdAct = document.createElement("td");
            tdAct.className = "mono";
            tdAct.textContent = c.actual || "";
            tr.appendChild(tdAct);

            const tdCit = document.createElement("td");
            const pg = c.citation_page != null ? "p." + c.citation_page + ": " : "";
            tdCit.textContent = pg + (c.citation_snippet || "");
            tr.appendChild(tdCit);

            tbody.appendChild(tr);
          }
          table.appendChild(tbody);
          card.appendChild(table);
        } else {
          const none = document.createElement("div");
          none.className = "job-meta";
          none.textContent = "No checks matching filter: " + state.filter;
          card.appendChild(none);
        }

        if (ext.data) {
          const det = document.createElement("details");
          const sum = document.createElement("summary");
          sum.textContent = "View Extracted JSON";
          det.appendChild(sum);
          const pre = document.createElement("pre");
          pre.textContent = JSON.stringify(ext.data, null, 2);
          det.appendChild(pre);
          card.appendChild(det);
        }
      }
      body.appendChild(card);
    }
  }

  async function selectJob(jobId) {
    state.selectedJobId = jobId;
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    await loadJobs();
    const resp = await fetch("/jobs/" + encodeURIComponent(jobId));
    if (!resp.ok) return;
    const job = await resp.json();
    renderJobDetail(job);
    if (job.status === "QUEUED" || job.status === "RUNNING") {
      state.pollTimer = setTimeout(() => selectJob(jobId), 1200);
    }
  }

  function wireEvents() {
    const dz = el("dropzone");
    const fi = el("fileInput");

    dz.addEventListener("click", () => fi.click());
    fi.addEventListener("change", () => {
      state.selectedFile = fi.files && fi.files[0] ? fi.files[0] : null;
      el("fileLabel").textContent = state.selectedFile
        ? state.selectedFile.name
        : "Drop PDF or XLSX here, or click to select";
    });
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files[0]) {
        state.selectedFile = files[0];
        el("fileLabel").textContent = files[0].name;
      }
    });

    el("detectBtn").addEventListener("click", detectLocalModel);
    el("endpointPreset").addEventListener("change", () => {
      if (el("endpointPreset").value) {
        detectLocalModel();
      } else {
        el("modelInput").value = "";
        setMsg("", false);
      }
    });
    el("refreshBtn").addEventListener("click", loadJobs);

    for (const btn of el("filterBar").querySelectorAll("button[data-filter]")) {
      btn.addEventListener("click", () => {
        state.filter = btn.getAttribute("data-filter") || "ALL";
        for (const b of el("filterBar").querySelectorAll("button[data-filter]")) {
          b.classList.toggle("active", b === btn);
        }
        if (state.activeJob) renderJobDetail(state.activeJob);
      });
    }

    el("uploadForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.selectedFile) {
        setMsg("Select or drop a PDF/XLSX file first.", true);
        return;
      }
      const fd = new FormData();
      fd.append("file", state.selectedFile);
      fd.append("profile", el("profileSelect").value);
      fd.append("skip_llm", el("skipLlm").checked ? "true" : "false");
      const baseUrl = el("endpointPreset").value.trim();
      const model = el("modelInput").value.trim();
      if (baseUrl) fd.append("base_url", baseUrl);
      if (model) fd.append("model", model);

      el("submitBtn").disabled = true;
      setMsg("Uploading and queueing job...", false);
      try {
        const resp = await fetch("/jobs", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) {
          setMsg(data.detail || "Upload failed", true);
          return;
        }
        setMsg("Queued job " + data.job_id, false);
        await selectJob(data.job_id);
      } catch (err) {
        setMsg("Request failed: " + String(err), true);
      } finally {
        el("submitBtn").disabled = false;
      }
    });
  }

  wireEvents();
  loadProfiles();
  loadJobs();
})();
"""
