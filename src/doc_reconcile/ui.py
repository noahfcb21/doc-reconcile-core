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
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230d1520'/%3E%3Cpath d='M8 16.5l5.2 5.2L24 10.8' fill='none' stroke='%2338bdf8' stroke-width='3.2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E" />
  <style>
    :root {
      --bg: #0b1017;
      --panel: #121923;
      --panel-2: #182230;
      --panel-3: #1f2b3c;
      --border: #263447;
      --border-hi: #3a4f6b;
      --text: #e8eef5;
      --muted: #8fa3bc;
      --accent: #38bdf8;
      --accent-soft: rgba(56, 189, 248, 0.14);
      --pass-bg: #0f2e22;
      --pass-fg: #4ade80;
      --warn-bg: #33250d;
      --warn-fg: #fbbf24;
      --fail-bg: #38141b;
      --fail-fg: #f87171;
      --crash-bg: #2e1a12;
      --crash-fg: #fb923c;
      --triage-bg: #2a183b;
      --triage-fg: #c084fc;
      --muted-bg: #1d2735;
      --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      --sans: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    }
    * { box-sizing: border-box; }
    html, body { height: 100%; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: var(--sans);
      font-size: 14px;
      line-height: 1.45;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 20;
      padding: 12px 20px;
      border-bottom: 1px solid var(--border);
      background: rgba(18, 25, 35, 0.96);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }
    .brand { display: flex; align-items: center; gap: 10px; }
    .brand-dot {
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: var(--accent);
      box-shadow: 0 0 10px rgba(56, 189, 248, 0.65);
    }
    header h1 { margin: 0; font-size: 16px; letter-spacing: 0.2px; }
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
      grid-template-columns: 380px minmax(0, 1fr);
      gap: 16px;
      padding: 16px 20px 28px;
      max-width: 1640px;
      margin: 0 auto;
      align-items: start;
    }
    @media (max-width: 1020px) {
      main { grid-template-columns: 1fr; }
    }
    .sidebar { display: flex; flex-direction: column; gap: 12px; }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
    }
    .card h2 {
      margin: 0;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.7px;
      color: var(--muted);
    }
    details.drawer { padding: 0; overflow: hidden; }
    details.drawer > summary {
      list-style: none;
      padding: 12px 14px;
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-weight: 600;
      font-size: 13px;
      color: var(--text);
      background: var(--panel-2);
      user-select: none;
    }
    details.drawer > summary::-webkit-details-marker { display: none; }
    details.drawer[open] > summary { border-bottom: 1px solid var(--border); }
    .drawer-body { padding: 12px 14px 14px; }
    label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
    select, input[type="text"], input[type="search"], input[type="file"], textarea {
      width: 100%;
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 7px 9px;
      font-size: 13px;
      font-family: inherit;
    }
    select:focus, input:focus, textarea:focus {
      outline: none;
      border-color: var(--accent);
    }
    .dropzone {
      border: 1.5px dashed var(--border-hi);
      border-radius: 8px;
      padding: 14px 12px;
      text-align: center;
      background: var(--panel-2);
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s;
    }
    .dropzone:hover, .dropzone.dragover {
      border-color: var(--accent);
      background: var(--accent-soft);
    }
    .dropzone small { display: block; color: var(--muted); margin-top: 4px; font-size: 11px; }
    .row { display: flex; gap: 8px; align-items: center; }
    .row > * { flex: 1; }
    .row > .compact { flex: 0 0 auto; }
    .check-row {
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 10px 0;
      font-size: 12px;
      color: var(--text);
      cursor: pointer;
    }
    .check-row input { width: auto; margin: 0; }
    button, a.btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      background: var(--accent);
      color: #07131e;
      font-weight: 600;
      border: 1px solid transparent;
      border-radius: 6px;
      padding: 7px 11px;
      font-size: 12px;
      cursor: pointer;
      text-decoration: none;
      white-space: nowrap;
      transition: opacity 0.12s, border-color 0.12s, background 0.12s;
    }
    button.secondary, a.btn.secondary {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      font-weight: 500;
    }
    button.secondary:hover, a.btn.secondary:hover { border-color: var(--border-hi); }
    button.danger {
      background: var(--fail-bg);
      color: var(--fail-fg);
      border: 1px solid rgba(248, 113, 113, 0.35);
    }
    button.danger:hover { border-color: var(--fail-fg); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .hint { font-size: 11px; color: var(--muted); margin-top: 4px; font-family: var(--mono); }
    .status-msg { margin-top: 8px; font-size: 12px; color: var(--muted); min-height: 16px; }
    .status-msg.err { color: var(--fail-fg); }
    .status-msg.ok { color: var(--pass-fg); }
    .queue-controls { display: flex; flex-direction: column; gap: 8px; margin-bottom: 10px; }
    .queue-tabs { display: flex; flex-wrap: wrap; gap: 5px; }
    .tab-btn {
      background: var(--panel-2);
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 4px 9px;
      font-size: 11px;
      font-weight: 600;
    }
    .tab-btn.active {
      background: var(--accent-soft);
      color: var(--accent);
      border-color: var(--accent);
    }
    .job-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
      max-height: calc(100vh - 280px);
      min-height: 180px;
      overflow: auto;
      padding-right: 2px;
    }
    .cmp-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      padding: 7px 9px;
      margin-bottom: 8px;
      background: var(--accent-soft);
      border: 1px solid rgba(56, 189, 248, 0.45);
      border-radius: 8px;
    }
    .cmp-bar-actions { display: flex; gap: 6px; align-items: center; }
    .job-row { display: flex; align-items: stretch; gap: 6px; }
    .cmp-check-wrap {
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 0 4px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      cursor: pointer;
    }
    .cmp-check { width: 15px; height: 15px; cursor: pointer; margin: 0; accent-color: var(--accent); }
    .cmp-vendors {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 8px;
      margin-bottom: 12px;
    }
    .cmp-vendor-card {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 9px 10px;
      font-size: 12px;
    }
    .cmp-vendor-badges { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
    td.cmp-best {
      background: rgba(74, 222, 128, 0.12);
      color: var(--pass-fg);
      font-weight: 600;
    }
    .cmp-cell-sub { font-size: 10px; color: var(--muted); margin-top: 2px; font-family: var(--mono); }
    .job-item {
      text-align: left;
      width: 100%;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 9px 10px;
      color: var(--text);
      cursor: pointer;
      display: block;
    }
    .job-item:hover { border-color: var(--border-hi); }
    .job-item.active {
      border-color: var(--accent);
      background: var(--panel-3);
      box-shadow: inset 3px 0 0 var(--accent);
    }
    .job-item-top {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      align-items: center;
    }
    .job-name {
      font-weight: 600;
      font-size: 13px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      min-width: 0;
    }
    .job-meta-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      margin-top: 5px;
    }
    .job-meta {
      font-size: 11px;
      color: var(--muted);
      font-family: var(--mono);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 7px;
      border-radius: 999px;
      font-size: 10px;
      font-weight: 700;
      font-family: var(--mono);
      letter-spacing: 0.3px;
      white-space: nowrap;
    }
    .b-pass { background: var(--pass-bg); color: var(--pass-fg); }
    .b-warn { background: var(--warn-bg); color: var(--warn-fg); }
    .b-fail { background: var(--fail-bg); color: var(--fail-fg); }
    .b-crash {
      background: var(--crash-bg);
      color: var(--crash-fg);
      border: 1px dashed rgba(251, 146, 60, 0.55);
    }
    .b-triage { background: var(--triage-bg); color: var(--triage-fg); }
    .b-muted { background: var(--muted-bg); color: var(--muted); }
    .b-info { background: #17273a; color: var(--accent); }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
      padding-bottom: 12px;
      margin-bottom: 12px;
      border-bottom: 1px solid var(--border);
    }
    .toolbar-title { min-width: 0; flex: 1; }
    .toolbar-title h2 {
      font-size: 16px;
      text-transform: none;
      letter-spacing: 0;
      color: var(--text);
      word-break: break-word;
    }
    .toolbar-actions { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
    .summary-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
      gap: 8px;
      margin-bottom: 14px;
    }
    .stat {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
    }
    .stat-k { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.5px; }
    .stat-v { font-size: 15px; font-weight: 700; margin-top: 3px; font-family: var(--mono); }
    .stat-v.v-fail { color: var(--fail-fg); }
    .stat-v.v-warn { color: var(--warn-fg); }
    .stat-v.v-pass { color: var(--pass-fg); }
    .filters { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
    .filters button.active {
      background: var(--accent);
      color: #07131e;
      border-color: var(--accent);
      font-weight: 700;
    }
    .seg-card {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      margin-bottom: 12px;
    }
    .seg-card.crash-card { border-color: rgba(251, 146, 60, 0.45); }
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
      padding: 7px 8px;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
      word-break: break-word;
    }
    th { color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; }
    tr.row-fail { background: rgba(248, 113, 113, 0.06); }
    tr.row-warn { background: rgba(251, 191, 36, 0.05); }
    td.mono { font-family: var(--mono); }
    .decision-group {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      margin-top: 10px;
    }
    .dec-btn {
      background: var(--bg);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 9px 10px;
      font-weight: 600;
      border-radius: 8px;
    }
    .dec-btn.sel-approve {
      background: var(--pass-bg);
      color: var(--pass-fg);
      border-color: var(--pass-fg);
    }
    .dec-btn.sel-override {
      background: var(--warn-bg);
      color: var(--warn-fg);
      border-color: var(--warn-fg);
    }
    .dec-btn.sel-reject {
      background: var(--fail-bg);
      color: var(--fail-fg);
      border-color: var(--fail-fg);
    }
    .review-label {
      display: block;
      font-size: 12px;
      font-weight: 600;
      color: var(--text);
      margin: 10px 0 4px;
    }
    .review-input, .review-textarea {
      background: var(--bg);
      margin-top: 0;
      font-size: 13px;
    }
    .field-err { border-color: var(--fail-fg) !important; }
    .review-textarea { min-height: 70px; resize: vertical; }
    .review-actions {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-top: 8px;
    }
    .char-counter { font-size: 11px; font-family: var(--mono); color: var(--muted); }
    .char-counter.ok { color: var(--pass-fg); }
    .char-counter.err { color: var(--warn-fg); }
    .review-history { margin-top: 12px; display: flex; flex-direction: column; gap: 6px; }
    .review-entry {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      font-size: 12px;
    }
    .review-entry-top {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      margin-bottom: 4px;
    }
    details.json-det { margin-top: 8px; }
    details.json-det > summary { cursor: pointer; color: var(--accent); font-size: 12px; }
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
      margin: 8px 0 0;
    }
    .empty { color: var(--muted); padding: 26px 10px; text-align: center; font-size: 13px; }
    .kbd-hint { font-size: 11px; color: var(--muted); margin-top: 8px; text-align: right; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span class="brand-dot"></span>
      <h1>doc-reconcile-core — Verification Review Console</h1>
    </div>
    <div class="notice">
      Decision-support review only (ALCOA+-inspired) &bull; NOT FDA 21 CFR Part 11 validated GxP software
    </div>
  </header>

  <main>
    <aside class="sidebar">
      <details id="uploadDrawer" class="card drawer">
        <summary>
          <span>+ Upload Document for Verification</span>
          <span class="badge b-info">PDF / XLSX</span>
        </summary>
        <div class="drawer-body">
          <form id="uploadForm">
            <div id="dropzone" class="dropzone">
              <strong id="fileLabel">Drop PDF or XLSX here, or click to select</strong>
              <small>Magic-byte check, ZIP-bomb bounds, and deterministic verification</small>
              <input id="fileInput" type="file" accept=".pdf,.xlsx" hidden />
            </div>

            <label for="profileSelect">Verification Profile</label>
            <select id="profileSelect" name="profile"></select>

            <label for="endpointPreset">Local LLM Endpoint</label>
            <select id="endpointPreset">
              <option value="">Server Default (.env)</option>
              <option value="http://127.0.0.1:9292/v1">llama-swap (http://127.0.0.1:9292/v1)</option>
              <option value="http://127.0.0.1:11434/v1">Ollama (http://127.0.0.1:11434/v1)</option>
              <option value="http://127.0.0.1:8085/v1">Strata (http://127.0.0.1:8085/v1)</option>
            </select>
            <div id="endpointHint" class="hint"></div>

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
        </div>
      </details>

      <section class="card">
        <div class="row" style="margin-bottom:8px;">
          <h2>Job Queue</h2>
          <button id="dismissFailedBtn" type="button" class="danger compact" style="display:none;">Dismiss Crashed</button>
          <button id="refreshBtn" type="button" class="secondary compact">Refresh</button>
        </div>

        <div class="queue-controls">
          <input id="jobSearch" type="search" placeholder="Search filename or profile..." />
          <div id="queueTabs" class="queue-tabs">
            <button type="button" class="tab-btn active" data-tab="active">Active</button>
            <button type="button" class="tab-btn" data-tab="needs_action">Needs Action</button>
            <button type="button" class="tab-btn" data-tab="signed_off">Signed Off</button>
            <button type="button" class="tab-btn" data-tab="failed">Crashed</button>
            <button type="button" class="tab-btn" data-tab="archived">Archived</button>
          </div>
        </div>

        <div id="compareBar" class="cmp-bar" style="display:none;">
          <span id="compareCount" class="job-meta">0 selected</span>
          <div class="cmp-bar-actions">
            <button id="compareRunBtn" type="button">Compare</button>
            <button id="compareClearBtn" type="button" class="secondary">Clear</button>
          </div>
        </div>
        <div id="compareMsg" class="status-msg" style="margin-top:0; margin-bottom:6px; display:none;"></div>

        <div id="jobList" class="job-list">
          <div class="empty">Loading jobs...</div>
        </div>
        <div class="kbd-hint">Keys: j / k to move through jobs</div>
      </section>
    </aside>

    <section class="card">
      <div class="toolbar">
        <div class="toolbar-title">
          <h2 id="detailTitle">Verification Inspector</h2>
          <div id="detailSubtitle" class="job-meta" style="margin-top:3px;"></div>
        </div>
        <div class="toolbar-actions">
          <button id="backToJobBtn" type="button" class="secondary" style="display:none;">&larr; Back to Job</button>
          <button id="copyIdBtn" type="button" class="secondary" style="display:none;">Copy ID</button>
          <button id="jumpSignOffBtn" type="button" class="secondary" style="display:none;">Sign Off ↓</button>
          <a id="downloadBtn" class="btn" style="display:none;" href="#">Download .xlsx</a>
          <button id="archiveBtn" type="button" class="secondary" style="display:none;">Archive</button>
        </div>
      </div>

      <div id="summaryGrid" class="summary-grid" style="display:none;"></div>

      <div id="filterBar" class="filters" style="display:none;">
        <button type="button" class="secondary active" data-filter="ALL">All</button>
        <button type="button" class="secondary" data-filter="FAIL">FAIL</button>
        <button type="button" class="secondary" data-filter="NEEDS_REVIEW">NEEDS_REVIEW</button>
        <button type="button" class="secondary" data-filter="PASS">PASS</button>
      </div>

      <div id="detailBody">
        <div class="empty">Select a job from the queue or open Upload Document to verify a PDF/XLSX.</div>
      </div>
    </section>
  </main>

  <script src="/ui/app.js"></script>
</body>
</html>
"""

REVIEW_UI_JS = """(function () {
  "use strict";

  const REVIEWER_KEY = "doc_reconcile_reviewer";

  function loadStoredReviewer() {
    try {
      return window.localStorage.getItem(REVIEWER_KEY) || "";
    } catch (_err) {
      return "";
    }
  }

  function saveStoredReviewer(name) {
    try {
      window.localStorage.setItem(REVIEWER_KEY, name);
    } catch (_err) {
      // Ignore storage failures in restricted browser modes
    }
  }

  const state = {
    jobs: [],
    selectedJobId: null,
    activeJob: null,
    filter: "ALL",
    tab: "active",
    search: "",
    pollTimer: null,
    selectedFile: null,
    detailReqSeq: 0,
    lastReviewer: loadStoredReviewer(),
    compareSelected: [],
    activeComparison: null,
    compareFilter: "ALL",
  };

  const el = (id) => document.getElementById(id);

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function statusPresentation(rawStatus, jobStatus) {
    const s = String(rawStatus || jobStatus || "").toUpperCase();
    if (s === "FAILED") return { cls: "badge b-crash", label: "RUN CRASHED" };
    if (s === "PROCESSED_FAIL") return { cls: "badge b-fail", label: "AUDIT FAIL" };
    if (s === "FAIL") return { cls: "badge b-fail", label: "FAIL" };
    if (s === "REJECTED") return { cls: "badge b-fail", label: "REJECTED" };
    if (s === "MANUAL_REVIEW") return { cls: "badge b-triage", label: "TRIAGE BLOCKED" };
    if (s === "PROCESSED_NEEDS_REVIEW") return { cls: "badge b-warn", label: "NEEDS REVIEW" };
    if (s === "NEEDS_REVIEW") return { cls: "badge b-warn", label: "NEEDS REVIEW" };
    if (s === "OVERRIDDEN") return { cls: "badge b-warn", label: "OVERRIDDEN" };
    if (s === "PROCESSED" || s === "PASS" || s === "COMPLETED" || s === "APPROVED") {
      return { cls: "badge b-pass", label: s === "PROCESSED" ? "VERIFIED PASS" : s };
    }
    if (s === "ARCHIVED" || s === "PENDING" || s === "SKIPPED") {
      return { cls: "badge b-muted", label: s };
    }
    return { cls: "badge b-info", label: s || "UNKNOWN" };
  }

  function makeBadge(text, jobStatus) {
    const p = statusPresentation(text, jobStatus);
    const span = document.createElement("span");
    span.className = p.cls;
    span.textContent = p.label;
    return span;
  }

  function setMsg(text, isErr) {
    const box = el("uploadMsg");
    box.textContent = text || "";
    box.className = isErr ? "status-msg err" : "status-msg";
  }

  async function safeJson(resp) {
    try {
      return await resp.json();
    } catch (_err) {
      return {};
    }
  }

  async function loadProfiles() {
    const resp = await fetch("/profiles");
    if (!resp.ok) return;
    const data = await safeJson(resp);
    const sel = el("profileSelect");
    clearNode(sel);
    const profiles = Array.isArray(data.profiles) ? data.profiles : [];
    const ordered = ["quote_normalizer", "coa_spec_verifier", "generic_summary"].filter((p) =>
      profiles.includes(p)
    );
    for (const p of profiles) {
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
    if (data.default_base_url) {
      el("endpointHint").textContent =
        "Default: " + data.default_base_url + " (" + (data.default_local_model || "auto") + ")";
    }
  }

  async function detectLocalModel() {
    const baseUrl = el("endpointPreset").value;
    const q = baseUrl ? "?base_url=" + encodeURIComponent(baseUrl) : "";
    setMsg("Querying local /v1/models...", false);
    try {
      const resp = await fetch("/local-models" + q);
      const data = await safeJson(resp);
      if (!resp.ok) {
        setMsg(data.detail || "Could not query local endpoint", true);
        return;
      }
      if (data.models && data.models.length > 0) {
        el("modelInput").value = data.models[0];
        setMsg("Detected " + data.models.length + " model(s): " + data.models[0], false);
      } else {
        setMsg("Endpoint reachable, no models listed.", true);
      }
    } catch (err) {
      setMsg("Local model probe failed: " + String(err), true);
    }
  }

  function buildJobsQuery() {
    const params = new URLSearchParams();
    params.set("limit", "60");
    if (state.tab === "archived") {
      params.set("archived_only", "true");
    } else if (state.tab === "needs_action") {
      params.set("status", "NEEDS_ACTION");
    } else if (state.tab === "signed_off") {
      params.set("status", "SIGNED_OFF");
    } else if (state.tab === "failed") {
      params.set("status", "FAILED");
    }
    if (state.search.trim()) {
      params.set("q", state.search.trim());
    }
    return "/jobs?" + params.toString();
  }

  function syncActiveSidebarHighlight() {
    for (const item of el("jobList").querySelectorAll(".job-item")) {
      item.classList.toggle("active", item.getAttribute("data-job-id") === state.selectedJobId);
    }
  }

  function renderJobList() {
    const list = el("jobList");
    const prevScroll = list.scrollTop;
    clearNode(list);

    const crashedCount = state.jobs.filter((j) => j.status === "FAILED" && !j.archived_at).length;
    const dismissBtn = el("dismissFailedBtn");
    if (crashedCount > 0 && state.tab !== "archived") {
      dismissBtn.style.display = "inline-flex";
      dismissBtn.textContent = "Dismiss Crashed (" + crashedCount + ")";
    } else {
      dismissBtn.style.display = "none";
    }

    if (!state.jobs.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent =
        state.tab === "archived"
          ? "No archived jobs."
          : state.search.trim()
            ? "No jobs match your search."
            : "No jobs in this view.";
      list.appendChild(empty);
      return;
    }

    for (const job of state.jobs) {
      const rowWrap = document.createElement("div");
      rowWrap.className = "job-row";

      if (job.status === "COMPLETED" && job.profile === "quote_normalizer") {
        const chkWrap = document.createElement("label");
        chkWrap.className = "cmp-check-wrap";
        chkWrap.title = "Select quote job for side-by-side comparison";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.className = "cmp-check";
        chk.checked = state.compareSelected.includes(job.job_id);
        chk.setAttribute("aria-label", "Compare " + (job.original_filename || job.job_id));
        chk.addEventListener("change", () => {
          if (chk.checked) {
            if (!state.compareSelected.includes(job.job_id)) {
              state.compareSelected.push(job.job_id);
            }
          } else {
            state.compareSelected = state.compareSelected.filter((id) => id !== job.job_id);
          }
          syncCompareBar();
        });
        chkWrap.appendChild(chk);
        rowWrap.appendChild(chkWrap);
      }

      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("data-job-id", job.job_id);
      btn.className = "job-item" + (job.job_id === state.selectedJobId ? " active" : "");

      const top = document.createElement("div");
      top.className = "job-item-top";
      const name = document.createElement("span");
      name.className = "job-name";
      name.textContent = job.original_filename || job.job_id;
      top.appendChild(name);
      top.appendChild(
        makeBadge(job.status === "FAILED" ? "FAILED" : job.document_status || job.status)
      );
      btn.appendChild(top);

      const bottom = document.createElement("div");
      bottom.className = "job-meta-row";

      const meta = document.createElement("div");
      meta.className = "job-meta";
      if (job.status === "FAILED") {
        meta.textContent = job.profile + " | " + (job.error_message || "Run terminated");
      } else {
        meta.textContent =
          job.profile +
          " | F:" +
          job.fail_count +
          " R:" +
          job.review_count +
          " P:" +
          job.pass_count;
      }
      bottom.appendChild(meta);

      if (job.archived_at) {
        bottom.appendChild(makeBadge("ARCHIVED"));
      } else if (job.review_status) {
        bottom.appendChild(makeBadge(job.review_status));
      } else if (job.status === "COMPLETED") {
        bottom.appendChild(makeBadge("PENDING"));
      }

      btn.appendChild(bottom);
      btn.addEventListener("click", () => selectJob(job.job_id, { refreshList: false }));
      rowWrap.appendChild(btn);
      list.appendChild(rowWrap);
    }

    syncCompareBar();
    list.scrollTop = prevScroll;
  }

  function syncCompareBar() {
    const n = state.compareSelected.length;
    const bar = el("compareBar");
    if (n > 0) {
      bar.style.display = "flex";
      el("compareCount").textContent = n + " quote job" + (n === 1 ? "" : "s") + " selected";
      el("compareRunBtn").textContent = n === 1 ? "Compare Bundle" : "Compare (" + n + ")";
    } else {
      bar.style.display = "none";
      const msg = el("compareMsg");
      msg.style.display = "none";
      msg.textContent = "";
    }
  }

  async function loadJobs(opts) {
    const options = opts || {};
    const resp = await fetch(buildJobsQuery());
    if (!resp.ok) return;
    state.jobs = await safeJson(resp);
    renderJobList();

    if (options.autoOpenUploadIfEmpty && state.jobs.length === 0 && state.tab === "active") {
      el("uploadDrawer").open = true;
    }
    if (options.autoSelectFirst && !state.selectedJobId && state.jobs.length > 0) {
      await selectJob(state.jobs[0].job_id, { refreshList: false });
    }
  }

  function clearJobDetail(message) {
    state.selectedJobId = null;
    state.activeJob = null;
    state.activeComparison = null;
    el("backToJobBtn").style.display = "none";
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    el("detailTitle").textContent = "Verification Inspector";
    el("detailSubtitle").textContent = "";
    el("copyIdBtn").style.display = "none";
    el("jumpSignOffBtn").style.display = "none";
    el("downloadBtn").style.display = "none";
    el("archiveBtn").style.display = "none";
    el("summaryGrid").style.display = "none";
    el("filterBar").style.display = "none";
    const body = el("detailBody");
    clearNode(body);
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent =
      message || "Select a job from the queue or open Upload Document to verify a PDF/XLSX.";
    body.appendChild(empty);
  }

  async function archiveOrRestoreJob(jobId, shouldRestore) {
    const endpoint = shouldRestore ? "/restore" : "/archive";
    const resp = await fetch("/jobs/" + encodeURIComponent(jobId) + endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor: state.lastReviewer || "reviewer" }),
    });
    if (!resp.ok) return;
    await loadJobs();
    const stillVisible = state.jobs.some((j) => j.job_id === jobId);
    if (!stillVisible) {
      if (state.jobs.length > 0) {
        await selectJob(state.jobs[0].job_id, { refreshList: false });
      } else {
        clearJobDetail("No jobs remaining in this view.");
      }
      return;
    }
    await selectJob(jobId, { refreshList: false });
  }

  function sortChecks(checks) {
    const rank = { FAIL: 0, NEEDS_REVIEW: 1, PASS: 2 };
    return [...checks].sort((a, b) => (rank[a.status] ?? 9) - (rank[b.status] ?? 9));
  }

  function updateFilterBar(failCnt, warnCnt, passCnt, activeFilter) {
    const bar = el("filterBar");
    const cur = activeFilter || state.filter;
    const total = failCnt + warnCnt + passCnt;
    const labels = {
      ALL: "All (" + total + ")",
      FAIL: "FAIL (" + failCnt + ")",
      NEEDS_REVIEW: "NEEDS REVIEW (" + warnCnt + ")",
      PASS: "PASS (" + passCnt + ")",
    };
    for (const btn of bar.querySelectorAll("button[data-filter]")) {
      const key = btn.getAttribute("data-filter") || "ALL";
      btn.textContent = labels[key] || key;
      btn.classList.toggle("active", key === cur);
    }
  }

  function renderHumanReviewCard(job) {
    const card = document.createElement("div");
    card.id = "humanSignOffCard";
    card.className = "seg-card";

    const head = document.createElement("div");
    head.className = "seg-head";
    const title = document.createElement("strong");
    title.textContent = "Human Sign-Off & Immutable Audit Trail";
    head.appendChild(title);
    head.appendChild(makeBadge(job.review_status || "PENDING"));
    card.appendChild(head);

    const blocksApprove =
      job.document_status === "PROCESSED_FAIL" || job.document_status === "MANUAL_REVIEW";
    const sub = document.createElement("div");
    sub.className = "job-meta";
    sub.style.whiteSpace = "normal";
    sub.textContent = blocksApprove
      ? "Plain APPROVED is blocked because deterministic verification failed or triage blocked this file. Select OVERRIDDEN or REJECTED with a 10+ character rationale."
      : "Records an append-only human_review event in audit_events without altering deterministic machine verdicts.";
    card.appendChild(sub);

    if (job.status === "COMPLETED" && job.archived_at) {
      const note = document.createElement("div");
      note.className = "status-msg";
      note.textContent = "This job is archived. Click Restore Job above before recording a new sign-off.";
      card.appendChild(note);
    } else if (job.status === "COMPLETED") {
      const form = document.createElement("form");
      form.noValidate = true;
      let selectedDecision = blocksApprove ? "REJECTED" : "APPROVED";

      const decGroup = document.createElement("div");
      decGroup.className = "decision-group";

      const decButtons = {};
      const decMeta = [
        ["APPROVED", "Approve", "sel-approve", blocksApprove],
        ["OVERRIDDEN", "Override", "sel-override", false],
        ["REJECTED", "Reject", "sel-reject", false],
      ];

      const revLabel = document.createElement("label");
      revLabel.className = "review-label";
      revLabel.textContent = "Reviewer Name (Required)";

      const revInput = document.createElement("input");
      revInput.type = "text";
      revInput.className = "review-input";
      revInput.placeholder = "Type your name (saved locally, e.g. Noah Rivera)";
      revInput.maxLength = 120;
      if (state.lastReviewer) revInput.value = state.lastReviewer;

      const notesLabel = document.createElement("label");
      notesLabel.className = "review-label";

      const notesInput = document.createElement("textarea");
      notesInput.className = "review-textarea";
      notesInput.maxLength = 2000;

      const actions = document.createElement("div");
      actions.className = "review-actions";
      const leftMeta = document.createElement("div");
      const counter = document.createElement("div");
      counter.className = "char-counter";
      const statusBox = document.createElement("div");
      statusBox.className = "status-msg";
      statusBox.style.marginTop = "2px";
      leftMeta.appendChild(counter);
      leftMeta.appendChild(statusBox);

      const submitBtn = document.createElement("button");
      submitBtn.type = "submit";
      submitBtn.textContent = "Record Sign-Off";

      function syncFormValidation() {
        const reviewer = revInput.value.trim();
        const notes = notesInput.value.trim();
        const needsRationale = selectedDecision === "REJECTED" || selectedDecision === "OVERRIDDEN";
        if (reviewer) revInput.classList.remove("field-err");
        if (!needsRationale || notes.length >= 10) notesInput.classList.remove("field-err");

        notesLabel.textContent = needsRationale
          ? "Review Rationale (Required for " + selectedDecision + " — min 10 chars)"
          : "Review Notes (Optional for APPROVED)";
        notesInput.placeholder = needsRationale
          ? "Explain why you chose " + selectedDecision + " (minimum 10 characters)"
          : "Optional note (e.g., verified lot label and signature)";

        const missing = [];
        if (!reviewer) missing.push("reviewer name");
        if (needsRationale && notes.length < 10) {
          missing.push("rationale (" + notes.length + "/10 chars)");
        }

        if (missing.length) {
          counter.className = "char-counter err";
          counter.textContent = "Needed: " + missing.join(" + ");
        } else {
          counter.className = "char-counter ok";
          counter.textContent = "Ready to record " + selectedDecision;
        }
      }

      function syncDecisionButtons() {
        for (const [val, _label, selCls] of decMeta) {
          const b = decButtons[val];
          b.className = "dec-btn" + (selectedDecision === val ? " " + selCls : "");
        }
        statusBox.textContent = "";
        syncFormValidation();
      }

      for (const [val, label, _selCls, disabled] of decMeta) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "dec-btn";
        b.textContent = disabled ? label + " (Blocked)" : label;
        b.disabled = disabled;
        if (!disabled) {
          b.addEventListener("click", () => {
            selectedDecision = val;
            syncDecisionButtons();
          });
        }
        decButtons[val] = b;
        decGroup.appendChild(b);
      }

      revInput.addEventListener("input", syncFormValidation);
      revInput.addEventListener("change", syncFormValidation);
      notesInput.addEventListener("input", syncFormValidation);
      notesInput.addEventListener("change", syncFormValidation);

      form.appendChild(decGroup);
      form.appendChild(revLabel);
      form.appendChild(revInput);
      form.appendChild(notesLabel);
      form.appendChild(notesInput);
      actions.appendChild(leftMeta);
      actions.appendChild(submitBtn);
      form.appendChild(actions);
      syncDecisionButtons();

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const reviewer = revInput.value.trim();
        const notes = notesInput.value.trim();
        const needsRationale = selectedDecision === "REJECTED" || selectedDecision === "OVERRIDDEN";

        if (!reviewer) {
          revInput.classList.add("field-err");
          revInput.focus();
          statusBox.className = "status-msg err";
          statusBox.textContent = "Enter your reviewer name above before signing off.";
          return;
        }
        if (needsRationale && notes.length < 10) {
          notesInput.classList.add("field-err");
          notesInput.focus();
          statusBox.className = "status-msg err";
          statusBox.textContent =
            selectedDecision + " requires at least 10 characters (" + notes.length + "/10).";
          return;
        }

        state.lastReviewer = reviewer;
        saveStoredReviewer(reviewer);
        submitBtn.disabled = true;
        statusBox.className = "status-msg";
        statusBox.textContent = "Appending immutable audit event...";
        try {
          const resp = await fetch("/jobs/" + encodeURIComponent(job.job_id) + "/review", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              decision: selectedDecision,
              reviewer,
              notes,
            }),
          });
          const data = await safeJson(resp);
          if (!resp.ok) {
            statusBox.className = "status-msg err";
            statusBox.textContent = data.detail || "Sign-off failed (" + resp.status + ")";
            submitBtn.disabled = false;
            return;
          }
          await loadJobs();
          await selectJob(job.job_id, { refreshList: false });
        } catch (err) {
          statusBox.className = "status-msg err";
          statusBox.textContent = "Sign-off request failed: " + String(err);
          submitBtn.disabled = false;
        }
      });

      card.appendChild(form);
    }

    const history = job.review_history || [];
    if (history.length) {
      const histWrap = document.createElement("div");
      histWrap.className = "review-history";
      for (const ev of history) {
        const item = document.createElement("div");
        item.className = "review-entry";

        const top = document.createElement("div");
        top.className = "review-entry-top";
        const left = document.createElement("div");
        left.appendChild(makeBadge(ev.decision));
        const who = document.createElement("strong");
        who.style.marginLeft = "8px";
        who.textContent = ev.reviewer;
        left.appendChild(who);
        top.appendChild(left);

        const right = document.createElement("span");
        right.className = "job-meta";
        right.textContent =
          "event #" +
          ev.event_id +
          (ev.document_status_at_review ? " | " + ev.document_status_at_review : "") +
          " | " +
          formatTime(ev.created_at);
        top.appendChild(right);
        item.appendChild(top);

        if (ev.notes) {
          const noteDiv = document.createElement("div");
          noteDiv.textContent = ev.notes;
          item.appendChild(noteDiv);
        }
        histWrap.appendChild(item);
      }
      card.appendChild(histWrap);
    }
    return card;
  }

  function renderAuditLedgerCard(job) {
    const card = document.createElement("div");
    card.className = "seg-card";

    const det = document.createElement("details");
    det.className = "json-det";
    det.style.marginTop = "0";
    const sum = document.createElement("summary");
    sum.textContent = "Full Audit Ledger (append-only audit_events)";
    det.appendChild(sum);

    const content = document.createElement("div");
    content.style.marginTop = "8px";
    const hint = document.createElement("div");
    hint.className = "job-meta";
    hint.textContent = "Expand to load immutable ingest, triage, split, LLM, verify, and review events.";
    content.appendChild(hint);
    det.appendChild(content);

    let loaded = false;
    det.addEventListener("toggle", async () => {
      if (!det.open || loaded) return;
      loaded = true;
      clearNode(content);
      const loading = document.createElement("div");
      loading.className = "job-meta";
      loading.textContent = "Loading audit_events...";
      content.appendChild(loading);

      try {
        const resp = await fetch("/jobs/" + encodeURIComponent(job.job_id) + "/audit");
        if (!resp.ok) {
          loading.textContent = "Failed to load audit trail (" + resp.status + ").";
          return;
        }
        const events = await safeJson(resp);
        clearNode(content);
        if (!Array.isArray(events) || !events.length) {
          const empty = document.createElement("div");
          empty.className = "job-meta";
          empty.textContent = "No audit events recorded for this job.";
          content.appendChild(empty);
          return;
        }

        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of ["ID", "Time", "Stage", "Event", "Actor", "Model / Latency", "Payload"]) {
          const th = document.createElement("th");
          th.textContent = h;
          hr.appendChild(th);
        }
        thead.appendChild(hr);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        for (const ev of events) {
          const tr = document.createElement("tr");

          const tdId = document.createElement("td");
          tdId.className = "mono";
          tdId.textContent = "#" + ev.event_id;
          tr.appendChild(tdId);

          const tdTime = document.createElement("td");
          tdTime.className = "mono";
          tdTime.textContent = formatTime(ev.created_at);
          tr.appendChild(tdTime);

          const tdStage = document.createElement("td");
          tdStage.className = "mono";
          tdStage.textContent = ev.stage || "";
          tr.appendChild(tdStage);

          const tdType = document.createElement("td");
          tdType.className = "mono";
          tdType.textContent = ev.event_type || "";
          tr.appendChild(tdType);

          const tdActor = document.createElement("td");
          tdActor.textContent = ev.actor || "";
          tr.appendChild(tdActor);

          const tdMeta = document.createElement("td");
          tdMeta.className = "mono";
          const parts = [];
          if (ev.model_id) parts.push(ev.model_id);
          if (ev.latency_ms != null) parts.push(ev.latency_ms + "ms");
          tdMeta.textContent = parts.join(" | ");
          tr.appendChild(tdMeta);

          const tdPayload = document.createElement("td");
          tdPayload.className = "mono";
          const raw = JSON.stringify(ev.payload || {});
          tdPayload.textContent = raw.length > 140 ? raw.slice(0, 140) + "..." : raw;
          tr.appendChild(tdPayload);

          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        content.appendChild(table);
      } catch (err) {
        clearNode(content);
        const fail = document.createElement("div");
        fail.className = "status-msg err";
        fail.textContent = "Audit trail load failed: " + String(err);
        content.appendChild(fail);
      }
    });

    card.appendChild(det);
    return card;
  }

  function renderComparisonView(cmp, resetFilter) {
    state.activeComparison = cmp;
    el("detailTitle").textContent =
      "Multi-Vendor Quote Comparison (" + (cmp.vendors ? cmp.vendors.length : 0) + " Quotes)";
    el("detailSubtitle").textContent =
      "comparison_id=" + cmp.comparison_id + " | deterministic zero-LLM alignment";

    el("backToJobBtn").style.display = state.activeJob ? "inline-flex" : "none";
    el("copyIdBtn").style.display = "none";
    el("jumpSignOffBtn").style.display = "none";
    el("archiveBtn").style.display = "none";

    const dl = el("downloadBtn");
    if (cmp.report_url) {
      dl.href = cmp.report_url;
      dl.textContent = "Download Comparison .xlsx";
      dl.style.display = "inline-flex";
    } else {
      dl.style.display = "none";
    }

    const rows = Array.isArray(cmp.rows) ? cmp.rows : [];
    let failCnt = 0;
    let warnCnt = 0;
    let passCnt = 0;
    for (const r of rows) {
      if (r.status === "FAIL") failCnt += 1;
      else if (r.status === "NEEDS_REVIEW") warnCnt += 1;
      else if (r.status === "PASS") passCnt += 1;
    }

    if (resetFilter) {
      state.compareFilter = "ALL";
    }

    const grid = el("summaryGrid");
    clearNode(grid);
    grid.style.display = "grid";
    const stats = [
      ["Comparison Status", cmp.overall_status || "UNKNOWN", cmp.overall_status === "PASS" ? "v-pass" : "v-warn"],
      ["Quotes Aligned", String((cmp.vendors || []).length), ""],
      ["Total Line Groups", String(rows.length), ""],
      ["FAIL Rows", String(failCnt), failCnt > 0 ? "v-fail" : ""],
      ["NEEDS REVIEW", String(warnCnt), warnCnt > 0 ? "v-warn" : ""],
      ["PASS Rows", String(passCnt), passCnt > 0 ? "v-pass" : ""],
    ];
    for (const [k, v, cls] of stats) {
      const box = document.createElement("div");
      box.className = "stat";
      const ke = document.createElement("div");
      ke.className = "stat-k";
      ke.textContent = k;
      const ve = document.createElement("div");
      ve.className = "stat-v" + (cls ? " " + cls : "");
      ve.textContent = v;
      box.appendChild(ke);
      box.appendChild(ve);
      grid.appendChild(box);
    }

    el("filterBar").style.display = "flex";
    updateFilterBar(failCnt, warnCnt, passCnt, state.compareFilter);

    const body = el("detailBody");
    clearNode(body);

    const vMeta = Array.isArray(cmp.vendor_meta) ? cmp.vendor_meta : [];
    if (vMeta.length) {
      const vWrap = document.createElement("div");
      vWrap.className = "cmp-vendors";
      for (const vm of vMeta) {
        const vc = document.createElement("div");
        vc.className = "cmp-vendor-card";
        const vn = document.createElement("strong");
        vn.textContent = vm.vendor_label;
        vc.appendChild(vn);

        const fn = document.createElement("div");
        fn.className = "job-meta";
        fn.textContent = (vm.original_filename || vm.job_id) + " (seg " + vm.segment_index + ")";
        vc.appendChild(fn);

        const bRow = document.createElement("div");
        bRow.className = "cmp-vendor-badges";
        bRow.appendChild(makeBadge(vm.verification_status));
        bRow.appendChild(makeBadge(vm.review_status || "PENDING"));
        vc.appendChild(bRow);
        vWrap.appendChild(vc);
      }
      body.appendChild(vWrap);
    }

    const filtered = rows.filter(
      (r) => state.compareFilter === "ALL" || r.status === state.compareFilter
    );
    const card = document.createElement("div");
    card.className = "seg-card";
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "No comparison rows match filter: " + state.compareFilter;
      card.appendChild(empty);
      body.appendChild(card);
      return;
    }

    const vendors = Array.isArray(cmp.vendors) ? cmp.vendors : [];
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    const headers = ["Status", "Canonical Description", ...vendors, "Lowest", "Spread %", "Reason"];
    for (const h of headers) {
      const th = document.createElement("th");
      th.textContent = h;
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const r of filtered) {
      const tr = document.createElement("tr");
      if (r.status === "FAIL") tr.className = "row-fail";
      else if (r.status === "NEEDS_REVIEW") tr.className = "row-warn";

      const tdSt = document.createElement("td");
      tdSt.appendChild(makeBadge(r.status));
      tr.appendChild(tdSt);

      const tdDesc = document.createElement("td");
      tdDesc.textContent = r.canonical_description || "";
      tr.appendChild(tdDesc);

      const entries = r.entries || {};
      for (const vLabel of vendors) {
        const tdV = document.createElement("td");
        tdV.className = "mono";
        const ent = entries[vLabel];
        if (!ent) {
          tdV.textContent = "—";
        } else {
          if (r.lowest_vendor && r.lowest_vendor === vLabel) {
            tdV.classList.add("cmp-best");
          }
          const mainLine = document.createElement("div");
          mainLine.textContent =
            ent.base_unit_price != null
              ? "$" + ent.base_unit_price + (ent.base_uom ? " / " + ent.base_uom : "")
              : "N/A";
          tdV.appendChild(mainLine);

          const subLine = document.createElement("div");
          subLine.className = "cmp-cell-sub";
          const parts = [];
          if (ent.qty) parts.push("qty " + ent.qty + (ent.uom ? " " + ent.uom : ""));
          if (ent.extended_price != null) parts.push("ext $" + ent.extended_price);
          subLine.textContent = parts.join(" | ");
          tdV.appendChild(subLine);
        }
        tr.appendChild(tdV);
      }

      const tdLow = document.createElement("td");
      tdLow.className = "mono";
      tdLow.textContent = r.lowest_vendor || "—";
      tr.appendChild(tdLow);

      const tdSpread = document.createElement("td");
      tdSpread.className = "mono";
      tdSpread.textContent = r.spread_pct != null ? r.spread_pct + "%" : "—";
      tr.appendChild(tdSpread);

      const tdReason = document.createElement("td");
      tdReason.className = "mono";
      tdReason.textContent = r.reason || "";
      tr.appendChild(tdReason);

      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    card.appendChild(table);
    body.appendChild(card);
  }

  async function runComparison() {
    if (!state.compareSelected.length) return;
    const btn = el("compareRunBtn");
    const msg = el("compareMsg");
    btn.disabled = true;
    msg.style.display = "block";
    msg.className = "status-msg";
    msg.textContent = "Aligning vendor line items...";
    try {
      const resp = await fetch("/compare/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_ids: state.compareSelected,
          actor: state.lastReviewer || "reviewer",
        }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) {
        msg.className = "status-msg err";
        msg.textContent = data.detail || "Comparison failed (" + resp.status + ")";
        return;
      }
      msg.style.display = "none";
      msg.textContent = "";
      renderComparisonView(data, true);
    } catch (err) {
      msg.className = "status-msg err";
      msg.textContent = "Comparison request failed: " + String(err);
    } finally {
      btn.disabled = false;
    }
  }

  function renderJobDetail(job, resetFilter) {
    state.activeJob = job;
    el("detailTitle").textContent = job.original_filename || "Job " + job.job_id;
    el("detailSubtitle").textContent =
      job.profile +
      " | updated " +
      formatTime(job.updated_at || job.created_at) +
      (job.document_id ? " | doc " + job.document_id.slice(0, 8) : "");

    const copyBtn = el("copyIdBtn");
    copyBtn.style.display = "inline-flex";
    copyBtn.textContent = "Copy ID";

    const jumpBtn = el("jumpSignOffBtn");
    jumpBtn.style.display = job.status === "COMPLETED" && !job.archived_at ? "inline-flex" : "none";

    const dl = el("downloadBtn");
    if (job.has_report && job.report_url) {
      dl.href = job.report_url;
      dl.textContent = "Download .xlsx";
      dl.style.display = "inline-flex";
    } else {
      dl.style.display = "none";
    }

    const archBtn = el("archiveBtn");
    if (job.status === "COMPLETED" || job.status === "FAILED") {
      archBtn.style.display = "inline-flex";
      if (job.archived_at) {
        archBtn.textContent = "Restore Job";
        archBtn.className = "secondary";
      } else {
        archBtn.textContent = job.status === "FAILED" ? "Dismiss Crashed" : "Archive";
        archBtn.className = job.status === "FAILED" ? "danger" : "secondary";
      }
    } else {
      archBtn.style.display = "none";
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

    if (resetFilter) {
      if (failCnt > 0) state.filter = "FAIL";
      else if (warnCnt > 0) state.filter = "NEEDS_REVIEW";
      else state.filter = "ALL";
    }

    const grid = el("summaryGrid");
    clearNode(grid);
    grid.style.display = "grid";
    const machineLabel = statusPresentation(
      job.status === "FAILED" ? "FAILED" : job.document_status || job.status
    ).label;
    const stats = [
      ["Machine Verdict", machineLabel, ""],
      [
        "Human Sign-Off",
        job.status === "FAILED" ? "N/A (CRASHED)" : job.review_status || "PENDING",
        job.review_status === "APPROVED" ? "v-pass" : job.review_status ? "v-warn" : "",
      ],
      ["FAIL Checks", String(failCnt), failCnt > 0 ? "v-fail" : ""],
      ["NEEDS REVIEW", String(warnCnt), warnCnt > 0 ? "v-warn" : ""],
      ["PASS Checks", String(passCnt), passCnt > 0 ? "v-pass" : ""],
      ["Segments", String(job.segment_count || 0), ""],
      ["Tokens (in/out)", pTok + " / " + cTok, ""],
    ];
    for (const [k, v, valCls] of stats) {
      const box = document.createElement("div");
      box.className = "stat";
      const ke = document.createElement("div");
      ke.className = "stat-k";
      ke.textContent = k;
      const ve = document.createElement("div");
      ve.className = "stat-v" + (valCls ? " " + valCls : "");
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

    if (job.status === "FAILED" || job.error_message) {
      const errBox = document.createElement("div");
      errBox.className = "seg-card crash-card";
      const head = document.createElement("div");
      head.className = "seg-head";
      head.appendChild(makeBadge("FAILED"));
      if (!job.archived_at) {
        const dismiss = document.createElement("button");
        dismiss.type = "button";
        dismiss.className = "danger";
        dismiss.textContent = "Dismiss Crashed Job";
        dismiss.addEventListener("click", () => archiveOrRestoreJob(job.job_id, false));
        head.appendChild(dismiss);
      } else {
        head.appendChild(makeBadge("ARCHIVED"));
      }
      errBox.appendChild(head);

      const explain = document.createElement("div");
      explain.className = "job-meta";
      explain.style.whiteSpace = "normal";
      explain.textContent =
        "This run stopped before verification completed. Human sign-off applies only to completed runs; dismiss this crashed job to clear your active queue.";
      errBox.appendChild(explain);

      if (job.error_message) {
        const msg = document.createElement("pre");
        msg.textContent = job.error_message;
        errBox.appendChild(msg);
      }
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

    if (exts.length) {
      el("filterBar").style.display = "flex";
      updateFilterBar(failCnt, warnCnt, passCnt);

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
              if (c.status === "FAIL") tr.className = "row-fail";
              else if (c.status === "NEEDS_REVIEW") tr.className = "row-warn";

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
            det.className = "json-det";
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
    } else {
      el("filterBar").style.display = "none";
      if (!job.error_message && !job.triage_reason) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "No segment extractions recorded for this job.";
        body.appendChild(empty);
      }
    }

    if (job.status === "COMPLETED" || (job.review_history && job.review_history.length)) {
      body.appendChild(renderHumanReviewCard(job));
    }
    body.appendChild(renderAuditLedgerCard(job));
  }

  async function selectJob(jobId, opts) {
    const options = opts || {};
    const changedJob = state.selectedJobId !== jobId;
    state.selectedJobId = jobId;
    state.activeComparison = null;
    el("backToJobBtn").style.display = "none";
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    syncActiveSidebarHighlight();

    const seq = ++state.detailReqSeq;
    const resp = await fetch("/jobs/" + encodeURIComponent(jobId));
    if (!resp.ok || seq !== state.detailReqSeq) return;
    const job = await safeJson(resp);
    if (seq !== state.detailReqSeq) return;

    const wasRunning =
      state.activeJob &&
      state.activeJob.job_id === jobId &&
      (state.activeJob.status === "QUEUED" || state.activeJob.status === "RUNNING");

    renderJobDetail(job, changedJob);

    if (options.refreshList || (wasRunning && job.status !== "QUEUED" && job.status !== "RUNNING")) {
      await loadJobs();
    }

    if (job.status === "QUEUED" || job.status === "RUNNING") {
      state.pollTimer = setTimeout(() => selectJob(jobId, { refreshList: false }), 1200);
    }
  }

  function stepSelection(delta) {
    if (!state.jobs.length) return;
    const idx = state.jobs.findIndex((j) => j.job_id === state.selectedJobId);
    const nextIdx =
      idx < 0 ? 0 : Math.max(0, Math.min(state.jobs.length - 1, idx + delta));
    const target = state.jobs[nextIdx];
    if (target && target.job_id !== state.selectedJobId) {
      selectJob(target.job_id, { refreshList: false });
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
    el("refreshBtn").addEventListener("click", () => loadJobs());

    el("dismissFailedBtn").addEventListener("click", async () => {
      const btn = el("dismissFailedBtn");
      btn.disabled = true;
      try {
        const resp = await fetch("/jobs/archive-failed", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ actor: state.lastReviewer || "reviewer" }),
        });
        if (resp.ok) {
          await loadJobs();
          if (state.jobs.length > 0) {
            if (!state.jobs.some((j) => j.job_id === state.selectedJobId)) {
              await selectJob(state.jobs[0].job_id, { refreshList: false });
            }
          } else {
            clearJobDetail("All crashed jobs dismissed.");
          }
        }
      } finally {
        btn.disabled = false;
      }
    });

    let searchTimer = null;
    el("jobSearch").addEventListener("input", (e) => {
      state.search = e.target.value || "";
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadJobs(), 180);
    });

    for (const tabBtn of el("queueTabs").querySelectorAll("button[data-tab]")) {
      tabBtn.addEventListener("click", async () => {
        state.tab = tabBtn.getAttribute("data-tab") || "active";
        for (const b of el("queueTabs").querySelectorAll("button[data-tab]")) {
          b.classList.toggle("active", b === tabBtn);
        }
        await loadJobs();
        if (state.jobs.length > 0) {
          if (!state.jobs.some((j) => j.job_id === state.selectedJobId)) {
            await selectJob(state.jobs[0].job_id, { refreshList: false });
          }
        } else {
          clearJobDetail(
            state.tab === "archived"
              ? "No archived jobs yet."
              : "No jobs match this queue filter."
          );
        }
      });
    }

    el("copyIdBtn").addEventListener("click", async () => {
      if (!state.activeJob) return;
      try {
        await navigator.clipboard.writeText(state.activeJob.job_id);
        el("copyIdBtn").textContent = "Copied!";
        setTimeout(() => {
          if (el("copyIdBtn")) el("copyIdBtn").textContent = "Copy ID";
        }, 1200);
      } catch (_err) {
        // Clipboard unavailable in non-secure contexts
      }
    });

    el("jumpSignOffBtn").addEventListener("click", () => {
      const card = el("humanSignOffCard");
      if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
    });

    el("archiveBtn").addEventListener("click", async () => {
      if (!state.activeJob) return;
      el("archiveBtn").disabled = true;
      try {
        await archiveOrRestoreJob(state.activeJob.job_id, Boolean(state.activeJob.archived_at));
      } finally {
        el("archiveBtn").disabled = false;
      }
    });

    el("compareRunBtn").addEventListener("click", runComparison);
    el("compareClearBtn").addEventListener("click", () => {
      state.compareSelected = [];
      renderJobList();
    });
    el("backToJobBtn").addEventListener("click", () => {
      state.activeComparison = null;
      el("backToJobBtn").style.display = "none";
      if (state.activeJob) renderJobDetail(state.activeJob, false);
    });

    for (const btn of el("filterBar").querySelectorAll("button[data-filter]")) {
      btn.addEventListener("click", () => {
        const nextFilter = btn.getAttribute("data-filter") || "ALL";
        if (state.activeComparison) {
          state.compareFilter = nextFilter;
          renderComparisonView(state.activeComparison, false);
        } else if (state.activeJob) {
          state.filter = nextFilter;
          renderJobDetail(state.activeJob, false);
        }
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
        const data = await safeJson(resp);
        if (!resp.ok) {
          setMsg(data.detail || "Upload failed", true);
          return;
        }
        setMsg("Queued job " + data.job_id, false);
        state.tab = "active";
        for (const b of el("queueTabs").querySelectorAll("button[data-tab]")) {
          b.classList.toggle("active", b.getAttribute("data-tab") === "active");
        }
        await loadJobs();
        await selectJob(data.job_id, { refreshList: false });
      } catch (err) {
        setMsg("Request failed: " + String(err), true);
      } finally {
        el("submitBtn").disabled = false;
      }
    });

    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName ? e.target.tagName : "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        stepSelection(1);
      } else if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        stepSelection(-1);
      }
    });
  }

  wireEvents();
  loadProfiles();
  loadJobs({ autoSelectFirst: true, autoOpenUploadIfEmpty: true });
})();
"""
