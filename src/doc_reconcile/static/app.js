(function () {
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
    previewReqSeq: 0,
    previewOpen: false,
    previewPage: 1,
    previewZoomed: false,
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

  function closePreview() {
    state.previewOpen = false;
    state.previewReqSeq += 1;
    el("pdfPreviewPanel").style.display = "none";
    clearNode(el("pdfOverlay"));
  }

  async function openPdfPreview(pageNum, opts) {
    const job = state.activeJob;
    if (!job || !job.has_preview) return;
    const options = opts || {};
    const totalPages = Math.max(1, Number(job.page_count || 1));
    const safePage = Math.max(1, Math.min(totalPages, Number(pageNum || 1)));

    state.previewOpen = true;
    state.previewPage = safePage;
    const seq = ++state.previewReqSeq;

    const panel = el("pdfPreviewPanel");
    panel.style.display = "block";
    el("pdfPageTitle").textContent =
      "PDF Evidence Preview — " + (job.original_filename || "Document");
    el("pdfPageIndicator").textContent = "Page " + safePage + " / " + totalPages;
    el("pdfPrevBtn").disabled = safePage <= 1;
    el("pdfNextBtn").disabled = safePage >= totalPages;

    const caption = el("pdfCaption");
    const badge = el("pdfMatchBadge");
    const overlay = el("pdfOverlay");
    clearNode(overlay);

    const img = el("pdfImage");
    img.src =
      "/jobs/" + encodeURIComponent(job.job_id) + "/pages/" + safePage;

    const snippet = (options.snippet || "").trim();
    const actual = (options.actual || "").trim();
    const checkStatus = String(options.status || "").toUpperCase();

    if (snippet || actual) {
      badge.className = "badge b-info";
      badge.textContent = "LOCATING...";
      caption.textContent =
        (options.checkName ? "[" + options.checkName + "] " : "") +
        (snippet || actual);

      const q = new URLSearchParams();
      if (snippet) q.set("snippet", snippet);
      if (actual) q.set("actual", actual);
      try {
        const resp = await fetch(
          "/jobs/" +
            encodeURIComponent(job.job_id) +
            "/pages/" +
            safePage +
            "/locate?" +
            q.toString()
        );
        if (seq !== state.previewReqSeq) return;
        if (!resp.ok) {
          badge.className = "badge b-muted";
          badge.textContent = "PAGE ONLY";
          return;
        }
        const loc = await safeJson(resp);
        if (seq !== state.previewReqSeq) return;
        const boxes = Array.isArray(loc.boxes) ? loc.boxes : [];
        if (boxes.length) {
          const mq = String(loc.match_quality || "fuzzy").toUpperCase();
          badge.className = mq === "EXACT" ? "badge b-pass" : "badge b-warn";
          badge.textContent = mq + " MATCH (" + boxes.length + ")";
          for (const b of boxes) {
            const boxEl = document.createElement("div");
            boxEl.className =
              "pdf-box" + (checkStatus === "FAIL" ? " box-fail" : "");
            boxEl.style.left = (b.x0 * 100).toFixed(3) + "%";
            boxEl.style.top = (b.y0 * 100).toFixed(3) + "%";
            boxEl.style.width = Math.max(0.8, (b.x1 - b.x0) * 100).toFixed(3) + "%";
            boxEl.style.height = Math.max(0.8, (b.y1 - b.y0) * 100).toFixed(3) + "%";
            if (b.text) boxEl.title = b.text;
            overlay.appendChild(boxEl);
          }
        } else {
          badge.className = "badge b-muted";
          badge.textContent = "PAGE ONLY (NO EXACT BOX)";
        }
      } catch (_err) {
        if (seq === state.previewReqSeq) {
          badge.className = "badge b-muted";
          badge.textContent = "PAGE ONLY";
        }
      }
    } else {
      badge.className = "badge b-muted";
      badge.textContent = "PAGE VIEW";
      caption.textContent = "Click any check citation pill (p.N) below to highlight its source text.";
    }

    if (options.scrollIntoView) {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  async function loadProfiles() {
    const resp = await fetch("/profiles");
    if (!resp.ok) return;
    const data = await safeJson(resp);
    const sel = el("profileSelect");
    clearNode(sel);
    const profiles = Array.isArray(data.profiles) ? data.profiles : [];
    const ordered = [
      "quote_normalizer",
      "submittal_spec_verifier",
      "coa_spec_verifier",
      "generic_summary",
    ].filter((p) =>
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
    syncScheduleVisibility();
  }

  function syncScheduleVisibility() {
    const wrap = el("scheduleWrap");
    if (!wrap) return;
    const isSubmittal = el("profileSelect").value === "submittal_spec_verifier";
    wrap.style.display = isSubmittal ? "block" : "none";
    if (!isSubmittal) {
      el("scheduleInput").value = "";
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
      syncCompareBar();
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
    closePreview();
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    el("detailTitle").textContent = "Verification Inspector";
    el("detailSubtitle").textContent = "";
    el("backToJobBtn").style.display = "none";
    el("previewBtn").style.display = "none";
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
      note.textContent =
        "This job is archived. Click Restore Job above before recording a new sign-off.";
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
    hint.textContent =
      "Expand to load immutable ingest, triage, split, LLM, verify, and review events.";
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
    closePreview();
    el("detailTitle").textContent =
      "Multi-Vendor Quote Comparison (" + (cmp.vendors ? cmp.vendors.length : 0) + " Quotes)";
    el("detailSubtitle").textContent =
      "comparison_id=" + cmp.comparison_id + " | deterministic zero-LLM alignment";

    el("backToJobBtn").style.display = state.activeJob ? "inline-flex" : "none";
    el("previewBtn").style.display = "none";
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
      [
        "Comparison Status",
        cmp.overall_status || "UNKNOWN",
        cmp.overall_status === "PASS" ? "v-pass" : "v-warn",
      ],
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
    if (resetFilter) closePreview();

    el("detailTitle").textContent = job.original_filename || "Job " + job.job_id;
    el("detailSubtitle").textContent =
      job.profile +
      " | updated " +
      formatTime(job.updated_at || job.created_at) +
      (job.document_id ? " | doc " + job.document_id.slice(0, 8) : "") +
      (job.page_count ? " | " + job.page_count + "p" : "");

    const prevBtn = el("previewBtn");
    if (job.has_preview) {
      prevBtn.style.display = "inline-flex";
      prevBtn.textContent = state.previewOpen ? "Hide PDF" : "Preview PDF";
    } else {
      prevBtn.style.display = "none";
      closePreview();
    }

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
          makeBadge(
            ext.skipped ? "SKIPPED" : ext.verification_status || (ext.error ? "FAILED" : "PASS")
          )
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
              if (job.has_preview && c.citation_page != null) {
                const citBtn = document.createElement("button");
                citBtn.type = "button";
                citBtn.className = "cite-btn";
                citBtn.textContent = "View p." + c.citation_page;
                citBtn.title = "Open PDF page and highlight citation";
                citBtn.addEventListener("click", () => {
                  openPdfPreview(c.citation_page, {
                    snippet: c.citation_snippet || "",
                    actual: c.actual || "",
                    checkName: c.check_name || "",
                    status: c.status || "",
                    scrollIntoView: true,
                  });
                  el("previewBtn").textContent = "Hide PDF";
                });
                tdCit.appendChild(citBtn);
                const snip = document.createElement("span");
                snip.textContent = c.citation_snippet || "";
                tdCit.appendChild(snip);
              } else {
                const pg = c.citation_page != null ? "p." + c.citation_page + ": " : "";
                tdCit.textContent = pg + (c.citation_snippet || "");
              }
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
    const nextIdx = idx < 0 ? 0 : Math.max(0, Math.min(state.jobs.length - 1, idx + delta));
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

    el("profileSelect").addEventListener("change", syncScheduleVisibility);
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

    el("previewBtn").addEventListener("click", () => {
      if (state.previewOpen) {
        closePreview();
        el("previewBtn").textContent = "Preview PDF";
      } else {
        openPdfPreview(state.previewPage || 1, { scrollIntoView: true });
        el("previewBtn").textContent = "Hide PDF";
      }
    });
    el("pdfCloseBtn").addEventListener("click", () => {
      closePreview();
      if (state.activeJob && state.activeJob.has_preview) {
        el("previewBtn").textContent = "Preview PDF";
      }
    });
    el("pdfPrevBtn").addEventListener("click", () => {
      if (state.previewPage > 1) openPdfPreview(state.previewPage - 1);
    });
    el("pdfNextBtn").addEventListener("click", () => {
      openPdfPreview(state.previewPage + 1);
    });
    el("pdfZoomBtn").addEventListener("click", () => {
      state.previewZoomed = !state.previewZoomed;
      el("pdfStage").classList.toggle("zoomed", state.previewZoomed);
      el("pdfZoomBtn").textContent = state.previewZoomed ? "Fit Width" : "Zoom 150%";
    });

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
      const schedInput = el("scheduleInput");
      if (
        el("profileSelect").value === "submittal_spec_verifier" &&
        schedInput.files &&
        schedInput.files[0]
      ) {
        fd.append("spec_schedule", schedInput.files[0]);
      }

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
      } else if (e.key === "Escape" && state.previewOpen) {
        closePreview();
        if (state.activeJob && state.activeJob.has_preview) {
          el("previewBtn").textContent = "Preview PDF";
        }
      }
    });
  }

  wireEvents();
  loadProfiles();
  loadJobs({ autoSelectFirst: true, autoOpenUploadIfEmpty: true });
})();
