(() => {
  "use strict";

  // ---- Agent Color Palette ----
  const KNOWN_AGENT_COLORS = {
    claude: "#c084fc",
    codex: "#38bdf8",
    gemini: "#fbbf24",
  };
  const FALLBACK_COLORS = ["#34d399", "#fb7185", "#818cf8", "#f97316", "#2dd4bf", "#a3e635"];

  function agentColor(name) {
    if (!name) return "#94a3b8";
    const key = String(name).toLowerCase();
    if (KNOWN_AGENT_COLORS[key]) return KNOWN_AGENT_COLORS[key];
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

  function shortPath(path) {
    if (!path) return "";
    const parts = path.split("/");
    return parts.length <= 2 ? path : parts.slice(-2).join("/");
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(11, 19);
    return d.toTimeString().slice(0, 8);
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

  // ---- Application State ----
  const state = {
    snapshot: null,
    events: [],
    latestSeq: 0,
    initialEventsLoaded: false,
    searchMode: "auto",
    showEdgeLabels: true,
    selectedNodeId: null,
    hoveredNodeId: null,
    activeConflicts: [], // { agent, holder, path, taskId, until, startedAt }
    pulseNodes: new Map(), // nodeId -> { color, until }
    bannerTimeout: null,
    lastSnapshotFetch: 0,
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
  const elSearchResults = document.getElementById("search-results");
  const elModeToggle = document.getElementById("search-mode-toggle");
  const elQuickChips = document.getElementById("quick-chips");

  const elCanvas = document.getElementById("graph-canvas");
  const elGraphStage = document.getElementById("graph-stage");
  const elGraphBanner = document.getElementById("graph-banner");
  const elGraphTooltip = document.getElementById("graph-tooltip");
  const elNodeInspector = document.getElementById("node-inspector");
  const elBtnLabels = document.getElementById("btn-labels");
  const elBtnFit = document.getElementById("btn-fit");
  const elBtnReset = document.getElementById("btn-reset");

  const ctx = elCanvas.getContext("2d");

  // ---- Force-Directed Graph Engine (Vanilla Canvas 2D) ----
  const graph = {
    nodes: new Map(), // id -> { id, kind, label, sublabel, x, y, vx, vy, radius, pinned, data }
    edges: [], // { id, type, source, target, color, dashed, weight, data }
    width: 800,
    height: 600,
    camera: { x: 0, y: 0, zoom: 1 },
    draggingNode: null,
    panning: false,
    panStart: { x: 0, y: 0, camX: 0, camY: 0 },
    pointerDownPos: { x: 0, y: 0 },
    movedDuringDrag: false,
    needsFit: true,
    alpha: 1.0,
  };

  function resizeCanvas() {
    const rect = elGraphStage.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    graph.width = Math.max(300, rect.width);
    graph.height = Math.max(240, rect.height);
    elCanvas.width = Math.round(graph.width * dpr);
    elCanvas.height = Math.round(graph.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function screenToWorld(sx, sy) {
    return {
      x: (sx - graph.width / 2) / graph.camera.zoom + graph.camera.x,
      y: (sy - graph.height / 2) / graph.camera.zoom + graph.camera.y,
    };
  }

  function worldToScreen(wx, wy) {
    return {
      x: (wx - graph.camera.x) * graph.camera.zoom + graph.width / 2,
      y: (wy - graph.camera.y) * graph.camera.zoom + graph.height / 2,
    };
  }

  function deterministicAngle(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return ((h >>> 0) % 360) * (Math.PI / 180);
  }

  function seedPosition(kind, id, idx, total) {
    const frac = total > 1 ? idx / total : 0;
    const jitter = deterministicAngle(id) * 6;
    if (kind === "agent") {
      const a = -Math.PI * 0.7 + frac * Math.PI * 1.4;
      return { x: -170 + Math.cos(a) * 70, y: Math.sin(a) * 145 };
    }
    if (kind === "task") {
      const a = -Math.PI * 0.85 + frac * Math.PI * 1.7;
      return { x: -15 + Math.cos(a) * 110, y: -60 + Math.sin(a) * 165 };
    }
    if (kind === "file") {
      const a = -Math.PI * 0.75 + frac * Math.PI * 1.5;
      return { x: 185 + Math.cos(a) * 85, y: Math.sin(a) * 175 };
    }
    // decision
    return { x: -120 + frac * 280 + Math.cos(jitter) * 18, y: 195 + Math.sin(jitter) * 26 };
  }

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

    const fileSet = new Set(snap.files || []);
    for (const c of claims) fileSet.add(c.path);
    for (const t of tasks) (t.touches || []).forEach((p) => fileSet.add(p));
    for (const d of decisions) (d.about_paths || []).forEach((p) => fileSet.add(p));
    const files = Array.from(fileSet).sort();

    function upsertNode(id, kind, label, sublabel, radius, data, idx, total) {
      const prev = graph.nodes.get(id);
      if (prev) {
        prev.label = label;
        prev.sublabel = sublabel;
        prev.radius = radius;
        prev.data = data;
        nextNodes.set(id, prev);
      } else {
        const pos = seedPosition(kind, id, idx, total);
        nextNodes.set(id, {
          id,
          kind,
          label,
          sublabel,
          x: pos.x,
          y: pos.y,
          vx: 0,
          vy: 0,
          radius,
          pinned: false,
          data,
        });
        graph.alpha = Math.max(graph.alpha, 0.55);
      }
    }

    agents.forEach((a, i) => {
      upsertNode(`agent:${a.name}`, "agent", a.name, `${a.active_claims.length} claims`, 22, a, i, agents.length);
    });

    tasks.forEach((t, i) => {
      upsertNode(`task:${t.id}`, "task", t.id, t.title, 20, t, i, tasks.length);
    });

    files.forEach((p, i) => {
      const claim = claimByPath.get(p) || null;
      upsertNode(`file:${p}`, "file", shortPath(p), p, 17, { path: p, claim }, i, files.length);
    });

    decisions.forEach((d, i) => {
      upsertNode(`decision:${d.id}`, "decision", d.id, d.summary, 18, d, i, decisions.length);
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
          color: agentColor(c.agent),
          dashed: false,
          weight: 1.35,
          data: c,
        });
      }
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
          color: agentColor(task.assigned_to),
          dashed: false,
          weight: 0.9,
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
            color: "#fbbf24",
            dashed: true,
            weight: 0.85,
            data: { from: task.id, to: depId },
          });
        }
      }
      // Subtle TOUCHES edges for visual cohesion on files not claimed
      for (const fpath of task.touches || []) {
        const fid = `file:${fpath}`;
        if (nextNodes.has(fid)) {
          nextEdges.push({
            id: `touches:${task.id}->${fpath}`,
            type: "TOUCHES",
            source: tid,
            target: fid,
            color: "rgba(148, 163, 184, 0.25)",
            dashed: true,
            weight: 0.35,
            subtle: true,
            data: { task: task.id, path: fpath },
          });
        }
      }
    }

    // Edges: ABOUT (Decision -> File | Task), SUPERSEDES (Decision -> Decision), subtle DECIDED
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
            color: isSuperseded ? "rgba(100, 116, 139, 0.45)" : "#2dd4bf",
            dashed: isSuperseded,
            weight: 0.75,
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
            color: isSuperseded ? "rgba(100, 116, 139, 0.4)" : "rgba(45, 212, 191, 0.65)",
            dashed: isSuperseded,
            weight: 0.55,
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
            color: "#f87171",
            dashed: true,
            weight: 1.1,
            data: { newer: d.id, older: olderId },
          });
        }
      }
    }

    const hadNodes = graph.nodes.size > 0;
    const prevEdgeKeys = new Set(graph.edges.map((e) => e.id));
    const edgesChanged =
      nextEdges.length !== graph.edges.length || nextEdges.some((e) => !prevEdgeKeys.has(e.id));

    graph.nodes = nextNodes;
    graph.edges = nextEdges;

    if (!hadNodes && nextNodes.size > 0) {
      // Pre-warm physics so initial view opens already well-laid-out
      for (let i = 0; i < 120; i++) stepPhysics(1.0);
      fitGraphToView();
      graph.needsFit = false;
      graph.alpha = 0.25;
    } else if (edgesChanged) {
      graph.alpha = Math.max(graph.alpha, 0.45);
    }
  }

  function stepPhysics(coolingOverride) {
    const nodes = Array.from(graph.nodes.values());
    const n = nodes.length;
    if (n === 0) return;

    const alpha = coolingOverride != null ? coolingOverride : graph.alpha;
    if (alpha < 0.008 && !graph.draggingNode) return;

    const REPULSION = 7800;
    const GRAVITY = 0.016;
    const DAMPING = 0.82;

    // Gentle pairwise repulsion
    for (let i = 0; i < n; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < n; j++) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distSq = dx * dx + dy * dy;
        if (distSq < 1) {
          dx = 0.5;
          dy = 0.5;
          distSq = 0.5;
        }
        const dist = Math.sqrt(distSq);
        const minGap = a.radius + b.radius + 36;
        let force = REPULSION / distSq;
        if (dist < minGap) {
          force += (minGap - dist) * 0.45;
        }
        const fx = (dx / dist) * force * alpha;
        const fy = (dy / dist) * force * alpha;
        if (!a.pinned && a !== graph.draggingNode) {
          a.vx -= fx;
          a.vy -= fy;
        }
        if (!b.pinned && b !== graph.draggingNode) {
          b.vx += fx;
          b.vy += fy;
        }
      }
    }

    // Spring forces along edges
    for (const edge of graph.edges) {
      const src = graph.nodes.get(edge.source);
      const dst = graph.nodes.get(edge.target);
      if (!src || !dst) continue;
      const dx = dst.x - src.x;
      const dy = dst.y - src.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      let rest = 128;
      if (edge.type === "CLAIMS") rest = 125;
      else if (edge.type === "ASSIGNED_TO") rest = 115;
      else if (edge.type === "DEPENDS_ON") rest = 105;
      else if (edge.type === "SUPERSEDES") rest = 95;
      else if (edge.type === "ABOUT") rest = 138;
      else if (edge.type === "TOUCHES") rest = 155;

      const k = 0.028 * (edge.weight || 1);
      const pull = (dist - rest) * k * alpha;
      const fx = (dx / dist) * pull;
      const fy = (dy / dist) * pull;
      if (!src.pinned && src !== graph.draggingNode) {
        src.vx += fx;
        src.vy += fy;
      }
      if (!dst.pinned && dst !== graph.draggingNode) {
        dst.vx -= fx;
        dst.vy -= fy;
      }
    }

    // Mild column guidance & centering so the graph stays calm & legible
    for (const node of nodes) {
      if (node.pinned || node === graph.draggingNode) {
        node.vx = 0;
        node.vy = 0;
        continue;
      }
      let targetX = 0;
      let targetY = 0;
      if (node.kind === "agent") {
        targetX = -190;
        targetY = -10;
      } else if (node.kind === "task") {
        targetX = -25;
        targetY = -45;
      } else if (node.kind === "file") {
        targetX = 185;
        targetY = -15;
      } else if (node.kind === "decision") {
        targetX = 45;
        targetY = 175;
      }
      node.vx += (targetX - node.x) * GRAVITY * alpha;
      node.vy += (targetY - node.y) * GRAVITY * alpha;

      node.vx *= DAMPING;
      node.vy *= DAMPING;
      const maxStep = 14;
      node.vx = Math.max(-maxStep, Math.min(maxStep, node.vx));
      node.vy = Math.max(-maxStep, Math.min(maxStep, node.vy));
      node.x += node.vx;
      node.y += node.vy;
    }

    if (coolingOverride == null) {
      graph.alpha = Math.max(0.004, graph.alpha * 0.992);
    }
  }

  function fitGraphToView() {
    const nodes = Array.from(graph.nodes.values());
    if (nodes.length === 0) {
      graph.camera = { x: 0, y: 0, zoom: 1 };
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of nodes) {
      minX = Math.min(minX, n.x - 70);
      maxX = Math.max(maxX, n.x + 70);
      minY = Math.min(minY, n.y - 48);
      maxY = Math.max(maxY, n.y + 48);
    }
    const spanX = Math.max(240, maxX - minX);
    const spanY = Math.max(200, maxY - minY);
    const zoom = Math.min(
      1.35,
      Math.max(0.45, Math.min((graph.width - 52) / spanX, (graph.height - 52) / spanY))
    );
    graph.camera.x = (minX + maxX) / 2;
    graph.camera.y = (minY + maxY) / 2;
    graph.camera.zoom = zoom;
  }

  function drawArrowHead(x1, y1, x2, y2, padEnd, color, size) {
    const angle = Math.atan2(y2 - y1, x2 - x1);
    const tx = x2 - Math.cos(angle) * padEnd;
    const ty = y2 - Math.sin(angle) * padEnd;
    ctx.save();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(tx, ty);
    ctx.lineTo(tx - size * Math.cos(angle - 0.45), ty - size * Math.sin(angle - 0.45));
    ctx.lineTo(tx - size * Math.cos(angle + 0.45), ty - size * Math.sin(angle + 0.45));
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function drawRoundedRect(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + h - r);
    ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    ctx.lineTo(x + r, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
  }

  function renderGraph(nowMs) {
    ctx.clearRect(0, 0, graph.width, graph.height);

    // Expire old conflicts and node pulses
    state.activeConflicts = state.activeConflicts.filter((c) => c.until > nowMs);
    for (const [nid, info] of state.pulseNodes.entries()) {
      if (info.until <= nowMs) state.pulseNodes.delete(nid);
    }

    const conflictedFiles = new Set(state.activeConflicts.map((c) => `file:${c.path}`));

    ctx.save();
    ctx.translate(graph.width / 2, graph.height / 2);
    ctx.scale(graph.camera.zoom, graph.camera.zoom);
    ctx.translate(-graph.camera.x, -graph.camera.y);

    // 1. Draw regular edges
    for (const edge of graph.edges) {
      const src = graph.nodes.get(edge.source);
      const dst = graph.nodes.get(edge.target);
      if (!src || !dst) continue;

      const isConflictHeldEdge =
        edge.type === "CLAIMS" && conflictedFiles.has(edge.target);
      const flashMix = isConflictHeldEdge ? 0.5 + 0.5 * Math.sin(nowMs / 110) : 0;

      ctx.save();
      ctx.beginPath();
      if (edge.dashed) ctx.setLineDash([5, 4]);
      if (isConflictHeldEdge) {
        ctx.strokeStyle = flashMix > 0.4 ? "#ef4444" : edge.color;
        ctx.lineWidth = 2.6 + flashMix * 1.4;
      } else {
        ctx.strokeStyle = edge.color;
        ctx.lineWidth = edge.type === "CLAIMS" ? 2.4 : edge.subtle ? 1.0 : 1.5;
        ctx.globalAlpha = edge.subtle ? 0.45 : edge.type === "CLAIMS" ? 0.92 : 0.75;
      }
      ctx.moveTo(src.x, src.y);
      ctx.lineTo(dst.x, dst.y);
      ctx.stroke();
      ctx.restore();

      if (!edge.subtle) {
        drawArrowHead(
          src.x,
          src.y,
          dst.x,
          dst.y,
          dst.radius + 6,
          isConflictHeldEdge && flashMix > 0.4 ? "#ef4444" : edge.color,
          7.5
        );
      }

      if (state.showEdgeLabels && !edge.subtle) {
        const mx = (src.x + dst.x) / 2;
        const my = (src.y + dst.y) / 2;
        ctx.save();
        ctx.font = "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
        const text = edge.type;
        const tw = ctx.measureText(text).width;
        ctx.fillStyle = "rgba(11, 16, 25, 0.84)";
        drawRoundedRect(mx - tw / 2 - 4, my - 6.5, tw + 8, 13, 3);
        ctx.fill();
        ctx.fillStyle = edge.type === "SUPERSEDES" ? "#fca5a5" : "#94a3b8";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(text, mx, my);
        ctx.restore();
      }
    }

    // 2. Draw flashing red CONFLICT overlay arcs & shockwaves
    for (const conflict of state.activeConflicts) {
      const reqNode = graph.nodes.get(`agent:${conflict.agent}`);
      const fileNode = graph.nodes.get(`file:${conflict.path}`);
      if (!reqNode || !fileNode) continue;

      const phase = (nowMs - conflict.startedAt) / 1000;
      const blink = 0.55 + 0.45 * Math.sin(phase * 14);

      // Curved dashed red conflict arc
      const mx = (reqNode.x + fileNode.x) / 2;
      const my = (reqNode.y + fileNode.y) / 2 - 34;

      ctx.save();
      ctx.strokeStyle = `rgba(239, 68, 68, ${0.55 + blink * 0.45})`;
      ctx.lineWidth = 3.2;
      ctx.setLineDash([8, 5]);
      ctx.lineDashOffset = -phase * 48;
      ctx.beginPath();
      ctx.moveTo(reqNode.x, reqNode.y);
      ctx.quadraticCurveTo(mx, my, fileNode.x, fileNode.y);
      ctx.stroke();
      ctx.restore();

      // Shockwave ring around contested file
      const ringProgress = (phase * 1.4) % 1;
      ctx.save();
      ctx.strokeStyle = `rgba(239, 68, 68, ${(1 - ringProgress) * 0.9})`;
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      ctx.arc(fileNode.x, fileNode.y, fileNode.radius + 6 + ringProgress * 32, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // CONFLICT pill at arc midpoint
      ctx.save();
      const pillText = "CONFLICT";
      ctx.font = "800 9.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      const pw = ctx.measureText(pillText).width + 12;
      ctx.fillStyle = "#dc2626";
      drawRoundedRect(mx - pw / 2, my - 9, pw, 18, 5);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(pillText, mx, my);
      ctx.restore();
    }

    // 3. Draw nodes
    for (const node of graph.nodes.values()) {
      const isSelected = node.id === state.selectedNodeId;
      const isHovered = node.id === state.hoveredNodeId;
      const pulse = state.pulseNodes.get(node.id);
      const isConflictFile = conflictedFiles.has(node.id);

      // Optional live event highlight halo
      if (pulse) {
        const t = ((pulse.until - nowMs) / 4500);
        ctx.save();
        ctx.strokeStyle = pulse.color;
        ctx.globalAlpha = Math.max(0.15, Math.min(0.85, t));
        ctx.lineWidth = 2.5;
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.radius + 9 + (1 - t) * 14, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }

      if (node.kind === "agent") {
        const color = agentColor(node.label);
        ctx.save();
        ctx.fillStyle = "#0f172a";
        ctx.strokeStyle = color;
        ctx.lineWidth = isSelected || isHovered ? 4 : 3;
        ctx.shadowColor = color;
        ctx.shadowBlur = isSelected || isHovered ? 16 : 8;
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();

        // Inner colored dot + bold agent name
        ctx.save();
        ctx.fillStyle = color;
        ctx.font = "800 11px Inter, system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(node.label, node.x, node.y);
        ctx.restore();
      } else if (node.kind === "task") {
        const status = node.data.status || "todo";
        let border = "#64748b";
        let bg = "#141f30";
        if (status === "in_progress") { border = "#38bdf8"; bg = "#10243a"; }
        else if (status === "blocked") { border = "#f87171"; bg = "#2b1520"; }
        else if (status === "done") { border = "#34d399"; bg = "#0f2922"; }

        const w = 68;
        const h = 30;
        ctx.save();
        ctx.fillStyle = bg;
        ctx.strokeStyle = isSelected || isHovered ? "#ffffff" : border;
        ctx.lineWidth = isSelected || isHovered ? 2.4 : 1.7;
        drawRoundedRect(node.x - w / 2, node.y - h / 2, w, h, 7);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = "#f8fafc";
        ctx.font = "700 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(node.label, node.x, node.y - 4);

        ctx.fillStyle = border;
        ctx.font = "600 8px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.fillText(status.replace("_", " "), node.x, node.y + 7.5);
        ctx.restore();
      } else if (node.kind === "file") {
        const claim = node.data.claim;
        const border = isConflictFile
          ? "#ef4444"
          : claim
          ? agentColor(claim.agent)
          : "#475569";
        const bg = isConflictFile ? "#3b1116" : claim ? "#162033" : "#111827";

        ctx.save();
        ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const labelText = node.label;
        const w = Math.max(66, Math.min(138, ctx.measureText(labelText).width + 18));
        const h = 24;

        ctx.fillStyle = bg;
        ctx.strokeStyle = isSelected || isHovered ? "#ffffff" : border;
        ctx.lineWidth = isConflictFile ? 2.6 : claim ? 2 : 1.3;
        if (isConflictFile) {
          ctx.shadowColor = "#ef4444";
          ctx.shadowBlur = 14;
        }
        drawRoundedRect(node.x - w / 2, node.y - h / 2, w, h, 5);
        ctx.fill();
        ctx.stroke();

        ctx.shadowBlur = 0;
        ctx.fillStyle = isConflictFile ? "#fecaca" : claim ? "#f1f5f9" : "#94a3b8";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(labelText, node.x, node.y);
        ctx.restore();
      } else if (node.kind === "decision") {
        const isActive = Boolean(node.data.active);
        const r = node.radius + 2;

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(node.x, node.y - r);
        ctx.lineTo(node.x + r, node.y);
        ctx.lineTo(node.x, node.y + r);
        ctx.lineTo(node.x - r, node.y);
        ctx.closePath();

        if (isActive) {
          ctx.fillStyle = "#112b30";
          ctx.strokeStyle = isSelected || isHovered ? "#ffffff" : "#2dd4bf";
          ctx.lineWidth = isSelected || isHovered ? 2.5 : 1.9;
        } else {
          ctx.globalAlpha = 0.52;
          ctx.fillStyle = "#1e293b";
          ctx.strokeStyle = isSelected || isHovered ? "#cbd5e1" : "#64748b";
          ctx.setLineDash([4, 3]);
          ctx.lineWidth = 1.6;
        }
        ctx.fill();
        ctx.stroke();

        ctx.setLineDash([]);
        ctx.fillStyle = isActive ? "#ccfbf1" : "#94a3b8";
        ctx.font = "700 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(node.label, node.x, node.y);

        // Strikethrough on superseded decision label
        if (!isActive) {
          const tw = ctx.measureText(node.label).width;
          ctx.strokeStyle = "#94a3b8";
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.moveTo(node.x - tw / 2 - 2, node.y);
          ctx.lineTo(node.x + tw / 2 + 2, node.y);
          ctx.stroke();
        }
        ctx.restore();
      }
    }

    ctx.restore();
  }

  function findNodeAtScreen(sx, sy) {
    const pt = screenToWorld(sx, sy);
    let best = null;
    let bestDist = Infinity;
    for (const node of graph.nodes.values()) {
      const hitR = node.kind === "file" ? 36 : node.kind === "task" ? 34 : node.radius + 6;
      const dx = pt.x - node.x;
      const dy = pt.y - node.y;
      const d = Math.sqrt(dx * dx + dy * dy);
      if (d <= hitR && d < bestDist) {
        best = node;
        bestDist = d;
      }
    }
    return best;
  }

  function animationLoop(nowMs) {
    stepPhysics();
    renderGraph(nowMs);
    window.requestAnimationFrame(animationLoop);
  }

  // ---- Graph Mouse Interactions ----
  elCanvas.addEventListener("pointerdown", (ev) => {
    const rect = elCanvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    graph.pointerDownPos = { x: sx, y: sy };
    graph.movedDuringDrag = false;

    const hit = findNodeAtScreen(sx, sy);
    if (hit) {
      graph.draggingNode = hit;
      hit.pinned = true;
      elCanvas.classList.add("dragging");
    } else {
      graph.panning = true;
      graph.panStart = { x: sx, y: sy, camX: graph.camera.x, camY: graph.camera.y };
      elCanvas.classList.add("dragging");
    }
  });

  window.addEventListener("pointermove", (ev) => {
    const rect = elCanvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;

    if (graph.draggingNode) {
      const world = screenToWorld(sx, sy);
      graph.draggingNode.x = world.x;
      graph.draggingNode.y = world.y;
      graph.alpha = Math.max(graph.alpha, 0.2);
      if (Math.hypot(sx - graph.pointerDownPos.x, sy - graph.pointerDownPos.y) > 4) {
        graph.movedDuringDrag = true;
      }
      return;
    }

    if (graph.panning) {
      const dx = (sx - graph.panStart.x) / graph.camera.zoom;
      const dy = (sy - graph.panStart.y) / graph.camera.zoom;
      graph.camera.x = graph.panStart.camX - dx;
      graph.camera.y = graph.panStart.camY - dy;
      if (Math.hypot(sx - graph.pointerDownPos.x, sy - graph.pointerDownPos.y) > 4) {
        graph.movedDuringDrag = true;
      }
      return;
    }

    if (sx >= 0 && sy >= 0 && sx <= rect.width && sy <= rect.height) {
      const hit = findNodeAtScreen(sx, sy);
      state.hoveredNodeId = hit ? hit.id : null;
      elCanvas.style.cursor = hit ? "pointer" : "grab";
      if (hit) {
        showTooltip(hit, sx, sy);
      } else {
        elGraphTooltip.classList.add("hidden");
      }
    }
  });

  window.addEventListener("pointerup", (ev) => {
    const wasDraggingNode = graph.draggingNode;
    const wasPanning = graph.panning;
    graph.draggingNode = null;
    graph.panning = false;
    elCanvas.classList.remove("dragging");

    if ((wasDraggingNode || wasPanning) && !graph.movedDuringDrag) {
      const rect = elCanvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const hit = findNodeAtScreen(sx, sy);
      if (hit) {
        selectNode(hit);
      } else if (sx >= 0 && sy >= 0 && sx <= rect.width && sy <= rect.height) {
        state.selectedNodeId = null;
        elNodeInspector.classList.add("hidden");
      }
    }
  });

  elCanvas.addEventListener(
    "wheel",
    (ev) => {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 0.89;
      graph.camera.zoom = Math.max(0.35, Math.min(2.6, graph.camera.zoom * factor));
    },
    { passive: false }
  );

  function showTooltip(node, sx, sy) {
    let html = "";
    if (node.kind === "agent") {
      html = `<strong>Agent: ${escapeHtml(node.label)}</strong><br/>Open tasks: ${node.data.open_tasks.length} · Claims: ${node.data.active_claims.length}`;
    } else if (node.kind === "task") {
      html = `<strong>${escapeHtml(node.data.id)}</strong> [${escapeHtml(node.data.status)}]<br/>${escapeHtml(node.data.title)}<br/><span style="color:#9fb0ca">Owner: ${escapeHtml(node.data.assigned_to || "unassigned")}</span>`;
    } else if (node.kind === "file") {
      const claim = node.data.claim;
      html = `<code>${escapeHtml(node.data.path)}</code><br/>${
        claim
          ? `Claimed by <strong>${escapeHtml(claim.agent)}</strong> (${escapeHtml(claim.task_id || "no task")})`
          : "Unclaimed — click to run why()"
      }`;
    } else if (node.kind === "decision") {
      const status = node.data.active ? "ACTIVE" : `SUPERSEDED by ${(node.data.superseded_by || []).join(", ")}`;
      html = `<strong>${escapeHtml(node.data.id)}</strong> (${escapeHtml(status)})<br/>${escapeHtml(node.data.summary)}`;
    }
    elGraphTooltip.innerHTML = html;
    elGraphTooltip.classList.remove("hidden");
    const left = Math.min(graph.width - 260, Math.max(10, sx + 14));
    const top = Math.min(graph.height - 90, Math.max(10, sy + 14));
    elGraphTooltip.style.left = `${left}px`;
    elGraphTooltip.style.top = `${top}px`;
  }

  function selectNode(node) {
    state.selectedNodeId = node.id;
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
      runSearch(node.data.path, "why");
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

    elNodeInspector.innerHTML = `
      <div class="inspector-head">
        <span class="inspector-title">${escapeHtml(node.kind.toUpperCase())}: ${escapeHtml(node.label)}</span>
        <button type="button" class="inspector-close" id="btn-close-inspector" title="Close">&times;</button>
      </div>
      <div class="inspector-body">${body}</div>
    `;
    elNodeInspector.classList.remove("hidden");
    const closeBtn = document.getElementById("btn-close-inspector");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        state.selectedNodeId = null;
        elNodeInspector.classList.add("hidden");
      });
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

  // ---- Render Header & Left Agents Panel ----
  function renderSnapshotUI(snap) {
    if (snap.store && snap.store.label) {
      elStoreLabel.textContent = snap.store.label;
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
      (a) => a.open_tasks.length > 0 || a.active_claims.length > 0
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
                  <div class="task-mini" data-focus-node="task:${escapeHtml(t.id)}">
                    <span class="task-id">${escapeHtml(t.id)}</span>
                    <span class="task-title">${escapeHtml(t.title)}</span>
                    <span class="status-pill status-${escapeHtml(t.status)}">${escapeHtml(t.status.replace("_", " "))}</span>
                  </div>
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
                <span class="agent-name">${escapeHtml(a.name)}</span>
              </div>
              <span class="agent-counts">${openTaskObjs.length}t · ${agentClaims.length}f</span>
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
                  <div class="task-mini" data-focus-node="task:${escapeHtml(t.id)}">
                    <span class="task-id">${escapeHtml(t.id)}</span>
                    <span class="task-title">${escapeHtml(t.title)}</span>
                    <span class="status-pill status-${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
                  </div>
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
          runSearch(path, "why");
          const node = graph.nodes.get(`file:${path}`);
          if (node) {
            state.pulseNodes.set(node.id, { color: "#38bdf8", until: performance.now() + 2200 });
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
          state.pulseNodes.set(node.id, { color: "#38bdf8", until: performance.now() + 2200 });
          selectNode(node);
        }
      });
    });
  }

  // ---- Activity Feed Rendering & Live Event Effects ----
  const FEED_KIND_COLORS = {
    claim: "#34d399",
    conflict: "#ef4444",
    release: "#94a3b8",
    decision: "#c084fc",
    handoff: "#38bdf8",
    commit: "#60a5fa",
    task: "#fbbf24",
  };

  function renderEventsFeed() {
    if (!state.events.length) {
      elFeedList.innerHTML = `<div class="empty-state small">No activity events yet.</div>`;
      elFeedMeta.textContent = "0 events · 1s poll";
      return;
    }

    elFeedMeta.textContent = `${state.events.length} events · 1s poll`;
    // Show newest at top
    const ordered = state.events.slice().reverse().slice(0, 80);
    elFeedList.innerHTML = ordered
      .map((ev) => {
        const kind = ev.kind || "event";
        const color = FEED_KIND_COLORS[kind] || "#64748b";
        const d = ev.details || {};
        let detailText = "";
        if (kind === "conflict" && Array.isArray(d.alternatives) && d.alternatives.length) {
          const alts = d.alternatives.map((a) => (typeof a === "string" ? a : a.id)).join(", ");
          detailText = `alternatives: ${alts}`;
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
              <span class="feed-time">${escapeHtml(formatTime(ev.ts))}</span>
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
        state.pulseNodes.set(`file:${path}`, { color: "#ef4444", until: now + 5500 });
      }
      if (ev.agent) {
        state.pulseNodes.set(`agent:${ev.agent}`, { color: "#ef4444", until: now + 5500 });
      }
      showGraphBanner("conflict", `CONFLICT: ${ev.summary}`, 5500);
    } else if (ev.kind === "handoff") {
      if (d.from_agent) state.pulseNodes.set(`agent:${d.from_agent}`, { color: "#f87171", until: now + 4500 });
      if (d.to_agent) state.pulseNodes.set(`agent:${d.to_agent}`, { color: "#38bdf8", until: now + 4500 });
      showGraphBanner("handoff", `HANDOFF: ${ev.summary}`, 4500);
    } else if (ev.kind === "decision") {
      if (d.decision_id) {
        state.pulseNodes.set(`decision:${d.decision_id}`, { color: "#c084fc", until: now + 4500 });
      }
      showGraphBanner("decision", `DECISION: ${ev.summary}`, 4000);
    } else if (ev.kind === "claim" && Array.isArray(d.paths)) {
      for (const path of d.paths) {
        state.pulseNodes.set(`file:${path}`, { color: agentColor(ev.agent), until: now + 3000 });
      }
    }
  }

  // ---- Why? & Semantic Recall Search ----
  function looksLikeFilePath(text) {
    const trimmed = text.trim();
    if (!trimmed || /\s/.test(trimmed)) return false;
    if (state.snapshot && Array.isArray(state.snapshot.files)) {
      if (state.snapshot.files.includes(trimmed)) return true;
    }
    if (trimmed.includes("/")) return true;
    return /\.(py|ts|tsx|js|jsx|md|json|toml|yml|yaml|cypher|sql|css|html|go|rs|sh)$/i.test(trimmed);
  }

  async function runSearch(rawQuery, forcedMode) {
    const q = (rawQuery != null ? rawQuery : elSearchInput.value).trim();
    if (!q) return;
    elSearchInput.value = q;

    const mode = forcedMode || state.searchMode;
    const useWhy = mode === "why" || (mode === "auto" && looksLikeFilePath(q));

    elSearchResults.innerHTML = `<div class="empty-state small">Querying ${useWhy ? "why()" : "recall_decisions()"}...</div>`;

    try {
      if (useWhy) {
        const res = await fetch(`/api/why?path=${encodeURIComponent(q)}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        renderWhyResults(data);
      } else {
        const res = await fetch(`/api/recall?q=${encodeURIComponent(q)}&k=5`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        renderRecallResults(data);
      }
    } catch (err) {
      elSearchResults.innerHTML = `<div class="empty-state small" style="color:#fca5a5">Error: ${escapeHtml(err.message)}</div>`;
    }
  }

  function renderDecisionCard(d, opts) {
    const isSuperseded = !d.active;
    const scoreBadge =
      typeof d.score === "number"
        ? `<span class="score-pill">score ${d.score.toFixed(4)}</span>`
        : "";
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
      .map((c) => `<span>commit:${escapeHtml(c.sha.slice(0, 7))}</span>`)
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
        <span>recall_decisions("${escapeHtml(data.query)}")</span>
        <span>${escapeHtml(data.backend || "vector")} · ${escapeHtml(data.embedder || "")}</span>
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
    const commitsHtml = commits.length
      ? `<div class="why-subheading">Commits (${commits.length})</div>` +
        commits
          .map(
            (cm) => `
              <div class="result-card">
                <div class="result-card-head">
                  <strong class="task-id">${escapeHtml(cm.sha.slice(0, 8))}</strong>
                  <span class="panel-meta">${escapeHtml(cm.task_id || "")} ${escapeHtml(cm.agent ? "· " + cm.agent : "")}</span>
                </div>
                <div class="result-rationale" style="margin-bottom:0">${escapeHtml(cm.message)}</div>
              </div>
            `
          )
          .join("")
      : "";

    elSearchResults.innerHTML = header + claimHtml + directHtml + relatedHtml + commitsHtml;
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
    setOnlineStatus(true);
  }

  async function pollEvents() {
    try {
      const url = state.initialEventsLoaded
        ? `/api/events?since=${encodeURIComponent(state.latestSeq)}`
        : `/api/events?limit=100`;
      const res = await fetch(url);
      if (!res.ok) throw new Error(`events HTTP ${res.status}`);
      const data = await res.json();
      setOnlineStatus(true);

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
        if (state.events.length > 250) {
          state.events = state.events.slice(-250);
        }
        state.latestSeq = Math.max(state.latestSeq, data.latest_seq || 0);
        renderEventsFeed();
      }

      // Immediately refresh snapshot when new events arrive, or every 3s as heartbeat
      if (gotNew || Date.now() - state.lastSnapshotFetch > 3000) {
        await fetchSnapshot();
      }
    } catch (_err) {
      setOnlineStatus(false);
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
    });
  });

  elQuickChips.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const q = chip.getAttribute("data-query");
      if (q) runSearch(q, "auto");
    });
  });

  elBtnLabels.addEventListener("click", () => {
    state.showEdgeLabels = !state.showEdgeLabels;
    elBtnLabels.textContent = `Labels: ${state.showEdgeLabels ? "On" : "Off"}`;
  });

  elBtnFit.addEventListener("click", () => {
    fitGraphToView();
  });

  elBtnReset.addEventListener("click", () => {
    for (const node of graph.nodes.values()) {
      node.pinned = false;
    }
    graph.alpha = 0.85;
    for (let i = 0; i < 60; i++) stepPhysics(0.7);
    fitGraphToView();
  });

  window.addEventListener("resize", () => {
    resizeCanvas();
  });

  // Boot sequence
  resizeCanvas();
  window.requestAnimationFrame(animationLoop);

  fetchSnapshot()
    .then(() => pollEvents())
    .catch(() => setOnlineStatus(false));

  window.setInterval(pollEvents, 1000);
})();
