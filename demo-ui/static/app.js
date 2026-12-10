// Open ScholarPeer — Minimal Demo Frontend (vanilla ES module)

const state = {
  stepsMeta: [],
  knownSources: [],
  defaultNewWsRoot: "",
  workspaces: [],
  currentWorkspace: null,
  workspaceInfo: null,
  runner: { status: "idle", thread_id: null, active_step: null, queue: [] },
  selectedSteps: new Set(),
  literatureRounds: 1,
  showRawEvents: false,
  activeArtifact: null,
  artifactRawMode: false,
  artifactCache: null,
  itemNodes: new Map(), // item_id -> DOM node for live updates
  installJobId: null,
};

const $ = (id) => document.getElementById(id);

// ---------- Safe lightweight Markdown renderer ----------

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderInline(text) {
  let out = escapeHtml(text);
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  return out;
}

function renderMarkdown(md) {
  const lines = String(md ?? "").replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let inCode = false;
  let codeBuf = [];
  let listType = null;
  let tableRows = [];

  const flushList = () => {
    if (listType) {
      html.push(`</${listType}>`);
      listType = null;
    }
  };

  const flushTable = () => {
    if (!tableRows.length) return;
    const parseRow = (r) =>
      r.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
    const header = parseRow(tableRows[0]);
    const bodyStart =
      tableRows.length > 1 && /^[\s|:-]+$/.test(tableRows[1]) ? 2 : 1;
    let t = "<table><thead><tr>";
    for (const h of header) t += `<th>${renderInline(h)}</th>`;
    t += "</tr></thead><tbody>";
    for (let i = bodyStart; i < tableRows.length; i++) {
      const cells = parseRow(tableRows[i]);
      t += "<tr>";
      for (const c of cells) t += `<td>${renderInline(c)}</td>`;
      t += "</tr>";
    }
    t += "</tbody></table>";
    html.push(t);
    tableRows = [];
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      flushList();
      flushTable();
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        html.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
        inCode = false;
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(line);
      continue;
    }

    if (line.trim().startsWith("|") && line.includes("|")) {
      flushList();
      tableRows.push(line.trim());
      continue;
    }
    flushTable();

    const trimmed = line.trim();
    if (!trimmed) {
      flushList();
      continue;
    }

    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      flushList();
      const lvl = heading[1].length;
      html.push(`<h${lvl}>${renderInline(heading[2])}</h${lvl}>`);
      continue;
    }

    if (trimmed.startsWith("> ")) {
      flushList();
      html.push(`<blockquote>${renderInline(trimmed.slice(2))}</blockquote>`);
      continue;
    }

    const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
    if (ulMatch) {
      if (listType !== "ul") {
        flushList();
        listType = "ul";
        html.push("<ul>");
      }
      html.push(`<li>${renderInline(ulMatch[1])}</li>`);
      continue;
    }

    const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
    if (olMatch) {
      if (listType !== "ol") {
        flushList();
        listType = "ol";
        html.push("<ol>");
      }
      html.push(`<li>${renderInline(olMatch[1])}</li>`);
      continue;
    }

    flushList();
    html.push(`<p>${renderInline(line)}</p>`);
  }

  flushList();
  flushTable();
  if (inCode) {
    html.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
  }
  return html.join("\n");
}

// ---------- API helpers ----------

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function showBanner(msg, isError = false) {
  const el = $("workspace-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.toggle("banner-error", isError);
  el.classList.remove("hidden");
}

// ---------- Rendering: Workspace, Pipeline, Parameters ----------

function renderWorkspaceSelect() {
  const sel = $("workspace-select");
  sel.innerHTML = "";
  const seen = new Set();

  for (const ws of state.workspaces) {
    const opt = document.createElement("option");
    opt.value = ws.path;
    opt.textContent = ws.label || ws.path;
    sel.appendChild(opt);
    seen.add(ws.path);
  }

  if (state.currentWorkspace && !seen.has(state.currentWorkspace)) {
    const opt = document.createElement("option");
    opt.value = state.currentWorkspace;
    opt.textContent = state.currentWorkspace;
    sel.appendChild(opt);
  }

  if (!sel.options.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "No workspace found — click + New Workspace";
    sel.appendChild(opt);
  }

  if (state.currentWorkspace) {
    sel.value = state.currentWorkspace;
  }
}

function renderRunnerStatus() {
  const r = state.runner || { status: "idle" };
  const badge = $("runner-badge");
  const isRunning = r.status !== "idle";

  if (r.status === "running") {
    badge.textContent = `Running: ${r.active_label || r.active_step || "Codex"}`;
    badge.className = "pill pill-running";
  } else if (r.status === "stopping") {
    badge.textContent = "Stopping…";
    badge.className = "pill pill-warn";
  } else {
    badge.textContent = "Idle";
    badge.className = "pill pill-idle";
  }

  const tidBadge = $("thread-badge");
  if (r.thread_id) {
    tidBadge.textContent = `session: ${r.thread_id.slice(0, 12)}…`;
    tidBadge.title = `Active Codex thread_id: ${r.thread_id}`;
    tidBadge.classList.remove("hidden");
  } else {
    tidBadge.classList.add("hidden");
  }

  $("btn-stop").classList.toggle("hidden", !isRunning);
  $("btn-run-selected").disabled = isRunning || !state.currentWorkspace;
  $("btn-send-followup").disabled = isRunning || !state.currentWorkspace;
  $("btn-reset-session").disabled = isRunning;

  renderStepsList();
}

function renderStepsList() {
  const container = $("steps-list");
  container.innerHTML = "";
  const phases = state.workspaceInfo?.session?.phases || {};
  const isRunning = state.runner.status !== "idle";

  for (const step of state.stepsMeta) {
    const p = phases[step.id] || { status: "pending", notes: "" };
    const isActive = state.runner.active_step === step.id && isRunning;
    const displayStatus = isActive ? "running" : (p.status || "pending");

    const row = document.createElement("div");
    row.className = `step-row${isActive ? " is-active" : ""}`;

    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "step-check";
    check.checked = state.selectedSteps.has(step.id);
    check.addEventListener("change", () => {
      if (check.checked) state.selectedSteps.add(step.id);
      else state.selectedSteps.delete(step.id);
      updateRunButtonLabel();
    });

    const info = document.createElement("div");
    info.className = "step-info";
    const noteText =
      p.notes ||
      (p.skip_reason ? `Skipped: ${p.skip_reason}` : step.short);
    const extraLit =
      step.id === "literature" && p.rounds_completed
        ? ` (${p.rounds_completed}/3 rounds)`
        : "";
    info.innerHTML = `
      <div class="step-title-line">
        <span class="step-num">${step.index}</span>
        <span class="step-name">${escapeHtml(step.label)}${escapeHtml(extraLit)}</span>
      </div>
      <div class="step-note" title="${escapeHtml(noteText)}">${escapeHtml(noteText)}</div>
    `;

    const actions = document.createElement("div");
    actions.className = "step-actions";

    const pill = document.createElement("span");
    pill.className = `pill pill-${displayStatus}`;
    pill.textContent = displayStatus.replace("_", " ");

    const runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.className = "btn btn-ghost btn-sm";
    runBtn.textContent = p.status === "completed" ? "Re-run" : "Run";
    runBtn.disabled = isRunning || !state.workspaceInfo?.has_codex_skills;
    runBtn.title = step.description;
    runBtn.addEventListener("click", () => runSteps([step.id], false));

    actions.append(pill, runBtn);
    row.append(check, info, actions);
    container.appendChild(row);
  }
  updateRunButtonLabel();
}

function updateRunButtonLabel() {
  const btn = $("btn-run-selected");
  const ordered = state.stepsMeta
    .map((s) => s.id)
    .filter((id) => state.selectedSteps.has(id));
  const mode = document.querySelector('input[name="advance-mode"]:checked')?.value || "pause";

  if (!ordered.length) {
    btn.textContent = "Select a step to run";
    btn.disabled = true;
    return;
  }
  btn.disabled = state.runner.status !== "idle" || !state.workspaceInfo?.has_codex_skills;
  if (mode === "auto" && ordered.length > 1) {
    btn.textContent = `Run ${ordered.length} Selected Steps`;
  } else {
    const first = state.stepsMeta.find((s) => s.id === ordered[0]);
    btn.textContent = `Run Next: ${first ? first.label : ordered[0]}`;
  }
}

function syncParametersFromWorkspace(wsInfo, resetDefaults = false) {
  const session = wsInfo?.session || {};
  const paperSel = $("param-paper");
  const prevPaper = paperSel.value;
  paperSel.innerHTML = "";

  const inputs = wsInfo?.inputs || [];
  if (!inputs.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "No paper in workspace — upload one →";
    paperSel.appendChild(opt);
  } else {
    for (const item of inputs) {
      const opt = document.createElement("option");
      opt.value = item.rel_path;
      opt.textContent = `${item.name} (${formatBytes(item.size)})`;
      paperSel.appendChild(opt);
    }
    const sessionPaper = session.paper?.path || "";
    if (!resetDefaults && prevPaper && inputs.some((i) => i.rel_path === prevPaper)) {
      paperSel.value = prevPaper;
    } else if (sessionPaper && inputs.some((i) => i.rel_path === sessionPaper)) {
      paperSel.value = sessionPaper;
    }
  }

  if (resetDefaults) {
    $("param-venue-name").value = session.venue?.name || "";
    $("param-venue-year").value = session.venue?.year || "";
    $("param-paper-id").value = session.paper?.id || "unpublished";
    $("param-cutoff").value =
      session.paper?.cutoff_date || new Date().toISOString().slice(0, 10);

    const pairs = Number(session.qa_pairs_per_criterion) || 2;
    $("param-qa-pairs").value = String(Math.max(2, Math.min(10, pairs)));
    $("qa-pairs-val").textContent = $("param-qa-pairs").value;
  }

  // Q&A criteria dropdown
  const critSel = $("param-qa-criterion");
  const prevCrit = critSel.value;
  critSel.innerHTML = '<option value="">All criteria</option>';
  for (const c of session.qa_criteria || []) {
    const opt = document.createElement("option");
    opt.value = c.slug;
    opt.textContent = `${c.label} (${c.slug})`;
    critSel.appendChild(opt);
  }
  if (prevCrit && (session.qa_criteria || []).some((c) => c.slug === prevCrit)) {
    critSel.value = prevCrit;
  }

  // Sources (.env)
  const sourcesGrid = $("sources-grid");
  sourcesGrid.innerHTML = "";
  const enabledSources = new Set(wsInfo?.env?.sources || state.knownSources);
  for (const src of state.knownSources) {
    const lbl = document.createElement("label");
    lbl.className = "source-item";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = src;
    cb.checked = enabledSources.has(src);
    lbl.append(cb, document.createTextNode(src));
    sourcesGrid.appendChild(lbl);
  }

  const keys = wsInfo?.env?.keys_present || {};
  const activeKeys = Object.entries(keys)
    .filter(([, present]) => present)
    .map(([k]) => k.replace("_API_KEY", "").replace("_API_TOKEN", ""));
  $("env-hint").textContent = activeKeys.length
    ? `Keys detected in .env: ${activeKeys.join(", ")}`
    : "Anonymous rate limits (no API keys detected in .env)";
}

function selectDefaultSteps(wsInfo) {
  state.selectedSteps.clear();
  const phases = wsInfo?.session?.phases || {};
  const pending = state.stepsMeta.filter(
    (s) => (phases[s.id]?.status || "pending") !== "completed"
  );
  if (pending.length) {
    state.selectedSteps.add(pending[0].id);
  } else if (state.stepsMeta.length) {
    state.selectedSteps.add(state.stepsMeta[state.stepsMeta.length - 1].id);
  }
}

// ---------- Rendering: Artifacts ----------

function renderArtifactsList() {
  const artifacts = state.workspaceInfo?.artifacts || [];
  $("artifact-count").textContent = String(artifacts.length);
  const list = $("artifact-list");
  list.innerHTML = "";

  if (!artifacts.length) {
    list.innerHTML = '<div class="hint" style="padding:10px">No .brain/ artifacts yet.</div>';
    return;
  }

  const groups = [
    ["review", "Final Review"],
    ["raw", "Raw Phase Artifacts"],
    ["input", "Input"],
    ["meta", "Session"],
  ];

  for (const [key, label] of groups) {
    const items = artifacts.filter((a) => a.group === key);
    if (!items.length) continue;
    const h = document.createElement("div");
    h.className = "artifact-group-title";
    h.textContent = label;
    list.appendChild(h);

    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `artifact-item${state.activeArtifact === item.rel_path ? " active" : ""}`;
      btn.innerHTML = `
        <span class="artifact-item-name" title="${escapeHtml(item.brain_path)}">${escapeHtml(item.name)}</span>
        <span class="artifact-item-meta">${formatBytes(item.size)}</span>
      `;
      btn.addEventListener("click", () => openArtifact(item.rel_path));
      list.appendChild(btn);
    }
  }
}

async function openArtifact(relPath) {
  if (!state.currentWorkspace) return;
  state.activeArtifact = relPath;
  renderArtifactsList();

  $("artifact-title").textContent = `.brain/${relPath}`;
  $("artifact-content").innerHTML = '<div class="hint">Loading…</div>';

  try {
    const q = new URLSearchParams({ workspace: state.currentWorkspace, file: relPath });
    const data = await api(`/api/workspace/artifact?${q}`);
    state.artifactCache = data;
    $("btn-artifact-raw").classList.toggle("hidden", !data.is_text);
    $("btn-artifact-copy").classList.toggle("hidden", !data.is_text);
    renderArtifactContent();
  } catch (err) {
    $("artifact-content").innerHTML = `<div class="feed-error">${escapeHtml(err.message)}</div>`;
  }
}

function renderArtifactContent() {
  const data = state.artifactCache;
  const el = $("artifact-content");
  if (!data) return;
  if (!data.is_text) {
    el.innerHTML = `<div class="empty-state">Binary file (<code>${escapeHtml(data.brain_path)}</code>, ${formatBytes(data.size)}).</div>`;
    return;
  }
  const isJson = data.name.endsWith(".json");
  if (state.artifactRawMode || isJson) {
    el.innerHTML = `<pre><code>${escapeHtml(data.content)}</code></pre>`;
  } else {
    el.innerHTML = renderMarkdown(data.content);
  }
  $("btn-artifact-raw").textContent = state.artifactRawMode ? "Rendered" : "Raw";
}

// ---------- Rendering: Live Session Feed ----------

function clearEmptyState() {
  const feed = $("session-feed");
  const empty = feed.querySelector(".empty-state");
  if (empty) empty.remove();
}

function scrollFeedToBottom() {
  const feed = $("session-feed");
  feed.scrollTop = feed.scrollHeight;
}

function appendStepStarted(data) {
  clearEmptyState();
  state.itemNodes.clear();
  const card = document.createElement("div");
  card.className = "feed-step-banner";
  const threadNote = data.resumed_thread_id
    ? `resuming ${data.resumed_thread_id.slice(0, 10)}…`
    : "new Codex session";
  card.innerHTML = `
    <div class="feed-step-head">
      <span>▸ ${escapeHtml(data.label || data.step_id)}</span>
      <span class="pill pill-mono">${escapeHtml(threadNote)}</span>
    </div>
    <details class="feed-step-details">
      <summary>Prompt &amp; command</summary>
      <pre>${escapeHtml((data.command || []).join(" "))}\n\n---\n${escapeHtml(data.prompt || "")}</pre>
    </details>
  `;
  $("session-feed").appendChild(card);
  scrollFeedToBottom();
}

function appendStepFinished(data) {
  clearEmptyState();
  const ok = data.exit_code === 0 && !data.stopped;
  const el = document.createElement("div");
  el.className = `feed-finish${ok ? "" : " is-fail"}`;
  const statusText = data.stopped
    ? "Stopped by user"
    : ok
      ? `Completed in ${data.elapsed_seconds}s`
      : `Exited with code ${data.exit_code} (${data.elapsed_seconds}s)`;
  el.innerHTML = `
    <strong>${escapeHtml(data.label || data.step_id)} — ${escapeHtml(statusText)}</strong>
    <span>${data.thread_id ? `thread ${escapeHtml(data.thread_id.slice(0, 10))}…` : ""}</span>
  `;
  $("session-feed").appendChild(el);
  scrollFeedToBottom();
}

function appendCodexEvent(ev) {
  clearEmptyState();
  const feed = $("session-feed");

  if (state.showRawEvents && ev.raw) {
    const rawNode = document.createElement("pre");
    rawNode.className = "feed-raw";
    rawNode.textContent = JSON.stringify(ev.raw, null, 2);
    feed.appendChild(rawNode);
    scrollFeedToBottom();
    return;
  }

  const kind = ev.kind;
  const itemKey = ev.item_id ? `${kind}:${ev.item_id}` : null;

  if (kind === "thread_started" && ev.thread_id) {
    state.runner.thread_id = ev.thread_id;
    renderRunnerStatus();
    return;
  }

  if (kind === "turn_started") return;

  if (kind === "agent_message") {
    if (!ev.text) return;
    let node = itemKey ? state.itemNodes.get(itemKey) : null;
    if (!node) {
      node = document.createElement("div");
      node.className = "feed-message";
      feed.appendChild(node);
      if (itemKey) state.itemNodes.set(itemKey, node);
    }
    node.innerHTML = `
      <div class="feed-message-label">Codex</div>
      <div class="markdown-body">${renderMarkdown(ev.text)}</div>
    `;
    scrollFeedToBottom();
    return;
  }

  if (kind === "reasoning") {
    if (!ev.text) return;
    let node = itemKey ? state.itemNodes.get(itemKey) : null;
    if (!node) {
      node = document.createElement("details");
      node.className = "feed-reasoning";
      feed.appendChild(node);
      if (itemKey) state.itemNodes.set(itemKey, node);
    }
    node.innerHTML = `
      <summary>Reasoning</summary>
      <div class="markdown-body" style="margin-top:4px">${renderMarkdown(ev.text)}</div>
    `;
    scrollFeedToBottom();
    return;
  }

  if (kind === "command_execution") {
    let node = itemKey ? state.itemNodes.get(itemKey) : null;
    if (!node) {
      node = document.createElement("details");
      node.className = "feed-tool";
      feed.appendChild(node);
      if (itemKey) state.itemNodes.set(itemKey, node);
    }
    const statusChip =
      ev.exit_code !== null && ev.exit_code !== undefined
        ? `exit ${ev.exit_code}`
        : ev.status || ev.phase;
    node.innerHTML = `
      <summary>
        <span>$ ${escapeHtml(ev.command || "(shell command)")}</span>
        <span class="pill pill-muted">${escapeHtml(statusChip)}</span>
      </summary>
      ${ev.output ? `<pre>${escapeHtml(ev.output)}</pre>` : ""}
    `;
    scrollFeedToBottom();
    return;
  }

  if (kind === "mcp_tool_call") {
    let node = itemKey ? state.itemNodes.get(itemKey) : null;
    if (!node) {
      node = document.createElement("details");
      node.className = "feed-tool";
      feed.appendChild(node);
      if (itemKey) state.itemNodes.set(itemKey, node);
    }
    const label = ev.server ? `${ev.server}.${ev.tool}` : ev.tool || "mcp_tool";
    const body = JSON.stringify(
      { arguments: ev.arguments, error: ev.error, result: ev.result },
      null,
      2
    );
    node.innerHTML = `
      <summary>
        <span>MCP: ${escapeHtml(label)}</span>
        <span class="pill pill-muted">${escapeHtml(ev.status || ev.phase)}</span>
      </summary>
      <pre>${escapeHtml(body.slice(0, 4000))}</pre>
    `;
    scrollFeedToBottom();
    return;
  }

  if (kind === "file_change") {
    const changes = (ev.changes || [])
      .map((c) => `${c.kind || "edit"} ${c.path || ""}`.trim())
      .join(", ");
    if (!changes) return;
    let node = itemKey ? state.itemNodes.get(itemKey) : null;
    if (!node) {
      node = document.createElement("div");
      node.className = "feed-tool";
      feed.appendChild(node);
      if (itemKey) state.itemNodes.set(itemKey, node);
    }
    node.innerHTML = `<code>File change: ${escapeHtml(changes)}</code>`;
    scrollFeedToBottom();
    return;
  }

  if (kind === "web_search" && ev.query) {
    const node = document.createElement("div");
    node.className = "feed-tool";
    node.innerHTML = `<code>Web search: ${escapeHtml(ev.query)}</code>`;
    feed.appendChild(node);
    scrollFeedToBottom();
    return;
  }

  if (kind === "turn_completed" && ev.usage) {
    const u = ev.usage;
    const parts = [];
    if (u.input_tokens) parts.push(`in ${u.input_tokens}`);
    if (u.cached_input_tokens) parts.push(`cached ${u.cached_input_tokens}`);
    if (u.output_tokens) parts.push(`out ${u.output_tokens}`);
    if (!parts.length) return;
    const node = document.createElement("div");
    node.className = "hint";
    node.style.textAlign = "right";
    node.textContent = `Tokens: ${parts.join(" · ")}`;
    feed.appendChild(node);
    scrollFeedToBottom();
    return;
  }

  if (kind === "error") {
    const node = document.createElement("div");
    node.className = "feed-error";
    node.textContent = ev.message || "Codex error";
    feed.appendChild(node);
    scrollFeedToBottom();
    return;
  }

  if (kind === "stdout_text" && ev.text) {
    const node = document.createElement("div");
    node.className = "feed-stderr";
    node.textContent = ev.text;
    feed.appendChild(node);
    scrollFeedToBottom();
  }
}

function appendStderr(data) {
  if (!data?.text) return;
  clearEmptyState();
  const el = document.createElement("div");
  el.className = "feed-stderr";
  el.textContent = `[stderr] ${data.text}`;
  $("session-feed").appendChild(el);
  scrollFeedToBottom();
}

// ---------- Data loading & actions ----------

function collectParams() {
  return {
    paper_path: $("param-paper").value,
    venue_name: $("param-venue-name").value.trim(),
    venue_year: $("param-venue-year").value.trim(),
    paper_id: $("param-paper-id").value.trim(),
    cutoff_date: $("param-cutoff").value,
    custom_guidelines: $("param-custom-guidelines").value.trim(),
    literature_rounds: state.literatureRounds,
    qa_pairs_per_criterion: Number($("param-qa-pairs").value) || 2,
    qa_criterion_slug: $("param-qa-criterion").value,
    extra_instructions: $("param-extra").value.trim(),
  };
}

function collectRuntime() {
  return {
    profile: $("runtime-profile").value.trim(),
    model: $("runtime-model").value.trim(),
    sandbox_policy: $("runtime-sandbox").value,
  };
}

async function loadWorkspacesList() {
  const data = await api("/api/workspaces");
  state.workspaces = data.workspaces || [];
  state.defaultNewWsRoot = data.default_new_workspace_root || "";
  renderWorkspaceSelect();
}

async function selectWorkspace(wsPath, resetDefaults = true) {
  if (!wsPath) return;
  state.currentWorkspace = wsPath;
  renderWorkspaceSelect();
  try {
    const q = new URLSearchParams({ workspace: wsPath });
    const data = await api(`/api/workspace/state?${q}`);
    state.workspaceInfo = data.workspace;
    state.runner = data.runner || state.runner;

    if (!data.workspace.exists) {
      showBanner(`Directory does not exist: ${wsPath}`, true);
    } else if (!data.workspace.has_codex_skills) {
      showBanner(
        `This folder does not have OSP Codex skills installed yet (.agents/skills/). Use "+ New Workspace" to install Codex into it.`,
        false
      );
    } else {
      showBanner("");
    }

    if (resetDefaults) {
      selectDefaultSteps(data.workspace);
    }
    syncParametersFromWorkspace(data.workspace, resetDefaults);
    renderRunnerStatus();
    renderArtifactsList();

    if (
      state.activeArtifact &&
      data.workspace.artifacts.some((a) => a.rel_path === state.activeArtifact)
    ) {
      openArtifact(state.activeArtifact);
    } else if (resetDefaults && data.workspace.artifacts.length) {
      openArtifact(data.workspace.artifacts[0].rel_path);
    }
  } catch (err) {
    showBanner(err.message, true);
  }
}

async function runSteps(stepIds, autoAdvance) {
  if (!state.currentWorkspace) return;
  switchTab("session");
  try {
    const res = await api("/api/run/steps", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        workspace: state.currentWorkspace,
        steps: stepIds,
        params: collectParams(),
        runtime: collectRuntime(),
        auto_advance: autoAdvance,
        reuse_session: $("runtime-reuse-session").checked,
      }),
    });
    state.runner = res.runner;
    renderRunnerStatus();
  } catch (err) {
    showBanner(err.message, true);
  }
}

async function sendFollowup(message) {
  if (!state.currentWorkspace || !message.trim()) return;
  switchTab("session");
  try {
    const res = await api("/api/run/followup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        workspace: state.currentWorkspace,
        message: message.trim(),
        runtime: collectRuntime(),
      }),
    });
    state.runner = res.runner;
    renderRunnerStatus();
    $("followup-input").value = "";
  } catch (err) {
    showBanner(err.message, true);
  }
}

// ---------- SSE subscription ----------

function connectSSE() {
  const es = new EventSource("/api/events");

  es.addEventListener("hello", (e) => {
    const payload = JSON.parse(e.data);
    if (payload.runner) {
      state.runner = payload.runner;
      renderRunnerStatus();
    }
    if (Array.isArray(payload.history) && payload.history.length && $("session-feed").querySelector(".empty-state")) {
      for (const item of payload.history) {
        if (item.event === "step_started") appendStepStarted(item.data);
        else if (item.event === "codex_event") appendCodexEvent(item.data);
        else if (item.event === "codex_stderr") appendStderr(item.data);
        else if (item.event === "step_finished") appendStepFinished(item.data);
      }
    }
  });

  es.addEventListener("step_started", (e) => {
    const data = JSON.parse(e.data);
    state.runner.status = "running";
    state.runner.active_step = data.step_id;
    state.runner.active_label = data.label;
    appendStepStarted(data);
    renderRunnerStatus();
  });

  es.addEventListener("codex_event", (e) => {
    appendCodexEvent(JSON.parse(e.data));
  });

  es.addEventListener("codex_stderr", (e) => {
    appendStderr(JSON.parse(e.data));
  });

  es.addEventListener("step_finished", (e) => {
    const data = JSON.parse(e.data);
    appendStepFinished(data);
    if (data.workspace_state && data.workspace_state.path === state.currentWorkspace) {
      state.workspaceInfo = data.workspace_state;
      syncParametersFromWorkspace(data.workspace_state, false);
      renderStepsList();
      renderArtifactsList();
      if (state.activeArtifact) {
        openArtifact(state.activeArtifact);
      }
    }
  });

  es.addEventListener("runner_status", (e) => {
    state.runner = JSON.parse(e.data);
    renderRunnerStatus();
  });

  es.addEventListener("session_reset", (e) => {
    state.runner = JSON.parse(e.data);
    renderRunnerStatus();
  });

  es.addEventListener("install_started", (e) => {
    const data = JSON.parse(e.data);
    if (data.job_id !== state.installJobId) return;
    const log = $("install-log");
    log.classList.remove("hidden");
    log.textContent = `Starting installation in ${data.path}…\n`;
  });

  es.addEventListener("install_log", (e) => {
    const data = JSON.parse(e.data);
    if (data.job_id !== state.installJobId) return;
    const log = $("install-log");
    log.classList.remove("hidden");
    log.textContent += `${data.line}\n`;
    log.scrollTop = log.scrollHeight;
  });

  es.addEventListener("install_done", async (e) => {
    const data = JSON.parse(e.data);
    if (data.job_id !== state.installJobId) return;
    const log = $("install-log");
    $("btn-create-ws-submit").disabled = false;
    if (data.exit_code === 0) {
      log.textContent += "\n✅ Workspace ready! Switching to it…\n";
      await loadWorkspacesList();
      await selectWorkspace(data.path, true);
      setTimeout(() => $("modal-new-ws").close(), 650);
    } else {
      log.textContent += `\n❌ Install failed (exit ${data.exit_code}): ${data.error || "see log above"}\n`;
    }
  });
}

// ---------- Tabs & UI events ----------

function switchTab(name) {
  const isSession = name === "session";
  $("tab-session").classList.toggle("active", isSession);
  $("tab-artifacts").classList.toggle("active", !isSession);
  $("panel-session").classList.toggle("active", isSession);
  $("panel-artifacts").classList.toggle("active", !isSession);
  $("raw-toggle-wrap").classList.toggle("hidden", !isSession);
  $("btn-clear-feed").classList.toggle("hidden", !isSession);
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function bindEvents() {
  $("workspace-select").addEventListener("change", (e) => {
    if (e.target.value) selectWorkspace(e.target.value, true);
  });

  $("btn-refresh").addEventListener("click", async () => {
    await loadWorkspacesList();
    if (state.currentWorkspace) await selectWorkspace(state.currentWorkspace, false);
  });

  $("btn-select-pending").addEventListener("click", () => {
    const phases = state.workspaceInfo?.session?.phases || {};
    state.selectedSteps = new Set(
      state.stepsMeta
        .filter((s) => (phases[s.id]?.status || "pending") !== "completed")
        .map((s) => s.id)
    );
    renderStepsList();
  });

  $("btn-select-all").addEventListener("click", () => {
    state.selectedSteps = new Set(state.stepsMeta.map((s) => s.id));
    renderStepsList();
  });

  $("btn-select-none").addEventListener("click", () => {
    state.selectedSteps.clear();
    renderStepsList();
  });

  document.querySelectorAll('input[name="advance-mode"]').forEach((el) => {
    el.addEventListener("change", updateRunButtonLabel);
  });

  $("btn-run-selected").addEventListener("click", () => {
    const ordered = state.stepsMeta
      .map((s) => s.id)
      .filter((id) => state.selectedSteps.has(id));
    const autoAdvance =
      document.querySelector('input[name="advance-mode"]:checked')?.value === "auto";
    if (ordered.length) runSteps(ordered, autoAdvance);
  });

  $("btn-stop").addEventListener("click", async () => {
    try {
      const res = await api("/api/run/stop", { method: "POST" });
      state.runner = res.runner;
      renderRunnerStatus();
    } catch (err) {
      showBanner(err.message, true);
    }
  });

  $("btn-reset-session").addEventListener("click", async () => {
    try {
      const res = await api("/api/session/reset", { method: "POST" });
      state.runner = res.runner;
      $("session-feed").innerHTML =
        '<div class="empty-state"><div class="empty-title">Session reset</div><p>The next step or message will start a fresh Codex background session.</p></div>';
      renderRunnerStatus();
    } catch (err) {
      showBanner(err.message, true);
    }
  });

  // Literature rounds segmented control
  $("lit-rounds-group").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.literatureRounds = Number(btn.dataset.rounds) || 1;
    $("lit-rounds-group").querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b === btn);
    });
  });

  $("param-qa-pairs").addEventListener("input", (e) => {
    $("qa-pairs-val").textContent = e.target.value;
  });

  // Paper upload
  $("paper-upload-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file || !state.currentWorkspace) return;
    $("upload-status").textContent = `Uploading ${file.name}…`;
    try {
      const q = new URLSearchParams({
        workspace: state.currentWorkspace,
        filename: file.name,
      });
      const res = await api(`/api/workspace/upload?${q}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      });
      state.workspaceInfo = res.workspace;
      syncParametersFromWorkspace(res.workspace, false);
      $("param-paper").value = res.uploaded.rel_path;
      renderArtifactsList();
      $("upload-status").textContent = `Saved to ${res.uploaded.rel_path}`;
    } catch (err) {
      $("upload-status").textContent = `Upload failed: ${err.message}`;
    } finally {
      e.target.value = "";
    }
  });

  // Save .env sources
  $("btn-save-env").addEventListener("click", async () => {
    if (!state.currentWorkspace) return;
    const picked = Array.from(
      $("sources-grid").querySelectorAll('input[type="checkbox"]:checked')
    ).map((el) => el.value);
    try {
      const res = await api("/api/workspace/env", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace: state.currentWorkspace,
          sources: picked,
        }),
      });
      if (state.workspaceInfo) state.workspaceInfo.env = res.env;
      $("env-hint").textContent = `Saved OSP_SOURCES (${res.env.sources.length} enabled)`;
    } catch (err) {
      $("env-hint").textContent = `Error: ${err.message}`;
    }
  });

  // Tabs & feed controls
  $("tab-session").addEventListener("click", () => switchTab("session"));
  $("tab-artifacts").addEventListener("click", () => switchTab("artifacts"));
  $("toggle-raw-jsonl").addEventListener("change", (e) => {
    state.showRawEvents = e.target.checked;
  });
  $("btn-clear-feed").addEventListener("click", () => {
    state.itemNodes.clear();
    $("session-feed").innerHTML =
      '<div class="empty-state">Feed cleared (active Codex thread is preserved).</div>';
  });

  // Follow-up composer
  $("followup-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendFollowup($("followup-input").value);
  });
  $("followup-input").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      sendFollowup($("followup-input").value);
    }
  });

  // Artifact toolbar
  $("btn-artifact-raw").addEventListener("click", () => {
    state.artifactRawMode = !state.artifactRawMode;
    renderArtifactContent();
  });
  $("btn-artifact-copy").addEventListener("click", async () => {
    if (!state.artifactCache?.content) return;
    await navigator.clipboard.writeText(state.artifactCache.content);
    $("btn-artifact-copy").textContent = "Copied";
    setTimeout(() => {
      $("btn-artifact-copy").textContent = "Copy";
    }, 1200);
  });

  // New Workspace Modal
  const updateNewWsPreview = () => {
    const custom = $("new-ws-path").value.trim();
    const name = $("new-ws-name").value.trim() || "demo-review";
    $("new-ws-preview").textContent = custom
      ? `Will install into: ${custom}`
      : `Default path: ${state.defaultNewWsRoot}/${name}`;
  };
  $("btn-new-ws").addEventListener("click", () => {
    $("new-ws-name").value = `demo-${new Date().toISOString().slice(11, 19).replace(/:/g, "")}`;
    $("new-ws-path").value = "";
    $("install-log").classList.add("hidden");
    $("install-log").textContent = "";
    $("btn-create-ws-submit").disabled = false;
    updateNewWsPreview();
    $("modal-new-ws").showModal();
  });
  $("new-ws-name").addEventListener("input", updateNewWsPreview);
  $("new-ws-path").addEventListener("input", updateNewWsPreview);
  $("btn-close-new-ws").addEventListener("click", () => $("modal-new-ws").close());
  $("btn-cancel-new-ws").addEventListener("click", () => $("modal-new-ws").close());
  $("form-new-ws").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("btn-create-ws-submit").disabled = true;
    try {
      const res = await api("/api/workspaces/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("new-ws-name").value.trim(),
          path: $("new-ws-path").value.trim(),
        }),
      });
      state.installJobId = res.job_id;
    } catch (err) {
      $("btn-create-ws-submit").disabled = false;
      const log = $("install-log");
      log.classList.remove("hidden");
      log.textContent = `Error: ${err.message}`;
    }
  });

  // Attach Custom Path Modal
  $("btn-attach-path").addEventListener("click", () => {
    $("attach-path-input").value = state.currentWorkspace || "";
    $("modal-attach").showModal();
  });
  $("btn-close-attach").addEventListener("click", () => $("modal-attach").close());
  $("btn-cancel-attach").addEventListener("click", () => $("modal-attach").close());
  $("form-attach").addEventListener("submit", async (e) => {
    e.preventDefault();
    const p = $("attach-path-input").value.trim();
    if (p) {
      $("modal-attach").close();
      await selectWorkspace(p, true);
    }
  });
}

// ---------- Bootstrap ----------

async function init() {
  bindEvents();
  try {
    const health = await api("/api/health");
    state.stepsMeta = health.steps || [];
    state.knownSources = health.known_sources || [];
    state.defaultNewWsRoot = health.default_new_workspace_root || "";
    state.runner = health.runner || state.runner;

    const codexBadge = $("codex-badge");
    if (health.codex?.available) {
      const prof = health.default_profile ? ` · ${health.default_profile}` : "";
      codexBadge.textContent = `${health.codex.version || "Codex ready"}${prof}`;
      codexBadge.className = "pill pill-ready";
    } else {
      codexBadge.textContent = "Codex CLI not found";
      codexBadge.className = "pill pill-error";
    }

    if (typeof health.default_profile === "string") {
      $("runtime-profile").value = health.default_profile;
    }
    const dl = $("codex-profiles-list");
    dl.innerHTML = "";
    for (const p of health.codex_profiles || []) {
      const opt = document.createElement("option");
      opt.value = p;
      dl.appendChild(opt);
    }

    await loadWorkspacesList();
    connectSSE();

    if (health.default_workspace) {
      await selectWorkspace(health.default_workspace, true);
    } else {
      renderStepsList();
      renderRunnerStatus();
    }
  } catch (err) {
    showBanner(`Failed to initialize demo console: ${err.message}`, true);
  }
}

init();
