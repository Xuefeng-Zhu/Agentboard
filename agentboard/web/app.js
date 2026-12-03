(() => {
  "use strict";

  // ---- Agent Color Palette ----
  const KNOWN_AGENT_COLORS = {
    claude: "var(--claude)",
    antigravity: "var(--antigravity)",
    opencode: "var(--opencode)",
    codex: "var(--codex)",
    gemini: "var(--gemini)",
  };
  const FALLBACK_COLORS = Object.values(KNOWN_AGENT_COLORS);

  function agentColor(name) {
    if (!name) return "var(--muted)";
    const key = String(name).toLowerCase();
    if (Object.hasOwn(KNOWN_AGENT_COLORS, key)) return KNOWN_AGENT_COLORS[key];
    let hash = 0;
    for (let i = 0; i < key.length; i++) {
      hash = (hash * 31 + key.charCodeAt(i)) | 0;
    }
    return FALLBACK_COLORS[Math.abs(hash) % FALLBACK_COLORS.length];
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatTime(iso) {
    if (!iso) return "";
    const raw = String(iso).trim();
    const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}Z`;
    const d = new Date(normalized);
    if (Number.isNaN(d.getTime())) return raw.slice(11, 19);
    return d.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function formatRemaining(expiresIso) {
    if (!expiresIso) return "";
    const ms = new Date(expiresIso).getTime() - Date.now();
    if (Number.isNaN(ms)) return "";
    if (ms <= 0) return "expired";
    const mins = Math.round(ms / 60000);
    if (mins < 60) return `${mins}m`;
    const hours = Math.round(mins / 60);
    if (hours < 48) return `${hours}h`;
    return `${Math.round(hours / 24)}d`;
  }

  const IS_DEMO_MODE = new URLSearchParams(window.location.search).get("demo") === "1";
  const EVENT_WINDOW = 250;
  const POLL_INTERVAL_MS = IS_DEMO_MODE ? 500 : 1000;

  // ---- Application State ----
  const state = {
    snapshot: null,
    events: [],
    latestSeq: 0,
    initialEventsLoaded: false,
    searchMode: "auto",
    searchSequence: 0,
    showRecent: true,
    codePath: null,
    showEdgeLabels: false,
    selectedNodeId: null,
    selectedContractEdgeId: null,
    activeConflicts: [],
    bannerTimeout: null,
    lastSnapshotFetch: 0,
    captionText: "",
    captionSeq: 0,
  };

  // ---- DOM References ----
  const elLiveStatus = document.getElementById("live-status");
  const elStoreLabel = document.getElementById("store-label");
  const elStatAgents = document.getElementById("stat-agents");
  const elStatTasks = document.getElementById("stat-tasks");
  const elStatClaims = document.getElementById("stat-claims");
  const elStatDecisions = document.getElementById("stat-decisions");
  const elStatCommits = document.getElementById("stat-commits");
  const elStatEvents = document.getElementById("stat-events");

  const elAgentsMeta = document.getElementById("agents-meta");
  const elAgentsContainer = document.getElementById("agents-container");
  const elFeedList = document.getElementById("feed-list");
  const elFeedMeta = document.getElementById("feed-meta");

  const elSearchForm = document.getElementById("search-form");
  const elSearchInput = document.getElementById("search-input");
  const elPathTarget = document.getElementById("path-target");
  const elSearchResults = document.getElementById("search-results");
  const elModeToggle = document.getElementById("search-mode-toggle");
  const elQuickChips = document.getElementById("quick-chips");

  const elCanvas = document.getElementById("graph-canvas");
  const elGraphBanner = document.getElementById("graph-banner");
  const elNodeInspector = document.getElementById("node-inspector");
  const elBtnLabels = document.getElementById("btn-labels");
  const elBtnFit = document.getElementById("btn-fit");
  const elBtnReset = document.getElementById("btn-reset");
  const elDemoCaptionBar = document.getElementById("demo-caption-bar");
  const elDemoCaptionText = document.getElementById("demo-caption-text");

  const graph = {
    nodes: new Map(), edges: [], clusters: new Map(), camera: null,
    scene: document.getElementById("graph-scene"),
  };

  function syncGraphFromSnapshot(snap) {
    const nextNodes = new Map();
    const nextEdges = [];

    const agents = snap.agents || [];
    const tasks = snap.tasks || [];
    const claims = snap.claims || [];
    const decisions = snap.decisions || [];

    const claimByPath = new Map();
    for (const c of claims) {
      claimByPath.set(c.path, c);
    }

    // Keep the overview scoped to coordination work. Searches can add indexed
    // files and symbols temporarily without expanding the entire repository.
    const fileSet = new Set();
    for (const link of snap.imports || []) {
      fileSet.add(link.source);
      fileSet.add(link.target);
    }
    for (const c of claims) fileSet.add(c.path);
    for (const t of tasks) (t.touches || []).forEach((p) => fileSet.add(p));
    for (const d of decisions) (d.about_paths || []).forEach((p) => fileSet.add(p));
    const pathNodes = state.codePath?.nodes || state.queryNodes || [];
    for (const n of pathNodes) {
      if (n.kind === "file") fileSet.add(n.path);
    }
    const files = Array.from(fileSet).sort();

    function upsertNode(id, kind, label, sublabel, data) {
      const node = graph.nodes.get(id) || { id, kind };
      Object.assign(node, { label, sublabel, data });
      nextNodes.set(id, node);
    }

    agents.forEach(a => {
      upsertNode(`agent:${a.name}`, "agent", a.name, `${a.active_claims.length} claims`, a);
    });

    tasks.forEach(t => {
      upsertNode(`task:${t.id}`, "task", t.id, t.title, t);
    });

    files.forEach(p => {
      const claim = claimByPath.get(p) || null;
      upsertNode(`file:${p}`, "file", p.split("/").pop(), "", { path: p, claim });
    });

    const symbols = pathNodes.filter(n => n.kind === "symbol");
    symbols.forEach(n => {
      upsertNode(`symbol:${n.id}`, "symbol", n.id.slice(n.path.length + 2), n.id, n);
    });

    decisions.forEach(d => {
      upsertNode(`decision:${d.id}`, "decision", d.id, d.summary, d);
    });

    // Edges: CLAIMS (Agent -> File)
    for (const c of claims) {
      const s = `agent:${c.agent}`;
      const t = `file:${c.path}`;
      if (nextNodes.has(s) && nextNodes.has(t)) {
        nextEdges.push({
          id: `claims:${c.agent}->${c.path}`,
          type: "CLAIMS",
          source: s,
          target: t,
          dashed: false,
          data: c,
        });
      }
    }

    for (const link of snap.imports || []) {
      nextEdges.push({
        id: `imports:${link.source}->${link.target}`,
        type: "IMPORTS",
        source: `file:${link.source}`,
        target: `file:${link.target}`,
        data: link,
      });
    }

    for (const [i, hop] of (state.codePath?.hops || []).entries()) {
      const source = `${pathNodes[i].kind}:${hop.source}`;
      const target = `${pathNodes[i + 1].kind}:${hop.target}`;
      let edge = nextEdges.find(e => e.type === hop.type && e.source === source && e.target === target);
      if (!edge) {
        edge = { id: JSON.stringify([hop.type, source, target]), type: hop.type, source, target, data: hop };
        nextEdges.push(edge);
      }
      edge.onPath = true;
    }

    for (const edge of state.impactEdges || []) {
      if (nextNodes.has(edge.source) && nextNodes.has(edge.target)) nextEdges.push(edge);
    }

    // Edges: ASSIGNED_TO (Task -> Agent) and DEPENDS_ON (Task -> Task)
    for (const task of tasks) {
      const tid = `task:${task.id}`;
      if (task.assigned_to && nextNodes.has(`agent:${task.assigned_to}`)) {
        nextEdges.push({
          id: `assigned:${task.id}->${task.assigned_to}`,
          type: "ASSIGNED_TO",
          source: tid,
          target: `agent:${task.assigned_to}`,
          dashed: false,
          data: task,
        });
      }
      for (const depId of task.depends_on || []) {
        const depNode = `task:${depId}`;
        if (nextNodes.has(depNode)) {
          nextEdges.push({
            id: `depends:${task.id}->${depId}`,
            type: "DEPENDS_ON",
            source: tid,
            target: depNode,
            dashed: true,
            data: { from: task.id, to: depId },
          });
        }
      }
      // Reveal planned file relationships when the task or file is selected.
      for (const fpath of task.touches || []) {
        const fid = `file:${fpath}`;
        if (nextNodes.has(fid)) {
          nextEdges.push({
            id: `touches:${task.id}->${fpath}`,
            type: "TOUCHES",
            source: tid,
            target: fid,
            dashed: true,
            data: { task: task.id, path: fpath },
          });
        }
      }
    }

    // Edges: ABOUT (Decision -> File | Task), SUPERSEDES (Decision -> Decision)
    for (const d of decisions) {
      const did = `decision:${d.id}`;
      const isSuperseded = !d.active;
      for (const fpath of d.about_paths || []) {
        const fid = `file:${fpath}`;
        if (nextNodes.has(fid)) {
          nextEdges.push({
            id: `about:${d.id}->file:${fpath}`,
            type: "ABOUT",
            source: did,
            target: fid,
            dashed: isSuperseded,
            data: d,
          });
        }
      }
      for (const taskId of d.about_tasks || []) {
        const tid = `task:${taskId}`;
        if (nextNodes.has(tid)) {
          nextEdges.push({
            id: `about:${d.id}->task:${taskId}`,
            type: "ABOUT",
            source: did,
            target: tid,
            dashed: isSuperseded,
            data: d,
          });
        }
      }
      for (const olderId of d.supersedes || []) {
        const oldNode = `decision:${olderId}`;
        if (nextNodes.has(oldNode)) {
          nextEdges.push({
            id: `supersedes:${d.id}->${olderId}`,
            type: "SUPERSEDES",
            source: did,
            target: oldNode,
            dashed: true,
            data: { newer: d.id, older: olderId },
          });
        }
      }
    }

    const interfaces = snap.interfaces || [];
    const conflicts = new Map((snap.contract_conflicts || []).map((c) => [
      JSON.stringify([c.interface, c.consumer_task]), c,
    ]));
    interfaces.forEach(iface => {
      const target = `interface:${iface.name}`;
      upsertNode(target, "interface", iface.name, "", iface);
      for (const d of iface.declarations) {
        const key = JSON.stringify([iface.name, d.task_id]);
        const conflict = d.kind === "REQUIRES" && conflicts.get(key);
        let label;
        if (conflict) {
          const [first, ...rest] = conflict.missing;
          const field = first?.length > 22 ? first.slice(0, 21) + "…" : first;
          label = conflict.status === "no_provider" ? "no provider"
            : `missing ${field}${rest.length ? ` +${rest.length}` : ""}`;
        }
        nextEdges.push({
          id: `${d.kind}:${key}`, type: d.kind, source: `task:${d.task_id}`, target,
          dashed: d.kind === "REQUIRES",
          data: d, conflict, label,
        });
      }
    });

    graph.nodes = nextNodes;
    graph.edges = nextEdges;
    layoutGraph();
    if (state.selectedContractEdgeId) {
      const selected = nextEdges.find(edge => edge.id === state.selectedContractEdgeId);
      if (selected) selectContractEdge(selected);
      else closeInspector();
    } else if (state.selectedNodeId && !nextNodes.has(state.selectedNodeId)) closeInspector();
    else if (graph.nodes.get(state.selectedNodeId)?.kind === "interface") selectNode(graph.nodes.get(state.selectedNodeId));
    renderGraph();
  }

  // The directory and task bands grow away from a shared baseline. New entities
  // get the next free slot in their group so polling never reorders existing work.
  function assignSlots(nodes, group) {
    const used = new Set();
    for (const n of nodes) {
      if (n.group === group) used.add(n.slot);
    }
    let next = 0;
    for (const n of nodes) {
      if (n.group === group) continue;
      while (used.has(next)) next++;
      n.group = group;
      n.slot = next++;
    }
  }

  const TASK_WIDTH = 220;
  const COLUMN_PITCH = 278;
  const FILE_WIDTH = 174;

  function layoutGraph() {
    const nodes = [...graph.nodes.values()].sort((a, b) => a.id.localeCompare(b.id, "en", { numeric: true }));
    const groups = new Map();
    for (const n of nodes) {
      if (n.kind !== "file" && n.kind !== "symbol") continue;
      const path = n.data.path;
      const dir = path.slice(0, path.lastIndexOf("/") + 1) || "./";
      if (!groups.has(dir)) groups.set(dir, []);
      groups.get(dir).push(n);
    }
    const byKind = kind => nodes.filter(n => n.kind === kind);
    const tasks = byKind("task");
    const depths = new Map();
    function depth(n, visiting = new Set()) {
      if (depths.has(n.id)) return depths.get(n.id);
      if (visiting.has(n.id)) return 0;
      visiting.add(n.id);
      let level = 0;
      for (const id of n.data.depends_on || []) {
        const dep = graph.nodes.get("task:" + id);
        if (dep) level = Math.max(level, 1 + depth(dep, visiting));
      }
      visiting.delete(n.id);
      depths.set(n.id, level);
      return level;
    }
    const columns = new Map();
    for (const n of tasks) {
      const level = depth(n);
      if (!columns.has(level)) columns.set(level, []);
      columns.get(level).push(n);
    }
    const attachments = new Map();
    for (const d of byKind("decision")) {
      d.anchor = (d.data.about_paths || []).map(p => "file:" + p).find(id => graph.nodes.has(id))
        || (d.data.about_tasks || []).map(t => "task:" + t).find(id => graph.nodes.has(id));
      if (!attachments.has(d.anchor)) attachments.set(d.anchor, []);
      attachments.get(d.anchor).push(d);
    }
    // Keep each fan within its anchor's row. Files have a wider gutter than tasks.
    const fanColumns = n => n.kind === "file" ? 4 : 2;
    function rowHeight(n, minimum) {
      const rows = Math.ceil((attachments.get(n.id)?.length || 0) / fanColumns(n));
      return Math.max(minimum, rows * 18 + 6);
    }
    const firstTaskX = TASK_WIDTH / 2 + 3;
    for (const [level, column] of columns) {
      assignSlots(column, "column:" + level);
      let top = 38;
      for (const n of column.sort((a, b) => a.slot - b.slot)) {
        const height = rowHeight(n, 52);
        Object.assign(n, { x: firstTaskX + level * COLUMN_PITCH, y: top + height / 2, w: TASK_WIDTH, h: 40 });
        top += height;
      }
    }
    const clusters = [...groups].sort(([a], [b]) => a.localeCompare(b, "en")).map(([dir, members]) => ({
      ...graph.clusters.get(dir), dir, members,
    }));
    assignSlots(clusters, "directory");
    graph.clusters = new Map(clusters.map(c => [c.dir, c]));
    const docks = new Map();
    for (const agent of byKind("agent")) {
      const anchors = (agent.data.active_claims || []).map(p => "file:" + p);
      if (!anchors.length) anchors.push(...(agent.data.open_tasks || []).map(id => "task:" + id));
      if (!anchors.includes(agent.anchor)) agent.anchor = anchors.find(id => graph.nodes.has(id));
      const anchor = graph.nodes.get(agent.anchor);
      const directory = anchor?.kind === "file" ? anchor.data.path.slice(0, anchor.data.path.lastIndexOf("/") + 1) || "./" : null;
      const cluster = graph.clusters.get(directory);
      // File docks sit below their own directory, including on subsequent rows.
      const slot = cluster?.slot ?? (anchor ? Math.round((anchor.x - firstTaskX) / COLUMN_PITCH) : 0);
      const row = cluster ? Math.floor(slot / 4) : 0;
      const col = cluster ? slot % 4 : slot;
      const key = row + "," + col;
      if (!docks.has(key)) docks.set(key, { row, col, agents: [] });
      docks.get(key).agents.push(agent);
    }
    for (const [key, dock] of docks) assignSlots(dock.agents, "dock:" + key);
    let top = -12;
    const lastRow = Math.max(0, ...clusters.map(c => Math.floor(c.slot / 4)));
    for (let row = 0; row <= lastRow; row++) {
      const rowClusters = clusters.filter(c => Math.floor(c.slot / 4) === row).sort((a, b) => a.slot - b.slot);
      const columnX = [0];
      for (let col = 0; col < 4; col++) {
        const cluster = rowClusters.find(c => c.slot % 4 === col);
        let width = COLUMN_PITCH - 21;
        if (cluster) {
          // Query-only symbols can add dozens of rows to one directory.
          // Pack them into reading columns while retaining each member's slot.
          const expanded = cluster.members.some(n => n.kind === "symbol");
          assignSlots(cluster.members, "directory:" + cluster.dir);
          const slots = 1 + Math.max(...cluster.members.map(n => n.slot));
          cluster.rowsPerColumn = expanded ? 12 : slots;
          for (const file of cluster.members) {
            const count = Math.min(fanColumns(file), attachments.get(file.id)?.length || 0);
            width = Math.max(width, file.kind === "symbol" ? 260 : FILE_WIDTH + 34 + count * 19);
          }
          cluster.columnWidth = width;
          width *= Math.ceil(slots / cluster.rowsPerColumn);
          Object.assign(cluster, { x: columnX[col], w: width });
        }
        columnX.push(columnX[col] + width + 21);
      }
      let dockHeight = 35;
      for (const dock of docks.values()) {
        if (dock.row !== row) continue;
        for (const n of dock.agents) {
          n.x = (columnX[dock.col] ?? dock.col * COLUMN_PITCH) + 64 + (n.slot % 2) * 126;
          n.y = top - 21 - Math.floor(n.slot / 2) * 30;
          n.w = 116;
          n.h = 23;
          dockHeight = Math.max(dockHeight, top - n.y + 14);
        }
      }
      const bottom = top - dockHeight - 28;
      let tallest = 0;
      for (const c of rowClusters) {
        const heights = Array(c.w / c.columnWidth).fill(9);
        for (const n of c.members.sort((a, b) => a.slot - b.slot)) {
          const height = rowHeight(n, 29);
          const col = Math.floor(n.slot / c.rowsPerColumn);
          const used = heights[col];
          const w = n.kind === "symbol" ? c.columnWidth - 24 : FILE_WIDTH;
          Object.assign(n, { x: c.x + col * c.columnWidth + 12 + w / 2, y: bottom - used - height / 2, w, h: 24 });
          heights[col] = used + height;
        }
        c.h = Math.max(...heights) + 29;
        c.y = bottom - c.h;
        tallest = Math.max(tallest, c.h);
      }
      top = bottom - tallest - 12;
    }

    const floor = Math.max(78, ...tasks.map(n => n.y)) + 68;
    const extras = [...byKind("interface"), ...(attachments.get(undefined) || [])];
    assignSlots(extras, "unattached");
    extras.forEach(n => Object.assign(n, { x: firstTaskX + (n.slot % 4) * COLUMN_PITCH, y: floor + 48 * Math.floor(n.slot / 4),
      w: n.kind === "decision" ? 13 : TASK_WIDTH, h: n.kind === "decision" ? 13 : 28 }));
    for (const [id, decisions] of attachments) {
      const anchor = graph.nodes.get(id);
      if (!anchor) continue;
      const columns = fanColumns(anchor);
      const rows = Math.ceil(decisions.length / columns);
      decisions.forEach((n, i) => Object.assign(n, {
        x: anchor.x + anchor.w / 2 + 16 + (i % columns) * 19,
        y: anchor.y + (Math.floor(i / columns) - (rows - 1) / 2) * 18,
        w: 13, h: 13,
      }));
    }

    for (const n of nodes) {
      if (n.offset) { n.x += n.offset.x; n.y += n.offset.y; }
    }
    graph.hasTasks = tasks.length > 0;
  }

  const fileIcon = '<path d="M-5 -7h6l4 4v10H-5z M1 -7v4h4" fill="none" stroke="currentColor" stroke-linejoin="round"/>';
  const folderIcon = '<path d="M-7 -5h5l2 2h7v8H-7z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>';
  function clipped(value, length) {
    const s = String(value);
    return escapeHtml(s.length > length ? s.slice(0, length - 1) + "…" : s);
  }

  function graphNode(n) {
    const left = -n.w / 2;
    let inner, color;
    if (n.kind === "decision") {
      color = n.data.active ? "var(--decision)" : "var(--superseded)";
      inner = '<path class="diamond" d="M0 -6.5 6.5 0 0 6.5 -6.5 0Z"/>';
    } else {
      const r = n.kind === "agent" ? 12 : 5;
      let content;
      if (n.kind === "file" || n.kind === "symbol") {
        color = n.data.claim ? agentColor(n.data.claim.agent) : "var(--muted)";
        content = `<g transform="translate(${left+13} 0) scale(.75)">${fileIcon}</g><text x="${left+25}">${clipped(n.label, n.kind === "symbol" ? 24 : 16)}</text>`;
      } else if (n.kind === "agent") {
        color = agentColor(n.label);
        content = `<circle cx="${left+13}" r="3.5" fill="currentColor"/><text x="${left+24}">${clipped(n.label, 11)}</text>`;
      } else if (n.kind === "task") {
        color = ({ done: "var(--success)", in_progress: "var(--codex)", blocked: "var(--warning)" })[n.data.status] || "var(--muted)";
        content = `<circle cx="${left+12}" cy="-7" r="3" fill="currentColor"/><text x="${left+22}" y="-7">${clipped(n.label, 12)}</text>
          <text class="node-task-title" x="${left+9}" y="8">${clipped(n.data.title, 24)}</text>
          <text class="task-state" y="-7" x="${-left-9}" text-anchor="end">${escapeHtml(n.data.status.replace("_", " "))}</text>`;
      } else {
        color = "var(--muted)";
        content = `<text text-anchor="middle">${clipped(n.label, 23)}</text>`;
      }
      inner = `<rect class="node-body" x="${left}" y="${-n.h/2}" width="${n.w}" height="${n.h}" rx="${r}"/>${content}`;
    }
    const tooltip = [n.kind, n.kind === "file" ? n.data.path : n.label, n.sublabel].filter(Boolean).join(" · ");
    return `<g class="graph-node n-${n.kind}${n.kind === "decision" && !n.data.active ? " superseded" : ""}" role="button" tabindex="0"
      aria-label="${escapeHtml(tooltip)}" data-node="${escapeHtml(n.id)}" transform="translate(${n.x} ${n.y})" style="color:${color}"><title>${escapeHtml(tooltip)}</title>${inner}</g>`;
  }

  function graphEdge(e) {
    let s = graph.nodes.get(e.source), t = graph.nodes.get(e.target);
    if (!s || !t) return "";
    let x1 = s.x, x2 = t.x, y1 = s.y, y2 = t.y, path;
    let labelX = (x1 + x2) / 2, labelY = (y1 + y2) / 2 - 5;
    if (e.type === "DEPENDS_ON") {
      // Render the prerequisite first, with the arrow pointing to dependent work.
      [s,t] = [t,s];
      x1 = s.x + s.w/2; x2 = t.x - t.w/2; y1 = s.y; y2 = t.y;
      if (x2 - x1 > COLUMN_PITCH) {
        // Bypass intermediate columns through the gap below the task row.
        const rail = Math.max(y1, y2) + 26;
        path = `M${x1} ${y1} h9 q5 0 5 5 V${rail-5} q0 5 5 5 H${x2-19} q5 0 5 -5 V${y2+5} q0 -5 5 -5 H${x2}`;
      } else {
        const mid = (x1+x2)/2;
        path = `M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`;
      }
    } else if (e.type === "CLAIMS") {
      const elbow = t.x - t.w/2 - 8;
      if (Math.abs(t.x - s.x) > 150) {
        // Use the channel above the docks for claims in a neighboring directory.
        const rail = s.y - s.h/2 - 9;
        path = `M${s.x} ${s.y} V${rail} H${elbow} V${t.y} H${t.x-t.w/2}`;
      } else {
        path = `M${s.x} ${s.y} Q${elbow} ${s.y} ${elbow} ${s.y-21} V${t.y} H${t.x-t.w/2}`;
      }
    } else if (t.kind === "interface") {
      const exit = s.x + s.w / 2 + 14;
      const rail = t.y - t.h / 2 - (e.conflict ? 18 : 9);
      path = `M${s.x + s.w/2} ${s.y} H${exit} V${rail} H${t.x} V${t.y-t.h/2}`;
      labelX = (exit + t.x) / 2;
      labelY = rail - 4;
    } else {
      path = `M${x1} ${y1} L${x2} ${y2}`;
    }
    const primary = (e.type === "ASSIGNED_TO" && t.anchor === s.id) || e.type === "DEPENDS_ON" || e.type === "CLAIMS" || e.type === "REQUIRES" || e.type === "PROVIDES" || (e.type === "ABOUT" && s.anchor === t.id);
    const label = escapeHtml(e.label || e.type);
    return `<g data-edge="${escapeHtml(e.id)}" class="graph-edge ${primary ? "primary" : "secondary"} ${e.conflict ? "contract-conflict" : ""}">
      <title>${escapeHtml(e.type)} · ${escapeHtml(e.source)} → ${escapeHtml(e.target)}</title>
      <path class="wire" d="${path}" ${e.dashed && e.type !== "DEPENDS_ON" ? 'stroke-dasharray="5 4"' : ""} ${e.type === "DEPENDS_ON" ? 'marker-end="url(#arrow)"' : ""}/>
      <text class="edge-label" text-anchor="middle" x="${labelX}" y="${labelY}">${label}</text></g>`;
  }

  function renderGraph() {
    const clusters = [...graph.clusters.values()].map(c => `<g class="file-cluster">
      <rect x="${c.x}" y="${c.y}" width="${c.w}" height="${c.h}" rx="9"/>
      <g transform="translate(${c.x+18} ${c.y+18})">${folderIcon}</g>
      <text x="${c.x+32}" y="${c.y+22}"><title>${escapeHtml(c.dir)}</title>${clipped(c.dir, 21)}</text>
      <text class="cluster-count" x="${c.x+c.w-12}" y="${c.y+22}" text-anchor="end">${c.members.length}</text></g>`).join("");
    const heading = !graph.hasTasks ? "" : `<text class="band-title" x="0" y="23">TASK DEPENDENCIES</text><path class="band-rule" d="M152 19H${Math.max(195,...[...graph.nodes.values()].map(n => n.x+n.w/2))}"/>`;
    state.activeConflicts = state.activeConflicts.filter(c => c.until > performance.now());
    const alerts = state.activeConflicts.map(c => {
      const a = graph.nodes.get("agent:" + c.agent), f = graph.nodes.get("file:" + c.path);
      return a && f ? `<path class="claim-conflict" d="M${a.x} ${a.y} Q${a.x} ${f.y-20} ${f.x} ${f.y}"><title>Claim conflict · ${escapeHtml(c.path)}</title></path>` : "";
    }).join("");
    const html = clusters + heading + graph.edges.map(graphEdge).join("") + alerts + [...graph.nodes.values()].map(graphNode).join("");
    if (html !== graph.markup) {
      graph.markup = html;
      graph.scene.innerHTML = html;
    }
    paintFocus();
    if (!graph.camera && graph.nodes.size) fitGraphToView();
    document.getElementById("graph-empty").hidden = Boolean(graph.nodes.size);
  }

  function paintFocus() {
    const selected = state.selectedNodeId;
    const focus = new Set(state.queryFocus || []);
    if (selected) focus.add(selected);
    const litEdges = new Set();
    for (const e of graph.edges) {
      const incident = e.source === selected || e.target === selected || e.id === state.selectedContractEdgeId;
      if (incident) { focus.add(e.source); focus.add(e.target); }
      if (incident || e.onPath || (!state.codePath && state.queryFocus?.has(e.source) && state.queryFocus.has(e.target))) litEdges.add(e.id);
    }
    for (const g of graph.scene.querySelectorAll("[data-node]")) {
      const id = g.dataset.node;
      g.classList.toggle("dimmed", focus.size > 0 && !focus.has(id));
      g.classList.toggle("selected", id === selected);
      g.classList.toggle("impact-origin", focus.has(id) && !selected && id === state.impactOrigin);
      g.classList.toggle("focused", focus.has(id));
    }
    for (const g of graph.scene.querySelectorAll("[data-edge]")) {
      g.classList.toggle("focused", litEdges.has(g.dataset.edge));
      g.classList.toggle("dimmed", focus.size > 0 && !litEdges.has(g.dataset.edge));
    }
    elCanvas.classList.toggle("with-labels", state.showEdgeLabels);
  }

  function setCamera(box) {
    graph.camera = box;
    elCanvas.setAttribute("viewBox", [box.x, box.y, box.width, box.height].join(" "));
  }
  function fitGraphToView() {
    if (!graph.nodes.size) return;
    graph.fitOnShow = !elCanvas.clientWidth;
    if (graph.fitOnShow) return;
    const b = graph.scene.getBBox();
    setCamera({ x: b.x-22, y: b.y-20, width: b.width+44, height: b.height+40 });
  }

  function activateGraph(target) {
    const id = target.closest("[data-node]")?.dataset.node;
    const edgeId = target.closest("[data-edge]")?.dataset.edge;
    if (id) selectNode(graph.nodes.get(id));
    else if (edgeId) {
      const edge = graph.edges.find(e => e.id === edgeId);
      if (["REQUIRES","PROVIDES"].includes(edge.type)) selectContractEdge(edge);
    } else {
      closeInspector();
      highlightPath(null);
    }
  }
  elCanvas.addEventListener("keydown", ev => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); activateGraph(ev.target); }
  });
  let drag = null;
  elCanvas.addEventListener("pointerdown", ev => {
    if (!graph.camera || ev.button !== 0) return;
    drag = { x: ev.clientX, y: ev.clientY, target: ev.target, camera: graph.camera,
      node: graph.nodes.get(ev.target.closest("[data-node]")?.dataset.node) };
    elCanvas.setPointerCapture(ev.pointerId);
  });
  elCanvas.addEventListener("pointermove", ev => {
    if (!drag || (!drag.moved && Math.hypot(ev.clientX-drag.x, ev.clientY-drag.y) < 4)) return;
    drag.moved = true;
    const scale = elCanvas.getScreenCTM().a;
    const dx = (ev.clientX-drag.x)/scale, dy = (ev.clientY-drag.y)/scale;
    if (drag.node) {
      const n = drag.node;
      n.offset ||= { x: 0, y: 0 };
      drag.original ||= { ...n.offset };
      n.offset = { x: drag.original.x + dx, y: drag.original.y + dy };
      layoutGraph();
      renderGraph();
    } else setCamera({ ...drag.camera, x: drag.camera.x-dx, y: drag.camera.y-dy });
  });
  elCanvas.addEventListener("pointerup", () => {
    if (drag && !drag.moved) activateGraph(drag.target);
    drag = null;
  });
  elCanvas.addEventListener("pointercancel", () => { drag = null; });
  elCanvas.addEventListener("wheel", ev => {
    ev.preventDefault();
    const b = graph.camera;
    if (!b) return;
    const p = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(elCanvas.getScreenCTM().inverse());
    const f = ev.deltaY < 0 ? .9 : 1/.9;
    if (b.width*f < 100 || b.width*f > 200000) return;
    setCamera({ x: p.x+(b.x-p.x)*f, y: p.y+(b.y-p.y)*f, width: b.width*f, height: b.height*f });
  }, { passive: false });

  function selectNode(node) {
    state.selectedContractEdgeId = null;
    ++state.searchSequence;
    state.queryFocus = null;
    // Keep query-only symbols inspectable until the user clears the selection.
    if (state.codePath) state.queryNodes = state.codePath.nodes;
    state.codePath = null;
    for (const edge of graph.edges) edge.onPath = false;
    state.selectedNodeId = node.id;
    paintFocus();
    let body = "";
    if (node.kind === "agent") {
      const tasks = (node.data.open_tasks || []).join(", ") || "none";
      const claims = (node.data.active_claims || []).join(", ") || "none";
      body = `<p><strong>Open tasks:</strong> <code>${escapeHtml(tasks)}</code></p><p><strong>Claimed files:</strong> <code>${escapeHtml(claims)}</code></p>`;
    } else if (node.kind === "task") {
      const deps = (node.data.depends_on || []).join(", ") || "none";
      const touches = (node.data.touches || []).join(", ") || "none";
      body = `
        <p>${escapeHtml(node.data.title)}</p>
        <p><strong>Status:</strong> <span class="status-pill status-${escapeHtml(node.data.status)}">${escapeHtml(node.data.status)}</span> · <strong>Owner:</strong> ${escapeHtml(node.data.assigned_to || "unassigned")}</p>
        <p><strong>Depends on:</strong> <code>${escapeHtml(deps)}</code></p>
        <p><strong>Touches:</strong> <code>${escapeHtml(touches)}</code></p>
      `;
    } else if (node.kind === "file") {
      const c = node.data.claim;
      body = `
        <p><code>${escapeHtml(node.data.path)}</code></p>
        <p>${c ? `Claimed by <strong>${escapeHtml(c.agent)}</strong> (task ${escapeHtml(c.task_id || "n/a")}, expires in ${escapeHtml(formatRemaining(c.expires_at))})` : "Currently unclaimed"}</p>
      `;
      // Automatically run why(path) in the right panel when clicking a file node!
      runSearch(node.data.path, "why", true);
    } else if (node.kind === "symbol") {
      body = `<code>${escapeHtml(node.data.id)}</code>`;
    } else if (node.kind === "interface") {
      body = node.data.declarations.map((d) => `
        <p><strong>${escapeHtml(d.kind)}</strong> ${escapeHtml(d.task_id)} (${escapeHtml(d.agent)})<br/>
        <code>${escapeHtml(d.fields.join(", ") || "No fields declared")}</code></p>`).join("");
    } else if (node.kind === "decision") {
      const d = node.data;
      const badge = d.active
        ? `<span class="badge-active">ACTIVE</span>`
        : `<span class="badge-superseded">SUPERSEDED by ${escapeHtml((d.superseded_by || []).join(", "))}</span>`;
      body = `
        <p>${badge} by <strong>${escapeHtml(d.agent)}</strong></p>
        <p><strong>${escapeHtml(d.summary)}</strong></p>
        <p>${escapeHtml(d.rationale)}</p>
        <p><strong>About:</strong> <code>${escapeHtml((d.about_paths || []).join(", ") || "none")}</code></p>
      `;
    }

    showInspector(`${node.kind.toUpperCase()}: ${node.label}`, body);
  }

  function selectContractEdge(edge) {
    state.selectedNodeId = null;
    state.selectedContractEdgeId = edge.id;
    paintFocus();
    const name = graph.nodes.get(edge.target).label;
    const c = edge.conflict;
    if (c) {
      const providers = c.provider_tasks.map((task, i) => `${task} (${c.provider_agents[i]})`);
      showInspector(`Contract conflict · ${name}`, `
        <p><strong>Consumer</strong> ${escapeHtml(c.consumer_task)} (${escapeHtml(c.consumer_agent)})</p>
        <p><strong>Providers</strong> ${escapeHtml(providers.join(", ") || "None declared")}</p>
        <p><strong>Missing fields</strong> <code>${escapeHtml(c.missing.join(", ") || "None")}</code></p>
      `);
    } else {
      const d = edge.data;
      showInspector(name, `
        <p>${escapeHtml(d.task_id)} (${escapeHtml(d.agent)})</p>
        <p><strong>${escapeHtml(d.kind)}</strong> <code>${escapeHtml(d.fields.join(", ") || "No fields declared")}</code></p>
      `);
    }
  }

  function closeInspector() {
    state.selectedNodeId = null;
    state.selectedContractEdgeId = null;
    state.queryFocus = null;
    paintFocus();
    elNodeInspector.classList.add("hidden");
  }

  function showInspector(title, body) {
    elNodeInspector.innerHTML = `
      <div class="inspector-head">
        <span class="inspector-title">${escapeHtml(title)}</span>
        <button type="button" class="inspector-close" id="btn-close-inspector" title="Close">&times;</button>
      </div>
      <div class="inspector-body">${body}</div>
    `;
    elNodeInspector.classList.remove("hidden");
    const closeBtn = document.getElementById("btn-close-inspector");
    if (closeBtn) {
      closeBtn.addEventListener("click", closeInspector);
    }
  }

  function showGraphBanner(kind, message, durationMs) {
    elGraphBanner.textContent = message;
    elGraphBanner.className = `graph-banner ${kind}`;
    if (state.bannerTimeout) clearTimeout(state.bannerTimeout);
    state.bannerTimeout = setTimeout(() => {
      elGraphBanner.classList.add("hidden");
    }, durationMs || 4500);
  }

  const boardView = document.getElementById("board-view");
  const graphView = document.getElementById("graph-view");
  const timeline = document.getElementById("timeline");
  const feedPanel = document.querySelector(".feed-section");

  function setView(view, updateUrl = false) {
    const board = view === "board";
    state.view = board ? "board" : "graph";
    graphView.hidden = timeline.hidden = board;
    const feedParent = board ? boardView.parentElement : document.querySelector(".panel-right");
    if (feedPanel.parentElement !== feedParent) feedParent.append(feedPanel);
    boardView.hidden = !board;
    document.getElementById("view-heading").textContent = board ? "Task board" : "Coordination graph";
    document.querySelectorAll("[data-view]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === state.view)));
    if (updateUrl) {
      const url = new URL(location.href);
      if (board) url.searchParams.set("view", "board");
      else url.searchParams.delete("view");
      if (url.href !== location.href) history.pushState(null, "", url);
    }
    document.title = (board ? "Task board" : "Coordination graph") + " · AgentBoard";
    if (!board && (!graph.camera || graph.fitOnShow)) fitGraphToView();
    if (!board && state.snapshot) renderTimeline();
  }

  function taskReclaims(events) {
    const owners = new Map();
    for (const ev of events) {
      const d = ev.details || {};
      if (ev.kind === "reclaim") {
        for (const id of d.task_ids || []) owners.set(id, d.previous_owner || ev.agent);
      }
      if (d.task_id && d.reclaimed_from) owners.set(d.task_id, d.reclaimed_from);
    }
    return owners;
  }

  function boardCard(task, snap, reclaims) {
    const claims = snap.claims.filter(c => c.task_id === task.id);
    const commits = snap.commits.filter(c => c.task_id === task.id);
    const blocked = task.status === "blocked" || (task.status === "todo" && (task.depends_on || []).some(
      id => snap.tasks.some(t => t.id === id && t.status !== "done")));
    const conflict = (snap.contract_conflicts || []).some(c => c.consumer_task === task.id || c.provider_tasks?.includes(task.id));
    const reclaimed = task.reclaimed_from || reclaims.get(task.id);
    const owner = escapeHtml(task.assigned_to || "Unassigned");
    const badges = [blocked && "Blocked", conflict && "Contract conflict", reclaimed && `Reclaimed from ${reclaimed}`]
      .filter(Boolean).map(b => `<span class="board-badge ${b === "Contract conflict" ? "conflict" : ""}">${escapeHtml(b)}</span>`).join("");
    const files = claims.length ? claims.map(c => c.path) : task.touches || [];
    const fileChips = files.map(p => `<button class="file-tag" data-why-path="${escapeHtml(p)}">${escapeHtml(p)}</button>`).join("");
    return `<article class="board-card" data-task="${escapeHtml(task.id)}">
      <div class="board-card-head"><span class="task-id">${escapeHtml(task.id)}</span><span class="owner-chip" style="--owner:${agentColor(task.assigned_to)}"><i></i>${owner}</span></div>
      <h3>${escapeHtml(task.title)}</h3>
      ${badges ? `<div class="board-tags">${badges}</div>` : ""}
      ${files.length ? `<div class="board-meta-label">${claims.length ? "Claimed files" : "Touches"}</div><div class="board-tags">${fileChips}</div>` : ""}
      ${commits.length ? `<div class="board-commits"><span class="board-meta-label">Commits</span>${commits.map(c =>
        `<details class="board-commit"><summary class="sha" title="${escapeHtml(c.message)}">${escapeHtml(c.sha.slice(0,7))}</summary>
          <div><code>${escapeHtml(c.sha)}</code><p>${escapeHtml(c.message)}</p>
          <span>${escapeHtml((c.files || []).join(" · "))}</span></div></details>`).join("")}</div>` : ""}
    </article>`;
  }

  function renderBoard() {
    const snap = state.snapshot;
    if (!snap) return;
    const reclaims = taskReclaims(state.events);
    const columns = [["ready","Ready"], ["in_progress","In progress"], ["done","Done"]];
    const html = columns.map(([key, heading]) => {
      const tasks = snap.tasks.filter(t => key === "ready" ? !["done","in_progress"].includes(t.status) : t.status === key);
      tasks.sort((a, b) => Number(Boolean(b.reclaimed_from || reclaims.get(b.id))) - Number(Boolean(a.reclaimed_from || reclaims.get(a.id))));
      return `<section class="board-column" data-status="${key}"><h2><i></i>${heading}<span>${tasks.length}</span></h2>
        <div class="board-list">${tasks.map(t => boardCard(t, snap, reclaims)).join("") || '<p class="empty-state">No tasks</p>'}</div></section>`;
    }).join("");
    if (state.boardMarkup !== html) {
      const scrolls = [...boardView.querySelectorAll(".board-list")].map(list => list.scrollTop);
      boardView.innerHTML = html;
      boardView.querySelectorAll(".board-list").forEach((list, i) => { list.scrollTop = scrolls[i] || 0; });
      state.boardMarkup = html;
    }
  }

  function gapDuration(ms) {
    const minutes = Math.floor(ms / 60000);
    const hours = Math.floor(minutes / 60);
    return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
  }

  // Give each idle interval a labeled gutter, then distribute the remaining
  // pixels by elapsed time within each active interval. Include Now so open
  // tasks and the trailing idle period use the same scale as historical events.
  function timelineScale(times, clock) {
    const sessions = [];
    let first = 0;
    for (let i = 1; i <= times.length; i++) {
      const gap = times[i] - times[i - 1];
      if (i < times.length && gap <= 2 * 60 * 1000) continue;
      const end = i - 1;
      const label = i < times.length ? "// " + gapDuration(gap) : "";
      sessions.push({ first, end, elapsed: times[end] - times[first],
        minimum: first === end ? 26 : 86, label, gutter: label ? label.length * 6 + 14 : 0 });
      first = i;
    }
    const minimum = sessions.reduce((sum, s) => sum + s.minimum + s.gutter, 0);
    const duration = sessions.reduce((sum, s) => sum + s.elapsed, 0);
    document.getElementById("timeline-lanes").style.setProperty("--clock-min", minimum + "px");
    const width = clock.clientWidth;
    const free = Math.max(0, width - minimum);
    const positions = [];
    const bands = [];
    const ticks = [];
    let x = 0;
    for (const s of sessions) {
      const size = s.minimum + free * (duration ? s.elapsed / duration : 1 / sessions.length);
      for (let i = s.first; i <= s.end; i++) {
        const fraction = s.elapsed ? (times[i] - times[s.first]) / s.elapsed : 0;
        positions[i] = x + 6 + fraction * (size - 12);
      }
      if (size >= 86 && s.first < times.length - 1) {
        ticks.push(`<span style="left:${x}px">${formatTime(new Date(times[s.first]).toISOString())}</span>`);
      }
      if (size >= 175 && s.label) {
        ticks.push(`<span class="end-tick" style="left:${x + size}px">${formatTime(new Date(times[s.end]).toISOString())}</span>`);
      }
      x += size;
      if (s.label) {
        const style = `left:${x}px;width:${s.gutter}px`;
        bands.push(`<i class="idle-band" style="${style}" aria-hidden="true"></i>`);
        ticks.push(`<span class="axis-break" style="${style}" title="Idle interval">${s.label}</span>`);
        x += s.gutter;
      }
    }
    positions[times.length - 1] = width;
    clock.innerHTML = ticks.join("") + '<b>Now</b>';
    return { positions, width, bands: bands.join("") };
  }

  function renderTimeline() {
    if (timeline.hidden) return;
    const clock = document.getElementById("timeline-clock");
    const el = document.getElementById("timeline-rows");
    const events = state.events.filter(ev => Number.isFinite(Date.parse(ev.ts)))
      .sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts) || a.seq - b.seq);
    clock.parentElement.hidden = !events.length;
    if (!events.length) {
      el.innerHTML = '<p class="empty-state">No agent activity yet.</p>';
      state.timelineMarkup = null;
      return;
    }
    const times = events.map(ev => Date.parse(ev.ts));
    const now = Math.max(Date.parse(state.snapshot?.generated_at) || Date.now(), times.at(-1));
    const { positions, width, bands } = timelineScale([...times, now], clock);
    const lanes = new Map((state.snapshot?.agents || []).map(a => [a.name, []]));
    const open = new Map();
    const count = events.length;
    function lane(agent) {
      if (!lanes.has(agent)) lanes.set(agent, []);
      return lanes.get(agent);
    }
    function finish(id, index, ev) {
      const span = open.get(id);
      if (span) {
        span.end = index;
        span.title += " → " + formatTime(ev.ts) + " · " + ev.summary;
        open.delete(id);
      }
    }
    function begin(id, agent, index, ev) {
      if (!id || !agent || open.get(id)?.agent === agent) return;
      finish(id, index, ev);
      const span = { kind: "span", id, agent, start: index, end: count, title: formatTime(ev.ts) + " · " + ev.summary };
      open.set(id, span);
      lane(agent).push(span);
    }
    events.forEach((ev, i) => {
      const d = ev.details || {};
      if (ev.kind === "claim" || ev.kind === "take_next" || (ev.kind === "task" && d.action === "take")) {
        begin(d.task_id, ev.agent, i, ev);
      } else if (ev.kind === "handoff") {
        for (const id of d.tasks || []) begin(id, d.to_agent, i, ev);
      } else if (ev.kind === "reclaim") {
        for (const id of d.task_ids || []) finish(id, i, ev);
      } else if (["complete","done"].includes(d.action) || (ev.kind === "release" && /on completing/i.test(ev.summary))) {
        finish(d.task_id, i, ev);
      } else if (ev.kind === "decision" || ev.kind === "commit") {
        lane(ev.agent || "Unattributed").push({ kind: ev.kind, start: i, title: formatTime(ev.ts) + " · " + ev.summary });
      }
    });
    for (const span of open.values()) {
      const task = state.snapshot?.tasks.find(t => t.id === span.id);
      if (task?.status === "done") {
        // Some completions (e.g. no claims to release) emit no closing event.
        span.end = span.start;
        span.title += " · Completed; end time unavailable";
      }
    }
    const rows = [...lanes].map(([agent, marks]) => {
      // Keep coincident events independently hoverable, including millisecond
      // bursts. Their vertical offsets never change the timestamp on the x-axis.
      const markerRows = [];
      const pins = marks.filter(m => m.kind !== "span").map(m => {
        const left = positions[m.start];
        let row = markerRows.findIndex(x => left >= x + 14);
        if (row < 0) row = markerRows.length;
        markerRows[row] = left;
        const title = escapeHtml(m.title);
        return `<i class="time-mark ${m.kind}" style="left:${left}px;top:${3 + row*14}px" title="${title}" aria-label="${title}" tabindex="0"></i>`;
      }).join("");
      const tracks = [];
      const markerHeight = markerRows.length * 14;
      const items = marks.filter(m => m.kind === "span").map(m => {
        const title = escapeHtml(m.title);
        const minWidth = Math.min(width, Math.max(36, m.id.length * 6 + 14));
        const left = Math.min(positions[m.start], width - minWidth);
        const right = Math.max(left + minWidth, positions[m.end]);
        let track = tracks.findIndex(end => end <= left);
        if (track < 0) track = tracks.length;
        tracks[track] = right;
        return `<span class="task-span" tabindex="0" title="${title}" style="left:${left}px;width:${right-left-1}px;top:${markerHeight+track*16+3}px">${escapeHtml(m.id)}</span>`;
      }).join("");
      return `<div class="timeline-row" style="--lane:${agentColor(agent)}"><span class="lane-name"><i></i>${escapeHtml(agent)}</span>
        <div class="lane-track" style="height:${markerHeight+Math.max(1,tracks.length)*16+6}px">${bands}${pins}${items}</div></div>`;
    }).join("");
    if (state.timelineMarkup !== rows) { el.innerHTML = rows; state.timelineMarkup = rows; }
  }

  function renderSuggestions(snap, recentDecisions) {
    const changes = new Map();
    const dependents = new Map();
    for (const commit of snap.commits || []) {
      for (const path of new Set(commit.files)) changes.set(path, (changes.get(path) || 0) + 1);
    }
    for (const { source, target } of snap.imports || []) {
      if (!dependents.has(target)) dependents.set(target, new Set());
      dependents.get(target).add(source);
    }
    const paths = [...new Set([...changes.keys(), ...dependents.keys()])];
    paths.sort((a, b) => (changes.get(b) || 0) - (changes.get(a) || 0)
      || (dependents.get(b)?.size || 0) - (dependents.get(a)?.size || 0) || a.localeCompare(b));
    const topics = [...new Set(recentDecisions.map(d => d.summary?.trim()).filter(Boolean))];
    const chip = (query, mode) => {
      const value = escapeHtml(query);
      return `<button type="button" class="chip" data-query="${value}" data-search="${mode}" title="${value}"><span>${value}</span></button>`;
    };
    const html = paths.slice(0, 2).map(path => chip(path, "why"))
      .concat(topics.slice(0, 2).map(topic => chip(topic, "recall"))).join("");
    if (state.chipMarkup !== html) {
      elQuickChips.innerHTML = html;
      state.chipMarkup = html;
    }
  }

  // ---- Render Header & Left Agents Panel ----
  function renderSnapshotUI(snap) {
    if (snap.store && snap.store.label) {
      elStoreLabel.textContent = snap.store.path;
      elStoreLabel.title = snap.store.label;
      const repo = snap.store.repo;
      const workspace = document.getElementById("workspace-name");
      workspace.textContent = repo?.split(/[\\/]/).filter(Boolean).pop() || repo || "";
      workspace.parentElement.hidden = !repo;
    }

    const agents = snap.agents || [];
    const tasks = snap.tasks || [];
    const claims = snap.claims || [];
    const decisions = snap.decisions || [];
    const commits = snap.commits || [];

    elStatAgents.textContent = String(agents.length);
    elStatTasks.textContent = String(tasks.length);
    elStatClaims.textContent = String(claims.length);
    elStatDecisions.textContent = String(decisions.length);
    elStatCommits.textContent = String(commits.length);
    elStatEvents.textContent = String(
      typeof snap.event_count === "number" ? snap.event_count : state.events.length
    );

    const activeAgentCount = agents.filter(
      (a) => !a.stale && (a.open_tasks.length > 0 || a.active_claims.length > 0)
    ).length;
    elAgentsMeta.textContent = `${activeAgentCount}/${agents.length} active`;

    const tasksById = new Map(tasks.map((t) => [t.id, t]));
    const claimsByAgent = new Map();
    for (const c of claims) {
      if (!claimsByAgent.has(c.agent)) claimsByAgent.set(c.agent, []);
      claimsByAgent.get(c.agent).push(c);
    }

    const nowMs = performance.now();
    const conflictAgents = new Set(
      state.activeConflicts.filter((c) => c.until > nowMs).map((c) => c.agent)
    );

    const cardsHtml = agents
      .map((a) => {
        const color = agentColor(a.name);
        const openTaskObjs = (a.open_tasks || [])
          .map((tid) => tasksById.get(tid))
          .filter(Boolean);
        const agentClaims = claimsByAgent.get(a.name) || [];
        const isConflict = conflictAgents.has(a.name);

        const tasksMarkup = openTaskObjs.length
          ? `<div class="task-mini-list">${openTaskObjs
              .map(
                (t) => `
                  <button class="task-mini" data-focus-node="task:${escapeHtml(t.id)}">
                    <span class="task-id">${escapeHtml(t.id)}</span>
                    <span class="task-title">${escapeHtml(t.title)}</span>
                    <span class="status-pill status-${escapeHtml(t.status)}">${escapeHtml(t.status.replace("_", " "))}</span>
                  </button>
                `
              )
              .join("")}</div>`
          : `<div class="muted-line">No open tasks</div>`;

        const claimsMarkup = agentClaims.length
          ? `<div class="claim-chip-list">${agentClaims
              .map(
                (c) => `
                  <button type="button" class="claim-chip" data-why-path="${escapeHtml(c.path)}" title="Click to inspect why(${escapeHtml(c.path)})">
                    <span class="claim-path">${escapeHtml(c.path)}</span>
                    <span class="claim-ttl">${escapeHtml(formatRemaining(c.expires_at))}</span>
                  </button>
                `
              )
              .join("")}</div>`
          : `<div class="muted-line">No active file claims</div>`;

        return `
          <article class="agent-card ${isConflict ? "conflict-flash" : ""}" style="--agent-color: ${color}">
            <div class="agent-head">
              <div class="agent-identity">
                <span class="agent-avatar">${escapeHtml(a.name.slice(0, 1))}</span>
                <span class="agent-name" title="Last seen: ${escapeHtml(a.last_seen || "unknown")}">${escapeHtml(a.name)}</span>
                ${a.stale ? '<span class="status-pill status-stale">stale</span>' : ""}
              </div>
              <span class="agent-counts">${agentClaims.length} claim${agentClaims.length === 1 ? "" : "s"}</span>
            </div>
            <div class="card-section-label">Current Tasks</div>
            ${tasksMarkup}
            <div class="card-section-label">Claimed Files</div>
            ${claimsMarkup}
          </article>
        `;
      })
      .join("");

    // Also show unassigned tasks below agent cards so alternatives are visible at a glance
    const unassigned = tasks.filter((t) => !t.assigned_to && t.status !== "done");
    const backlogMarkup = unassigned.length
      ? `
        <div class="backlog-box">
          <div class="backlog-title">Unassigned Tasks (${unassigned.length})</div>
          <div class="task-mini-list">
            ${unassigned
              .map(
                (t) => `
                  <button class="task-mini" data-focus-node="task:${escapeHtml(t.id)}">
                    <span class="task-id">${escapeHtml(t.id)}</span>
                    <span class="task-title">${escapeHtml(t.title)}</span>
                    <span class="status-pill status-${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
                  </button>
                `
              )
              .join("")}
          </div>
        </div>
      `
      : "";

    elAgentsContainer.innerHTML =
      cardsHtml + backlogMarkup || `<div class="empty-state">No agents registered yet.</div>`;

    elAgentsContainer.querySelectorAll("[data-why-path]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const path = btn.getAttribute("data-why-path");
        if (path) {

          const node = graph.nodes.get(`file:${path}`);
          if (node) {
            pulseNode(node.id, "var(--accent)", 2000);
            selectNode(node);
          }
        }
      });
    });

    elAgentsContainer.querySelectorAll("[data-focus-node]").forEach((el) => {
      el.addEventListener("click", () => {
        const nid = el.getAttribute("data-focus-node");
        const node = nid ? graph.nodes.get(nid) : null;
        if (node) {
          pulseNode(node.id, "var(--accent)", 2000);
          if (state.view === "board") setView("graph", true);
          selectNode(node);
        }
      });
    });
  }

  // ---- Activity Feed Rendering & Live Event Effects ----
  const FEED_KIND_COLORS = {
    claim: "var(--success)",
    conflict: "var(--danger)",
    contract: "var(--accent)",
    release: "var(--muted)",
    reclaim: "var(--warning)",
    decision: "var(--decision)",
    handoff: "var(--accent)",
    commit: "var(--codex)",
    task: "var(--warning)",
  };

  function pulseNode(nodeId, color, durationMs = 2000) {
    if (!nodeId) return;
    const el = graph.scene.querySelector(`[data-node="${CSS.escape(nodeId)}"]`);
    el?.animate([{ filter: `drop-shadow(0 0 6px ${color})` }, { filter: "none" }], durationMs);
  }

  function renderEventsFeed() {
    const pollLabel = IS_DEMO_MODE ? "0.5s poll" : "1s poll";
    if (!state.events.length) {
      elFeedList.innerHTML = `<div class="empty-state small">No activity events yet.</div>`;
      elFeedMeta.textContent = `0 events · ${pollLabel}`;
      return;
    }

    elFeedMeta.textContent = `${state.events.length} events · ${pollLabel}`;
    // Show newest at top
    const ordered = state.events.slice().reverse().slice(0, 80);
    elFeedList.innerHTML = ordered
      .map((ev) => {
        const kind = ev.kind || "event";
        const color = FEED_KIND_COLORS[kind] || "var(--muted)";
        const d = ev.details || {};
        let detailText = "";
        if (kind === "conflict" && Array.isArray(d.alternatives) && d.alternatives.length) {
          const alts = d.alternatives.map((a) => (typeof a === "string" ? a : a.id)).join(", ");
          detailText = `alternatives: ${alts}`;
        } else if (kind === "reclaim") {
          detailText = [`idle ${d.idle_seconds}s`, ...(d.task_ids || []), ...(d.paths || [])].join(" · ");
        } else if (kind === "handoff" && d.tasks && d.tasks.length) {
          detailText = `transferred tasks=[${d.tasks.join(", ")}] files=[${(d.paths || []).join(", ")}]`;
        } else if (kind === "decision" && d.about_paths && d.about_paths.length) {
          detailText = `about: ${d.about_paths.join(", ")}`;
        } else if (kind === "commit" && d.files && d.files.length) {
          detailText = `files: ${d.files.join(", ")}`;
        }

        const agentTag = ev.agent
          ? `<span class="agent-dot-tag"><span class="agent-dot" style="background:${agentColor(ev.agent)}"></span>${escapeHtml(ev.agent)}</span>`
          : "";

        return `
          <div class="feed-item kind-${escapeHtml(kind)}" style="--feed-color:${color}">
            <div class="feed-top">
              <div class="feed-left">
                <span class="kind-pill kind-${escapeHtml(kind)}">${escapeHtml(kind)}</span>
                ${agentTag}
              </div>
              <span class="feed-time" title="UTC: ${escapeHtml(ev.ts)}" data-utc="${escapeHtml(ev.ts)}">${escapeHtml(formatTime(ev.ts))}</span>
            </div>
            <div class="feed-summary">${escapeHtml(ev.summary)}</div>
            ${detailText ? `<div class="feed-detail">${escapeHtml(detailText)}</div>` : ""}
          </div>
        `;
      })
      .join("");
  }

  function triggerLiveEventVisuals(ev) {
    const now = performance.now();
    const d = ev.details || {};
    if (ev.kind === "conflict") {
      const paths = d.paths || [];
      for (const path of paths) {
        state.activeConflicts.push({
          agent: ev.agent,
          holder: d.holder,
          path,
          taskId: d.task_id,
          startedAt: now,
          until: now + 5500,
        });
        pulseNode(`file:${path}`, "var(--danger)", 3500);
      }
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "var(--danger)", 2000);
      if (d.holder) pulseNode(`agent:${d.holder}`, "var(--danger)", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "var(--danger)", 2000);
      renderGraph();
      setTimeout(renderGraph, 5500);
      showGraphBanner("conflict", `CONFLICT: ${ev.summary}`, 5500);
    } else if (ev.kind === "handoff") {
      if (d.from_agent) pulseNode(`agent:${d.from_agent}`, "var(--danger)", 2000);
      if (d.to_agent) pulseNode(`agent:${d.to_agent}`, "var(--accent)", 2000);
      for (const tid of d.tasks || []) {
        pulseNode(`task:${tid}`, "var(--accent)", 2000);
      }
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, "var(--accent)", 2000);
      }
      showGraphBanner("handoff", `HANDOFF: ${ev.summary}`, 4800);
    } else if (ev.kind === "decision") {
      if (d.decision_id) pulseNode(`decision:${d.decision_id}`, "var(--decision)", 2000);
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "var(--decision)", 2000);
      for (const path of d.about_paths || []) {
        pulseNode(`file:${path}`, "var(--antigravity)", 2000);
      }
      if (d.about_task) pulseNode(`task:${d.about_task}`, "var(--antigravity)", 2000);
      if (d.supersedes) pulseNode(`decision:${d.supersedes}`, "var(--danger)", 2000);
      showGraphBanner("decision", `DECISION: ${ev.summary}`, 4500);
    } else if (ev.kind === "claim") {
      const col = agentColor(ev.agent);
      if (ev.agent) pulseNode(`agent:${ev.agent}`, col, 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, col, 2000);
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, col, 2000);
      }
    } else if (ev.kind === "release") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "var(--muted)", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "var(--muted)", 2000);
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, "var(--muted)", 2000);
      }
    } else if (ev.kind === "task") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "var(--warning)", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "var(--warning)", 2000);
    } else if (ev.kind === "commit") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "var(--codex)", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "var(--codex)", 2000);
      for (const path of d.files || []) {
        pulseNode(`file:${path}`, "var(--codex)", 2000);
      }
    }
  }

  // ---- Why? & Semantic Recall Search ----
  function looksLikeFilePath(text) {
    const trimmed = text.trim();
    if (!trimmed) return false;
    if (state.snapshot && Array.isArray(state.snapshot.files)) {
      if (state.snapshot.files.includes(trimmed)) return true;
    }
    if (/\s/.test(trimmed)) return false;
    if (trimmed.includes("/")) return true;
    return /\.(py|ts|tsx|js|jsx|md|json|toml|yml|yaml|cypher|sql|css|html|go|rs|sh)$/i.test(trimmed);
  }

  async function runSearch(rawQuery, forcedMode, keepInspector = false) {
    const q = (rawQuery != null ? rawQuery : elSearchInput.value).trim();
    if (!q) return;
    elSearchInput.value = q;
    state.showRecent = false;

    const mode = forcedMode || state.searchMode;
    const useWhy = mode === "why" || (mode === "auto" && looksLikeFilePath(q));

    const sequence = ++state.searchSequence;
    if (!keepInspector) closeInspector();
    highlightPath(null);
    elSearchResults.textContent = "Searching…";

    try {
      let url, render;
      if (mode === "path") {
        url = "/api/path?" + new URLSearchParams({ source: q, target: elPathTarget.value.trim() });
        render = renderPaths;
      } else if (mode === "impact") {
        url = `/api/impact?target=${encodeURIComponent(q)}`;
        render = renderImpact;
      } else if (useWhy) {
        url = `/api/why?path=${encodeURIComponent(q)}`;
        render = renderWhyResults;
      } else {
        url = `/api/recall?q=${encodeURIComponent(q)}&k=5`;
        render = renderRecallResults;
      }
      const res = await fetch(url);
      const data = await res.json();
      if (sequence !== state.searchSequence) return;
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      render(data);
    } catch (err) {
      if (sequence === state.searchSequence) elSearchResults.textContent = `Error: ${err.message}`;
    }
  }

  function highlightPath(route) {
    state.codePath = route;
    state.queryNodes = null;
    state.impactEdges = null;
    state.impactOrigin = null;
    state.queryFocus = route ? new Set(route.nodes.map(n => n.kind + ":" + n.id)) : null;
    if (state.snapshot) syncGraphFromSnapshot(state.snapshot);
    if (route) fitGraphToView();
  }

  function renderPaths(data) {
    if (data.status !== "ok") {
      elSearchResults.textContent = data.status === "no_path"
        ? `No directed path within ${data.max_hops} hops.`
        : data.status === "ambiguous" ? `Choose a full ID: ${data.candidates.join(", ")}`
        : `No indexed match for ${data[data.endpoint]}.`;
      return;
    }
    const cards = data.paths.map((route, index) => {
      const start = escapeHtml(route.nodes[0].id);
      const hops = route.hops.map(h => `<div>${escapeHtml(h.type)} · ${escapeHtml(h.confidence)} · ${escapeHtml(h.via)} → <code>${escapeHtml(h.target)}</code></div>`);
      return `<button type="button" class="result-card path-result" aria-pressed="false" data-route="${index}"><code>${start}</code>${hops.join("")}</button>`;
    });
    const claims = data.claims.map(c => `<div class="result-card">${escapeHtml(c.path)} — ${escapeHtml(c.agent)} ${escapeHtml(c.task_id || "")}</div>`);
    elSearchResults.innerHTML = `<div class="why-subheading">Shortest paths (${cards.length})</div>${cards.join("")}
      <div class="why-subheading">Active claims (${claims.length})</div>${claims.join("")}`;
    const buttons = elSearchResults.querySelectorAll("[data-route]");
    function select(index) {
      buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(i === index)));
      highlightPath(data.paths[index]);
    }
    buttons.forEach((b, i) => b.addEventListener("click", () => select(i)));
    select(0);
  }

  function renderImpact(data) {
    if (data.status !== "ok") {
      elSearchResults.textContent = data.status === "ambiguous"
        ? `Choose a symbol by its full ID: ${data.candidates.join(", ")}`
        : `No indexed file or symbol matches ${data.target}.`;
      return;
    }
    const nodes = [data.path, ...(data.symbols || []), ...data.dependents].filter(Boolean).map(hit => {
      const id = typeof hit === "string" ? hit : hit.id;
      const path = hit.path || id.split("::")[0];
      return { id, path, kind: id === path ? "file" : "symbol" };
    });
    state.queryNodes = nodes;
    const origin = data.target === data.path || !data.symbols.length ? "file:" + data.path : "symbol:" + data.symbols[0];
    state.impactOrigin = origin;
    // Impact supplies depth and confidence, but no intermediate route. Only
    // represent direct dependencies as edges. Deeper hits still receive focus.
    state.impactEdges = data.dependents.filter(hit => hit.depth === 1).map(hit => ({
      id: "impact:" + hit.id, type: "DEPENDS_ON_CODE", source: hit.kind + ":" + hit.id, target: origin,
      dashed: true, label: hit.confidence,
    }));
    state.queryFocus = new Set([...nodes.map(n => n.kind + ":" + n.id),
      ...data.decisions.map(d => "decision:" + d.id),
      ...[...data.claims, ...data.tasks].flatMap(c => ["agent:" + c.agent, "file:" + c.path, "task:" + c.task_id])]);
    syncGraphFromSnapshot(state.snapshot);
    // Frame the query's directories and matches, including attached decisions.
    // Fit and Reset still return the camera to the full coordination graph.
    const bounds = [...graph.clusters.values()].filter(c => c.members.some(n => state.queryFocus.has(n.id)))
      .map(c => ({ x: c.x, y: c.y, w: c.w, h: c.h }));
    for (const n of graph.nodes.values()) {
      if (state.queryFocus.has(n.id)) bounds.push({ x: n.x - n.w / 2, y: n.y - n.h / 2, w: n.w, h: n.h });
    }
    if (bounds.length) {
      const x = Math.min(...bounds.map(b => b.x)) - 24;
      const y = Math.min(...bounds.map(b => b.y)) - 24;
      setCamera({ x, y, width: Math.max(...bounds.map(b => b.x + b.w)) - x + 24,
        height: Math.max(...bounds.map(b => b.y + b.h)) - y + 24 });
    }
    const code = value => `<code>${escapeHtml(value)}</code>`;
    const assignment = item => `${code(item.path)} — ${escapeHtml(item.agent)}${item.task_id ? " · " + code(item.task_id) : ""}`;
    const sections = [
      ["Active claims", data.claims.map(assignment)],
      ["In progress", data.tasks.map(assignment)],
      ["Dependents", data.dependents.map(h => `${code(h.id)}<small>${escapeHtml(h.depth)} hop${h.depth === 1 ? "" : "s"} · ${escapeHtml(h.confidence)}</small>`)],
      ["Decisions", data.decisions.map(d => `${code(d.id)} · ${code(d.about)}<p>${escapeHtml(d.summary)}</p>`)],
    ];
    elSearchResults.innerHTML = sections.map(([label, rows]) =>
      `<section><h3 class="why-subheading">${label} (${rows.length})</h3>` +
      (rows.length ? `<ul class="impact-list">${rows.map(row => `<li>${row}</li>`).join("")}</ul>` : "") + "</section>"
    ).join("");
  }

  function renderDecisionCard(d, opts) {
    const isSuperseded = !d.active;
    const scoreBadge =
      typeof d.score === "number"
        ? `<span class="score-pill">score ${d.score.toFixed(4)}</span>`
        : "";
    const scoreBar = Number.isFinite(d.score)
      ? `<div class="score-track" title="Recall score ${d.score.toFixed(4)}"><i style="width:${Math.max(0, Math.min(100, d.score*100))}%"></i></div>` : "";
    const statusBadge = isSuperseded
      ? `<span class="badge-superseded">SUPERSEDED${d.superseded_by && d.superseded_by.length ? " by " + escapeHtml(d.superseded_by.join(",")) : ""}</span>`
      : `<span class="badge-active">ACTIVE</span>`;
    const relatedBadge = opts && opts.related ? `<span class="badge-related">related</span>` : "";

    const pathsHtml = (d.about_paths || [])
      .map(
        (p) =>
          `<button type="button" class="mini-link-chip" data-why-path="${escapeHtml(p)}">${escapeHtml(p)}</button>`
      )
      .join("");
    const commitsHtml = (d.commits || [])
      .slice(0, 3)
      .map((c) => `<span class="commit-id">commit:${escapeHtml(c.sha.slice(0, 7))}</span>`)
      .join("");

    return `
      <div class="result-card ${isSuperseded ? "superseded" : ""}">
        <div class="result-card-head">
          <div class="result-left-tags">
            <strong class="task-id">${escapeHtml(d.id)}</strong>
            ${scoreBadge}
            ${statusBadge}
            ${relatedBadge}
          </div>
          <span class="agent-dot-tag">
            <span class="agent-dot" style="background:${agentColor(d.agent)}"></span>
            ${escapeHtml(d.agent || "unknown")}
          </span>
        </div>
        ${scoreBar}
        <div class="result-summary">${escapeHtml(d.summary)}</div>
        <div class="result-rationale">${escapeHtml(d.rationale)}</div>
        ${pathsHtml || commitsHtml ? `<div class="result-subline">${pathsHtml}${commitsHtml}</div>` : ""}
      </div>
    `;
  }

  function bindResultPathButtons() {
    elSearchResults.querySelectorAll("[data-why-path]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.getAttribute("data-why-path");
        if (p) runSearch(p, "why");
      });
    });
  }

  function renderRecallResults(data) {
    const results = data.results || [];
    const header = `
      <div class="result-meta-bar">
        <span>Ranked decisions · ${results.length}</span>
        <span>Similarity score</span>
      </div>
    `;
    if (!results.length) {
      elSearchResults.innerHTML = header + `<div class="empty-state small">No matching decisions found.</div>`;
      return;
    }
    elSearchResults.innerHTML =
      header + results.map((d) => renderDecisionCard(d, { related: false })).join("");
    bindResultPathButtons();
  }

  function renderWhyResults(data) {
    const header = `
      <div class="result-meta-bar">
        <span>why("${escapeHtml(data.path)}")</span>
        <span>${(data.decisions || []).length} dec · ${(data.commits || []).length} commits</span>
      </div>
    `;

    state.queryNodes = [{ kind: "file", id: data.path, path: data.path }];
    state.queryFocus = new Set(["file:" + data.path, ...(data.decisions || []).map(d => "decision:" + d.id),
      ...(data.tasks || []).map(t => "task:" + (t.id || t)), "agent:" + data.current_claim?.holder]);
    syncGraphFromSnapshot(state.snapshot);
    const target = graph.nodes.get("file:" + data.path);
    const box = graph.camera;
    if (!box || target.x < box.x || target.y < box.y || target.x > box.x + box.width || target.y > box.y + box.height) fitGraphToView();
    const claimHtml = data.current_claim
      ? `
        <div class="result-card">
          <div class="result-card-head">
            <span class="kind-pill kind-claim">ACTIVE CLAIM</span>
            <span class="agent-dot-tag">
              <span class="agent-dot" style="background:${agentColor(data.current_claim.holder)}"></span>
              ${escapeHtml(data.current_claim.holder)}
            </span>
          </div>
          <div class="result-subline">
            <span>task: ${escapeHtml(data.current_claim.task_id || "none")}</span>
            <span>expires in ${escapeHtml(formatRemaining(data.current_claim.expires_at))}</span>
          </div>
        </div>
      `
      : "";

    const directDecs = data.decisions || [];
    const directHtml = directDecs.length
      ? `<div class="why-subheading">Direct Decisions (${directDecs.length})</div>` +
        directDecs.map((d) => renderDecisionCard(d, { related: false })).join("")
      : `<div class="empty-state small">No direct decisions logged for this file yet.</div>`;

    const relatedDecs = data.related || [];
    const relatedHtml = relatedDecs.length
      ? `<div class="why-subheading">Semantically Related Decisions (${relatedDecs.length})</div>` +
        relatedDecs.map((d) => renderDecisionCard(d, { related: true })).join("")
      : "";

    const commits = data.commits || [];
    const partners = data.co_changes || [];
    const partnersHtml = partners.length
      ? '<div class="why-subheading">Often changes with</div>' +
        partners.map((p) =>
          `<button type="button" class="mini-link-chip" data-why-path="${escapeHtml(p.partner)}">
            ${escapeHtml(p.partner)} (${p.shared}/${p.total} commits)</button>`
        ).join("")
      : "";
    const commitsHtml = commits.length
      ? `<div class="why-subheading">Commits (${commits.length})</div>` +
        commits
          .map(
            (cm) => `
              <div class="result-card${cm.source === "history" ? " history-commit" : ""}">
                <div class="result-card-head">
                  <strong class="task-id">${escapeHtml(cm.sha.slice(0, 8))}</strong>
                  <span class="panel-meta">${cm.source === "history" ? "Git history" : ""} ${escapeHtml(cm.task_id || "")} ${escapeHtml(cm.agent ? "· " + cm.agent : "")}</span>
                </div>
                <div class="result-rationale" style="margin-bottom:0">${escapeHtml(cm.message)}</div>
              </div>
            `
          )
          .join("")
      : "";

    elSearchResults.innerHTML = header + claimHtml + partnersHtml + directHtml + relatedHtml + commitsHtml;
    bindResultPathButtons();
  }

  // ---- Polling Loop (1s /api/events + snapshot refresh) ----
  function setOnlineStatus(online) {
    if (online) {
      elLiveStatus.classList.remove("offline");
      elLiveStatus.querySelector(".live-text").textContent = "LIVE";
    } else {
      elLiveStatus.classList.add("offline");
      elLiveStatus.querySelector(".live-text").textContent = "OFFLINE";
    }
  }

  async function fetchSnapshot() {
    const res = await fetch("/api/snapshot");
    if (!res.ok) throw new Error(`snapshot HTTP ${res.status}`);
    const snap = await res.json();
    state.snapshot = snap;
    state.lastSnapshotFetch = Date.now();
    syncGraphFromSnapshot(snap);
    renderSnapshotUI(snap);
    renderBoard();
    renderTimeline();
    const recent = [...snap.decisions].sort((a,b) => b.created_at.localeCompare(a.created_at));
    renderSuggestions(snap, recent);
    if (state.showRecent && recent.length) {
      const latest = recent.slice(0, 4);
      const html = '<div class="why-subheading">Recent decisions</div>' + latest.map(d => renderDecisionCard(d)).join("");
      if (html !== state.recentMarkup) {
        elSearchResults.innerHTML = html;
        state.recentMarkup = html;
        bindResultPathButtons();
      }
    }
    setOnlineStatus(true);
  }

  function updateDemoCaption(text, seq) {
    if (!IS_DEMO_MODE || !elDemoCaptionBar || !elDemoCaptionText) return;
    const cleaned = typeof text === "string" ? text.trim() : "";
    const changed = cleaned !== state.captionText || (typeof seq === "number" && seq !== state.captionSeq);
    state.captionText = cleaned;
    if (typeof seq === "number") state.captionSeq = seq;

    if (!cleaned) {
      elDemoCaptionBar.classList.add("hidden");

      return;
    }

    elDemoCaptionBar.classList.remove("hidden");
    if (changed) {
      elDemoCaptionText.textContent = cleaned;
      elDemoCaptionText.classList.remove("caption-pop");
      void elDemoCaptionText.offsetWidth;
      elDemoCaptionText.classList.add("caption-pop");
    }

  }

  async function pollEvents() {
    try {
      const url = state.initialEventsLoaded
        ? `/api/events?since=${encodeURIComponent(state.latestSeq)}`
        : `/api/events?limit=${EVENT_WINDOW}`;
      const res = await fetch(url);
      if (!res.ok) throw new Error(`events HTTP ${res.status}`);
      const data = await res.json();
      setOnlineStatus(true);

      if (IS_DEMO_MODE && typeof data.caption === "string") {
        updateDemoCaption(data.caption, data.caption_seq);
      }

      const incoming = data.events || [];
      let gotNew = false;

      if (!state.initialEventsLoaded) {
        state.events = incoming;
        state.latestSeq = data.latest_seq || 0;
        state.initialEventsLoaded = true;
        renderEventsFeed();
      } else if (incoming.length > 0) {
        const seen = new Set(state.events.map((e) => e.id));
        for (const ev of incoming) {
          if (!seen.has(ev.id)) {
            state.events.push(ev);
            seen.add(ev.id);
            triggerLiveEventVisuals(ev);
            gotNew = true;
          }
        }
        if (state.events.length > EVENT_WINDOW) {
          state.events = state.events.slice(-EVENT_WINDOW);
        }
        state.latestSeq = Math.max(state.latestSeq, ...incoming.map(ev => ev.seq));
        renderEventsFeed();
      }

      if (incoming.length) { renderTimeline(); renderBoard(); }
      // Immediately refresh snapshot when new events arrive, or every 3s as heartbeat
      if (gotNew || Date.now() - state.lastSnapshotFetch > 3000) {
        await fetchSnapshot();
      }
    } catch (_err) {
      setOnlineStatus(false);
    } finally {
      window.setTimeout(pollEvents, POLL_INTERVAL_MS);
    }
  }

  // ---- Wire Controls & Boot ----
  elSearchForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    runSearch();
  });

  elModeToggle.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      elModeToggle.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.searchMode = btn.getAttribute("data-mode") || "auto";
      ++state.searchSequence;
      closeInspector();
      highlightPath(null);
      state.showRecent = false;
      elSearchResults.replaceChildren();
      const isPath = state.searchMode === "path";
      elPathTarget.hidden = !isPath;
      elPathTarget.required = isPath;
      elSearchInput.placeholder = isPath ? "Source file or symbol" : "File path, symbol, or question";
      elSearchInput.setAttribute("aria-label", elSearchInput.placeholder);
      elSearchInput.focus();
    });
  });

  elQuickChips.addEventListener("click", ev => {
    const chip = ev.target.closest("[data-query]");
    if (!chip) return;
    const mode = chip.dataset.search;
    if (state.searchMode !== mode) elModeToggle.querySelector(`[data-mode="${mode}"]`).click();
    runSearch(chip.dataset.query, mode);
  });

  elBtnLabels.addEventListener("click", () => {
    state.showEdgeLabels = !state.showEdgeLabels;
    paintFocus();
    elBtnLabels.textContent = `Labels: ${state.showEdgeLabels ? "On" : "Off"}`;
    elBtnLabels.classList.toggle("active", state.showEdgeLabels);
  });

  elBtnFit.addEventListener("click", () => {
    fitGraphToView();
  });

  elBtnReset.addEventListener("click", () => {
    ++state.searchSequence;
    for (const node of graph.nodes.values()) delete node.offset;
    closeInspector();
    highlightPath(null);
    fitGraphToView();
  });

  document.querySelectorAll("[data-view]").forEach(btn => btn.addEventListener("click", () => setView(btn.dataset.view, true)));
  window.addEventListener("popstate", () => setView(new URLSearchParams(location.search).get("view")));
  boardView.addEventListener("click", ev => {
    const path = ev.target.closest("[data-why-path]")?.dataset.whyPath;
    if (path) runSearch(path, "why");
  });
  setView(new URLSearchParams(location.search).get("view"));
  window.addEventListener("resize", renderTimeline);

  // Boot sequence
  if (IS_DEMO_MODE) {
    document.body.classList.add("demo-mode");
  }
  elBtnLabels.textContent = `Labels: ${state.showEdgeLabels ? "On" : "Off"}`;
  elBtnLabels.classList.toggle("active", state.showEdgeLabels);


  fetchSnapshot()
    .catch(() => setOnlineStatus(false))
    .then(pollEvents);
})();
