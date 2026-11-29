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
  const POLL_INTERVAL_MS = IS_DEMO_MODE ? 500 : 1000;

  // ---- Application State ----
  const state = {
    snapshot: null,
    events: [],
    latestSeq: 0,
    initialEventsLoaded: false,
    searchMode: "auto",
    searchSequence: 0,
    codePath: null,
    showEdgeLabels: false,
    selectedNodeId: null,
    selectedContractEdgeId: null,
    hoveredNodeId: null,
    hoveredEdgeId: null,
    activeConflicts: [], // { agent, holder, path, taskId, until, startedAt }
    pulseNodes: new Map(), // nodeId -> { color, startedAt, duration, until }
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
  const elGraphStage = document.getElementById("graph-stage");
  const elGraphBanner = document.getElementById("graph-banner");
  const elGraphTooltip = document.getElementById("graph-tooltip");
  const elNodeInspector = document.getElementById("node-inspector");
  const elBtnLabels = document.getElementById("btn-labels");
  const elBtnFit = document.getElementById("btn-fit");
  const elBtnReset = document.getElementById("btn-reset");
  const elDemoCaptionBar = document.getElementById("demo-caption-bar");
  const elDemoCaptionText = document.getElementById("demo-caption-text");

  const ctx = elCanvas.getContext("2d");

  // ---- Force-Directed Graph Engine (Vanilla Canvas 2D) ----
  const graph = {
    nodes: new Map(), // id -> { id, kind, label, sublabel, x, y, homeX, homeY, vx, vy, radius, pinned, data }
    edges: [], // { id, type, source, target, color, dashed, weight, data }
    width: 800,
    height: 600,
    camera: { x: 0, y: 0, zoom: 1 },
    userMovedCamera: false,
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
    if (!graph.userMovedCamera && graph.nodes.size > 0) {
      fitGraphToView();
    }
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
    const centered = total > 1 ? idx / (total - 1) - 0.5 : 0;
    const jitter = (deterministicAngle(id) / (Math.PI * 2) - 0.5) * 18;
    if (kind === "agent") {
      // Left column
      return { x: -375, y: -35 + centered * Math.min(340, Math.max(160, (total - 1) * 135)) };
    }
    if (kind === "task") {
      // Middle column (two gently staggered sub-lanes when many tasks)
      const colOffset = total > 5 ? (idx % 2 === 0 ? -42 : 42) : 0;
      return {
        x: -35 + colOffset,
        y: -55 + centered * Math.min(400, Math.max(180, (total - 1) * 64)),
      };
    }
    if (kind === "file") {
      // Right column
      return {
        x: 325 + (idx % 2 === 0 ? -16 : 16),
        y: -45 + centered * Math.min(430, Math.max(200, (total - 1) * 62)),
      };
    }
    if (kind === "symbol") return { x: 65, y: centered * 360 };
    if (kind === "interface") return { x: centered * 460, y: -290 };
    // Decisions along the bottom row
    return {
      x: 20 + centered * Math.min(540, Math.max(180, (total - 1) * 125)) + jitter * 0.4,
      y: 275 + (idx % 2 === 0 ? -12 : 12),
    };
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

    const fileSet = new Set();
    for (const c of claims) fileSet.add(c.path);
    for (const t of tasks) (t.touches || []).forEach((p) => fileSet.add(p));
    for (const d of decisions) (d.about_paths || []).forEach((p) => fileSet.add(p));
    const pathNodes = state.codePath?.nodes || [];
    const pathIds = new Set(pathNodes.map(n => `${n.kind}:${n.id}`));
    for (const n of pathNodes) {
      if (n.kind === "file") fileSet.add(n.path);
    }
    const files = Array.from(fileSet).sort();

    let addedNodes = 0;

    function upsertNode(id, kind, label, sublabel, radius, data, idx, total) {
      const home = seedPosition(kind, id, idx, total);
      const prev = graph.nodes.get(id);
      if (prev) {
        prev.label = label;
        prev.sublabel = sublabel;
        prev.radius = radius;
        prev.data = data;
        prev.homeX = home.x;
        prev.homeY = home.y;
        nextNodes.set(id, prev);
      } else {
        addedNodes += 1;
        nextNodes.set(id, {
          id,
          kind,
          label,
          sublabel,
          x: home.x,
          y: home.y,
          homeX: home.x,
          homeY: home.y,
          vx: 0,
          vy: 0,
          radius,
          pinned: false,
          data,
        });
        graph.alpha = Math.max(graph.alpha, 0.5);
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

    const symbols = pathNodes.filter(n => n.kind === "symbol");
    symbols.forEach((n, i) => {
      upsertNode(`symbol:${n.id}`, "symbol", n.id.slice(n.path.length + 2), n.id, 17, n, i, symbols.length);
    });
    for (const n of nextNodes.values()) n.onPath = pathIds.has(n.id);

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

    for (const link of snap.imports || []) {
      nextEdges.push({
        id: `imports:${link.source}->${link.target}`,
        type: "IMPORTS",
        source: `file:${link.source}`,
        target: `file:${link.target}`,
        color: "#65c9bd",
        weight: 0.6,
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
      edge.color = "#38bdf8";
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

    const interfaces = snap.interfaces || [];
    const conflicts = new Map((snap.contract_conflicts || []).map((c) => [
      JSON.stringify([c.interface, c.consumer_task]), c,
    ]));
    interfaces.forEach((iface, i) => {
      const target = `interface:${iface.name}`;
      upsertNode(target, "interface", iface.name, "", 18, iface, i, interfaces.length);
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
          color: conflict ? "#f87171" : "#a5b4fc", dashed: d.kind === "REQUIRES",
          data: d, conflict, label,
        });
      }
    });

    const hadNodes = graph.nodes.size > 0;
    const prevEdgeKeys = new Set(graph.edges.map((e) => e.id));
    const edgesChanged =
      nextEdges.length !== graph.edges.length || nextEdges.some((e) => !prevEdgeKeys.has(e.id));

    graph.nodes = nextNodes;
    graph.edges = nextEdges;
    if (state.selectedContractEdgeId) {
      const selected = nextEdges.find((edge) => edge.id === state.selectedContractEdgeId);
      if (selected) selectContractEdge(selected);
      else closeInspector();
    } else if (graph.nodes.get(state.selectedNodeId)?.kind === "interface") {
      selectNode(graph.nodes.get(state.selectedNodeId));
    }

    if (!hadNodes && nextNodes.size > 0) {
      // Pre-warm physics so initial view opens already well-laid-out
      for (let i = 0; i < 180; i++) stepPhysics(0.85);
      fitGraphToView();
      graph.needsFit = false;
      graph.alpha = 0.16;
    } else if (addedNodes > 0 || edgesChanged) {
      for (let i = 0; i < 35; i++) stepPhysics(0.45);
      graph.alpha = Math.max(graph.alpha, 0.32);
      if (!graph.userMovedCamera) {
        fitGraphToView();
      }
    }
  }

  function nodeHalfExtents(node) {
    if (node.kind === "interface") return { hx: 85, hy: 16 };
    if (node.kind === "file" || node.kind === "symbol") return { hx: 72, hy: 18 };
    if (node.kind === "task") return { hx: 42, hy: 20 };
    if (node.kind === "decision") return { hx: 26, hy: 26 };
    return { hx: node.radius + 8, hy: node.radius + 8 };
  }

  function stepPhysics(coolingOverride) {
    const nodes = Array.from(graph.nodes.values());
    const n = nodes.length;
    if (n === 0) return;

    const alpha = coolingOverride != null ? coolingOverride : graph.alpha;
    if (alpha < 0.008 && !graph.draggingNode) return;

    const REPULSION = 21000;
    const DAMPING = 0.8;

    // Strong pairwise repulsion + rectangular box separation for crisp spacing
    for (let i = 0; i < n; i++) {
      const a = nodes[i];
      const ea = nodeHalfExtents(a);
      for (let j = i + 1; j < n; j++) {
        const b = nodes[j];
        const eb = nodeHalfExtents(b);
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distSq = dx * dx + dy * dy;
        if (distSq < 1) {
          dx = 0.7;
          dy = 0.7;
          distSq = 0.98;
        }
        const dist = Math.sqrt(distSq);
        const minGap = a.radius + b.radius + 64;
        let force = REPULSION / distSq;
        if (dist < minGap) {
          force += (minGap - dist) * 0.65;
        }
        let fx = (dx / dist) * force * alpha;
        let fy = (dy / dist) * force * alpha;

        // Extra axis-aligned padding so wide file/task pills never touch
        const padX = ea.hx + eb.hx + 18;
        const padY = ea.hy + eb.hy + 18;
        const overlapX = padX - Math.abs(dx);
        const overlapY = padY - Math.abs(dy);
        if (overlapX > 0 && overlapY > 0) {
          if (overlapY < overlapX) {
            const pushY = (dy >= 0 ? 1 : -1) * overlapY * 0.34 * alpha;
            fy += pushY;
          } else {
            const pushX = (dx >= 0 ? 1 : -1) * overlapX * 0.24 * alpha;
            fx += pushX;
          }
        }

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

    // Spring forces along edges (rest lengths matched to column layout)
    for (const edge of graph.edges) {
      const src = graph.nodes.get(edge.source);
      const dst = graph.nodes.get(edge.target);
      if (!src || !dst) continue;
      const dx = dst.x - src.x;
      const dy = dst.y - src.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      let rest = 200;
      let springScale = 0.55;
      if (edge.type === "CLAIMS") {
        rest = 310;
        springScale = 0.32;
      } else if (edge.type === "ASSIGNED_TO") {
        rest = 240;
        springScale = 0.45;
      } else if (edge.type === "DEPENDS_ON") {
        rest = 115;
        springScale = 0.62;
      } else if (edge.type === "SUPERSEDES") {
        rest = 115;
        springScale = 0.78;
      } else if (edge.type === "ABOUT") {
        rest = 225;
        springScale = 0.36;
      } else if (edge.type === "TOUCHES") {
        rest = 260;
        springScale = 0.18;
      }

      const k = 0.022 * springScale * (edge.weight || 1);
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

    // Column hints: agents left, tasks middle, files right, decisions bottom
    for (const node of nodes) {
      if (node.pinned || node === graph.draggingNode) {
        node.vx = 0;
        node.vy = 0;
        continue;
      }
      const hx = typeof node.homeX === "number" ? node.homeX : 0;
      const hy = typeof node.homeY === "number" ? node.homeY : 0;
      if (node.kind === "decision") {
        node.vx += (hx - node.x) * 0.018 * alpha;
        node.vy += (hy - node.y) * 0.068 * alpha;
      } else {
        node.vx += (hx - node.x) * 0.062 * alpha;
        node.vy += (hy - node.y) * 0.016 * alpha;
      }

      node.vx *= DAMPING;
      node.vy *= DAMPING;
      const maxStep = 14;
      node.vx = Math.max(-maxStep, Math.min(maxStep, node.vx));
      node.vy = Math.max(-maxStep, Math.min(maxStep, node.vy));
      node.x += node.vx;
      node.y += node.vy;
    }

    if (coolingOverride == null) {
      graph.alpha = Math.max(0.004, graph.alpha * 0.99);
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
      const ext = nodeHalfExtents(n);
      minX = Math.min(minX, n.x - ext.hx - 18);
      maxX = Math.max(maxX, n.x + ext.hx + 18);
      minY = Math.min(minY, n.y - ext.hy - 18);
      maxY = Math.max(maxY, n.y + ext.hy + 18);
    }
    const spanX = Math.max(260, maxX - minX);
    const spanY = Math.max(220, maxY - minY);
    const padW = Math.max(56, graph.width * 0.06);
    const padH = Math.max(64, graph.height * 0.08);
    const zoom = Math.min(
      1.25,
      Math.max(0.42, Math.min((graph.width - padW) / spanX, (graph.height - padH) / spanY))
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

  function placeConflictLabel(edge, hx, hy) {
    const src = graph.nodes.get(edge.source);
    const dst = graph.nodes.get(edge.target);
    // Prefer the midpoint, then slide toward either endpoint on crowded graphs.
    for (const t of [0.5, 0.35, 0.65, 0.2, 0.8]) {
      const x = src.x + (dst.x - src.x) * t;
      const y = src.y + (dst.y - src.y) * t;
      let clear = true;
      for (const node of graph.nodes.values()) {
        const ext = nodeHalfExtents(node);
        if (Math.abs(x - node.x) < hx + ext.hx && Math.abs(y - node.y) < hy + ext.hy + 8) {
          clear = false;
          break;
        }
      }
      if (clear) return { x, y, hx, hy };
    }
    return { x: (src.x + dst.x) / 2, y: (src.y + dst.y) / 2, hx, hy };
  }

  function drawEdgeLabel(item) {
    ctx.save();
    ctx.font = item.highlighted
      ? "700 9px ui-monospace, SFMono-Regular, Menlo, monospace"
      : "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    if (item.edge.conflict) {
      ctx.font = `700 ${Math.max(10, 10 / graph.camera.zoom)}px ui-monospace, monospace`;
    }
    const text = item.edge.label || item.edge.type;
    const tw = ctx.measureText(text).width;
    ctx.fillStyle = item.highlighted ? "rgba(15, 23, 42, 0.95)" : "rgba(11, 16, 25, 0.86)";
    const height = item.edge.conflict ? Math.max(16, 16 / graph.camera.zoom) : 14;
    if (item.edge.conflict) {
      item.edge.labelBounds = placeConflictLabel(item.edge, tw / 2 + 5, height / 2);
      item.mx = item.edge.labelBounds.x;
      item.my = item.edge.labelBounds.y;
    }
    drawRoundedRect(item.mx - tw / 2 - 5, item.my - height / 2, tw + 10, height, 4);
    ctx.fill();
    if (item.highlighted) {
      ctx.strokeStyle = item.edge.color;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.fillStyle =
      item.edge.type === "SUPERSEDES"
        ? "#fca5a5"
        : item.highlighted
        ? "#f8fafc"
        : "#94a3b8";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, item.mx, item.my);
    ctx.restore();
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

    // 1. Draw regular edges (collect labels to render cleanly on top of lines)
    const labelsToDraw = [];
    for (const edge of graph.edges) {
      const src = graph.nodes.get(edge.source);
      const dst = graph.nodes.get(edge.target);
      if (!src || !dst) continue;

      const isConflictHeldEdge =
        edge.type === "CLAIMS" && conflictedFiles.has(edge.target);
      const isEdgeHovered = state.hoveredEdgeId === edge.id;
      const isNodeHoverIncident = Boolean(
        state.hoveredNodeId &&
          (edge.source === state.hoveredNodeId || edge.target === state.hoveredNodeId)
      );
      const isHighlighted = edge.onPath || isEdgeHovered || isNodeHoverIncident || Boolean(edge.conflict);
      const flashMix = isConflictHeldEdge ? 0.5 + 0.5 * Math.sin(nowMs / 100) : 0;

      ctx.save();
      ctx.beginPath();
      if (edge.dashed) ctx.setLineDash([5, 4]);
      if (isConflictHeldEdge) {
        ctx.strokeStyle = flashMix > 0.4 ? "#ef4444" : edge.color;
        ctx.lineWidth = 2.6 + flashMix * 1.6;
      } else {
        ctx.strokeStyle = edge.color;
        const baseWidth = edge.type === "CLAIMS" ? 2.4 : edge.subtle ? 1.0 : 1.5;
        ctx.lineWidth = isHighlighted ? baseWidth + 1.0 : baseWidth;
        ctx.globalAlpha = isHighlighted
          ? 1.0
          : edge.subtle
          ? 0.36
          : edge.type === "CLAIMS"
          ? 0.9
          : 0.7;
      }
      ctx.moveTo(src.x, src.y);
      ctx.lineTo(dst.x, dst.y);
      ctx.stroke();
      ctx.restore();

      if (!edge.subtle || isHighlighted) {
        const angle = Math.atan2(dst.y - src.y, dst.x - src.x);
        const padEnd = dst.kind === "interface"
          ? Math.min(85 / Math.abs(Math.cos(angle)), 13 / Math.abs(Math.sin(angle))) + 2
          : dst.radius + 7;
        drawArrowHead(
          src.x,
          src.y,
          dst.x,
          dst.y,
          padEnd,
          isConflictHeldEdge && flashMix > 0.4 ? "#ef4444" : edge.color,
          isHighlighted ? 8.5 : 7.5
        );
      }

      const shouldShowLabel =
        edge.onPath || edge.conflict || (state.showEdgeLabels && !edge.subtle) || isEdgeHovered || (isNodeHoverIncident && !edge.subtle);
      if (shouldShowLabel) {
        labelsToDraw.push({
          edge,
          mx: (src.x + dst.x) / 2,
          my: (src.y + dst.y) / 2,
          highlighted: isHighlighted,
        });
      }
    }

    for (const item of labelsToDraw) {
      if (!item.edge.conflict) drawEdgeLabel(item);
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

      // Optional live event highlight halo (2s crisp rhythmic pulse)
      if (pulse) {
        const duration = pulse.duration || 2000;
        const elapsed = Math.max(0, nowMs - (pulse.startedAt != null ? pulse.startedAt : pulse.until - duration));
        const progress = Math.min(1, elapsed / duration);
        const fade = 1 - progress;
        const wave = (progress * 2) % 1;

        ctx.save();
        // Soft ambient glow ring
        ctx.strokeStyle = pulse.color;
        ctx.globalAlpha = Math.max(0.15, fade * 0.9);
        ctx.lineWidth = 3.2;
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.radius + 8 + wave * 20, 0, Math.PI * 2);
        ctx.stroke();

        // Inner bright halo
        ctx.fillStyle = pulse.color;
        ctx.globalAlpha = fade * (0.22 + 0.12 * Math.sin(elapsed / 120));
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.radius + 12, 0, Math.PI * 2);
        ctx.fill();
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
      } else if (node.kind === "interface") {
        ctx.save();
        ctx.fillStyle = "#20213a";
        ctx.strokeStyle = isSelected || isHovered ? "#ffffff" : "#a5b4fc";
        ctx.lineWidth = 2;
        drawRoundedRect(node.x - 85, node.y - 13, 170, 26, 13);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = "#e0e7ff";
        ctx.font = "600 10px ui-monospace, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        const name = node.label.length > 24 ? node.label.slice(0, 23) + "…" : node.label;
        ctx.fillText(name, node.x, node.y);
        ctx.restore();
      } else if (node.kind === "file" || node.kind === "symbol") {
        const claim = node.data.claim;
        const conflictFlash = isConflictFile ? 0.5 + 0.5 * Math.sin(nowMs / 95) : 0;
        const border = isConflictFile
          ? conflictFlash > 0.45
            ? "#ff4d4f"
            : "#fca5a5"
          : claim
          ? agentColor(claim.agent)
          : "#475569";
        const bg = isConflictFile
          ? conflictFlash > 0.45
            ? "#7f1d1d"
            : "#450a0a"
          : claim
          ? "#162033"
          : "#111827";

        ctx.save();
        ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const labelText = node.label.length > 23 ? node.label.slice(0, 22) + "…" : node.label;
        const w = Math.max(66, Math.min(144, ctx.measureText(labelText).width + 18));
        const h = 24;

        ctx.fillStyle = bg;
        ctx.strokeStyle = isSelected || isHovered ? "#ffffff" : border;
        if (node.onPath) ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = node.onPath ? 3 : isConflictFile ? 2.6 + conflictFlash * 1.2 : claim ? 2 : 1.3;
        if (isConflictFile) {
          ctx.shadowColor = "#ef4444";
          ctx.shadowBlur = 14 + conflictFlash * 14;
        }
        drawRoundedRect(node.x - w / 2, node.y - h / 2, w, h, 5);
        ctx.fill();
        ctx.stroke();

        ctx.shadowBlur = 0;
        ctx.fillStyle = isConflictFile ? "#ffffff" : claim ? "#f1f5f9" : "#94a3b8";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(labelText, node.x, node.y);
        ctx.restore();
      } else if (node.kind === "decision") {
        const isActive = Boolean(node.data.active);
        const displayLabel =
          node.label.length > 6 ? `${node.label.slice(0, 6)}` : node.label;
        ctx.save();
        ctx.font = "700 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const tw = ctx.measureText(displayLabel).width;
        const ry = node.radius + 3;
        const rx = Math.max(ry, tw / 2 + 12);

        ctx.beginPath();
        ctx.moveTo(node.x, node.y - ry);
        ctx.lineTo(node.x + rx, node.y);
        ctx.lineTo(node.x, node.y + ry);
        ctx.lineTo(node.x - rx, node.y);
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
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(displayLabel, node.x, node.y);

        // Strikethrough on superseded decision label
        if (!isActive) {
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

    // Keep actionable conflict labels visible and clickable even in a dense cluster.
    for (const item of labelsToDraw) {
      if (item.edge.conflict) drawEdgeLabel(item);
    }
    ctx.restore();
  }

  function conflictLabelAt(pt) {
    return graph.edges.findLast((edge) => {
      const bounds = edge.labelBounds;
      return bounds && Math.abs(pt.x - bounds.x) <= bounds.hx && Math.abs(pt.y - bounds.y) <= bounds.hy;
    });
  }

  function findNodeAtScreen(sx, sy) {
    const pt = screenToWorld(sx, sy);
    if (conflictLabelAt(pt)) return null;
    let best = null;
    let bestDist = Infinity;
    for (const node of graph.nodes.values()) {
      const hitR = node.kind === "file" ? 36 : node.kind === "task" ? 34 : node.radius + 6;
      const dx = pt.x - node.x;
      const dy = pt.y - node.y;
      if (node.kind === "interface" && Math.abs(dx) <= 85 && Math.abs(dy) <= 13) return node;
      const d = Math.sqrt(dx * dx + dy * dy);
      if (d <= hitR && d < bestDist) {
        best = node;
        bestDist = d;
      }
    }
    return best;
  }

  function pointToSegmentDist(px, py, x1, y1, x2, y2) {
    const vx = x2 - x1;
    const vy = y2 - y1;
    const lenSq = vx * vx + vy * vy;
    if (lenSq < 1e-6) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * vx + (py - y1) * vy) / lenSq));
    return Math.hypot(px - (x1 + t * vx), py - (y1 + t * vy));
  }

  function findEdgeAtScreen(sx, sy) {
    const pt = screenToWorld(sx, sy);
    const label = conflictLabelAt(pt);
    if (label) return label;
    const maxDist = 11 / Math.max(0.4, graph.camera.zoom);
    let best = null;
    let bestDist = Infinity;
    for (const edge of graph.edges) {
      const src = graph.nodes.get(edge.source);
      const dst = graph.nodes.get(edge.target);
      if (!src || !dst) continue;
      const d = pointToSegmentDist(pt.x, pt.y, src.x, src.y, dst.x, dst.y);
      const weightedDist = edge.conflict ? d - 2 : edge.subtle ? d + 3 : d;
      if (d <= maxDist && weightedDist < bestDist) {
        best = edge;
        bestDist = weightedDist;
      }
    }
    return best;
  }

  function showEdgeTooltip(edge, sx, sy) {
    const src = graph.nodes.get(edge.source);
    const dst = graph.nodes.get(edge.target);
    const fromLabel = src ? src.label : edge.source;
    const toLabel = dst ? dst.label : edge.target;
    elGraphTooltip.innerHTML = `<strong>${escapeHtml(edge.type)}</strong><br/><code>${escapeHtml(fromLabel)}</code> &rarr; <code>${escapeHtml(toLabel)}</code>`;
    elGraphTooltip.classList.remove("hidden");
    const left = Math.min(graph.width - 260, Math.max(10, sx + 14));
    const top = Math.min(graph.height - 90, Math.max(10, sy + 14));
    elGraphTooltip.style.left = `${left}px`;
    elGraphTooltip.style.top = `${top}px`;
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
        graph.userMovedCamera = true;
      }
      return;
    }

    if (sx >= 0 && sy >= 0 && sx <= rect.width && sy <= rect.height) {
      const hit = findNodeAtScreen(sx, sy);
      if (hit) {
        state.hoveredNodeId = hit.id;
        state.hoveredEdgeId = null;
        elCanvas.style.cursor = "pointer";
        showTooltip(hit, sx, sy);
      } else {
        state.hoveredNodeId = null;
        const edgeHit = findEdgeAtScreen(sx, sy);
        state.hoveredEdgeId = edgeHit ? edgeHit.id : null;
        elCanvas.style.cursor = edgeHit ? "pointer" : "grab";
        if (edgeHit) {
          showEdgeTooltip(edgeHit, sx, sy);
        } else {
          elGraphTooltip.classList.add("hidden");
        }
      }
    } else {
      state.hoveredNodeId = null;
      state.hoveredEdgeId = null;
      elGraphTooltip.classList.add("hidden");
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
        const edge = findEdgeAtScreen(sx, sy);
        if (edge?.type === "REQUIRES" || edge?.type === "PROVIDES") selectContractEdge(edge);
        else closeInspector();
      }
    }
  });

  elCanvas.addEventListener(
    "wheel",
    (ev) => {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 0.89;
      graph.camera.zoom = Math.max(0.35, Math.min(2.6, graph.camera.zoom * factor));
      graph.userMovedCamera = true;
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
    } else if (node.kind === "symbol") {
      html = `<strong>Symbol</strong><br/><code>${escapeHtml(node.data.id)}</code>`;
    } else if (node.kind === "interface") {
      html = `<strong>Interface</strong><br/><code>${escapeHtml(node.label)}</code>`;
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
    state.selectedContractEdgeId = null;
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
      if (!node.onPath) runSearch(node.data.path, "why");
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
                <span class="agent-name" title="Last seen: ${escapeHtml(a.last_seen || "unknown")}">${escapeHtml(a.name)}</span>
                ${a.stale ? '<span class="status-pill status-stale">stale</span>' : ""}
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
            pulseNode(node.id, "#38bdf8", 2000);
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
          pulseNode(node.id, "#38bdf8", 2000);
          selectNode(node);
        }
      });
    });
  }

  // ---- Activity Feed Rendering & Live Event Effects ----
  const FEED_KIND_COLORS = {
    claim: "#34d399",
    conflict: "#ef4444",
    contract: "#a5b4fc",
    release: "#94a3b8",
    reclaim: "#fbbf24",
    decision: "#c084fc",
    handoff: "#38bdf8",
    commit: "#60a5fa",
    task: "#fbbf24",
  };

  function pulseNode(nodeId, color, durationMs = 2000) {
    if (!nodeId) return;
    const now = performance.now();
    state.pulseNodes.set(nodeId, {
      color,
      startedAt: now,
      duration: durationMs,
      until: now + durationMs,
    });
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
        const color = FEED_KIND_COLORS[kind] || "#64748b";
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
        pulseNode(`file:${path}`, "#ef4444", 3500);
      }
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "#ef4444", 2000);
      if (d.holder) pulseNode(`agent:${d.holder}`, "#ef4444", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "#ef4444", 2000);
      showGraphBanner("conflict", `CONFLICT: ${ev.summary}`, 5500);
    } else if (ev.kind === "handoff") {
      if (d.from_agent) pulseNode(`agent:${d.from_agent}`, "#f87171", 2000);
      if (d.to_agent) pulseNode(`agent:${d.to_agent}`, "#38bdf8", 2000);
      for (const tid of d.tasks || []) {
        pulseNode(`task:${tid}`, "#38bdf8", 2000);
      }
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, "#38bdf8", 2000);
      }
      showGraphBanner("handoff", `HANDOFF: ${ev.summary}`, 4800);
    } else if (ev.kind === "decision") {
      if (d.decision_id) pulseNode(`decision:${d.decision_id}`, "#c084fc", 2000);
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "#c084fc", 2000);
      for (const path of d.about_paths || []) {
        pulseNode(`file:${path}`, "#2dd4bf", 2000);
      }
      if (d.about_task) pulseNode(`task:${d.about_task}`, "#2dd4bf", 2000);
      if (d.supersedes) pulseNode(`decision:${d.supersedes}`, "#f87171", 2000);
      showGraphBanner("decision", `DECISION: ${ev.summary}`, 4500);
    } else if (ev.kind === "claim") {
      const col = agentColor(ev.agent);
      if (ev.agent) pulseNode(`agent:${ev.agent}`, col, 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, col, 2000);
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, col, 2000);
      }
    } else if (ev.kind === "release") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "#94a3b8", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "#94a3b8", 2000);
      for (const path of d.paths || []) {
        pulseNode(`file:${path}`, "#94a3b8", 2000);
      }
    } else if (ev.kind === "task") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "#fbbf24", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "#fbbf24", 2000);
    } else if (ev.kind === "commit") {
      if (ev.agent) pulseNode(`agent:${ev.agent}`, "#60a5fa", 2000);
      if (d.task_id) pulseNode(`task:${d.task_id}`, "#60a5fa", 2000);
      for (const path of d.files || []) {
        pulseNode(`file:${path}`, "#60a5fa", 2000);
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

  async function runSearch(rawQuery, forcedMode) {
    const q = (rawQuery != null ? rawQuery : elSearchInput.value).trim();
    if (!q) return;
    elSearchInput.value = q;

    const mode = forcedMode || state.searchMode;
    const useWhy = mode === "why" || (mode === "auto" && looksLikeFilePath(q));

    const sequence = ++state.searchSequence;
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
    if (route === state.codePath) return;
    state.codePath = route;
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
    const sections = [
      ["Active claims", data.claims.map(c => `${c.path} — ${c.agent}${c.task_id ? " · " + c.task_id : ""}`)],
      ["In progress", data.tasks.map(t => `${t.path} — ${t.agent} · ${t.task_id}`)],
      ["Dependents", data.dependents.map(h => `${h.depth} hop${h.depth === 1 ? "" : "s"} · ${h.id} · ${h.confidence}`)],
      ["Decisions", data.decisions.map(d => `${d.id} · ${d.about} — ${d.summary}`)],
    ];
    elSearchResults.innerHTML = sections.map(([label, rows]) =>
      `<div class="why-subheading">${label} (${rows.length})</div>` +
      rows.map(row => `<div class="result-card">${escapeHtml(row)}</div>`).join("")
    ).join("");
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
    setOnlineStatus(true);
  }

  function updateDemoCaption(text, seq) {
    if (!IS_DEMO_MODE || !elDemoCaptionBar || !elDemoCaptionText) return;
    const cleaned = typeof text === "string" ? text.trim() : "";
    const wasHidden = elDemoCaptionBar.classList.contains("hidden");
    const changed = cleaned !== state.captionText || (typeof seq === "number" && seq !== state.captionSeq);
    state.captionText = cleaned;
    if (typeof seq === "number") state.captionSeq = seq;

    if (!cleaned) {
      elDemoCaptionBar.classList.add("hidden");
      if (!wasHidden) resizeCanvas();
      return;
    }

    elDemoCaptionBar.classList.remove("hidden");
    if (changed) {
      elDemoCaptionText.textContent = cleaned;
      elDemoCaptionText.classList.remove("caption-pop");
      void elDemoCaptionText.offsetWidth;
      elDemoCaptionText.classList.add("caption-pop");
    }
    if (wasHidden) {
      window.requestAnimationFrame(() => resizeCanvas());
    }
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
      ++state.searchSequence;
      highlightPath(null);
      elSearchResults.replaceChildren();
      const isPath = state.searchMode === "path";
      elPathTarget.hidden = !isPath;
      elPathTarget.required = isPath;
      elSearchInput.placeholder = isPath ? "Source file or symbol" : "File path, symbol, or question";
      elSearchInput.setAttribute("aria-label", elSearchInput.placeholder);
      elSearchInput.focus();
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
    elBtnLabels.classList.toggle("active", state.showEdgeLabels);
  });

  elBtnFit.addEventListener("click", () => {
    graph.userMovedCamera = false;
    fitGraphToView();
  });

  elBtnReset.addEventListener("click", () => {
    graph.userMovedCamera = false;
    for (const node of graph.nodes.values()) {
      node.pinned = false;
      if (typeof node.homeX === "number" && typeof node.homeY === "number") {
        node.x = node.homeX;
        node.y = node.homeY;
        node.vx = 0;
        node.vy = 0;
      }
    }
    graph.alpha = 0.85;
    for (let i = 0; i < 120; i++) stepPhysics(0.75);
    fitGraphToView();
  });

  window.addEventListener("resize", () => {
    resizeCanvas();
  });

  // Boot sequence
  if (IS_DEMO_MODE) {
    document.body.classList.add("demo-mode");
  }
  elBtnLabels.textContent = `Labels: ${state.showEdgeLabels ? "On" : "Off"}`;
  elBtnLabels.classList.toggle("active", state.showEdgeLabels);
  resizeCanvas();
  window.requestAnimationFrame(animationLoop);

  fetchSnapshot()
    .then(() => pollEvents())
    .catch(() => setOnlineStatus(false));

  window.setInterval(pollEvents, POLL_INTERVAL_MS);
})();
