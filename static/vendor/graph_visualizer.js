/**
 * graph_visualizer.js — High-Fidelity Offline Force-Directed Memory Graph Visualizer.
 * 
 * Part of KokertechAI Architecture V2 Web Dashboard (Sprint 15).
 * Pure vanilla JavaScript + HTML5 Canvas. Zero external dependencies. 100% offline.
 */

(function () {
    const NODE_COLORS = {
        concept: { fill: "#10B981", stroke: "#059669", text: "#A7F3D0", badgeText: "#09090B" },
        system: { fill: "#6366F1", stroke: "#4F46E5", text: "#C7D2FE", badgeText: "#FFFFFF" },
        entity: { fill: "#EC4899", stroke: "#DB2777", text: "#FBCFE8", badgeText: "#FFFFFF" },
        episodic: { fill: "#F59E0B", stroke: "#D97706", text: "#FDE68A", badgeText: "#09090B" },
        fact: { fill: "#3B82F6", stroke: "#2563EB", text: "#BFDBFE", badgeText: "#FFFFFF" },
        default: { fill: "#8B5CF6", stroke: "#7C3AED", text: "#DDD6FE", badgeText: "#FFFFFF" }
    };

    window.graphVisualizer = function () {
        return {
            loading: true,
            error: null,
            nodes: [],
            links: [],
            nodeMap: new Map(),
            activeTypes: ["concept", "system", "entity", "episodic", "fact"],
            selectedNode: null,
            selectedNodeNeighbors: [],
            zoom: 1.0,
            panX: 0,
            panY: 0,
            canvas: null,
            ctx: null,
            animId: null,
            _ac: null,
            draggingNode: null,
            isPanning: false,
            panStartX: 0,
            panStartY: 0,
            simRunning: true,
            settled: false,
            framesAtRest: 0,
            prefersReducedMotion: (typeof window !== "undefined" && window.matchMedia)
                ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
                : false,

            async initGraph() {
                if (window.__activeGraphViz && window.__activeGraphViz !== this && typeof window.__activeGraphViz.destroy === "function") {
                    window.__activeGraphViz.destroy();
                }
                if (this._ac) {
                    this._ac.abort();
                }
                this._ac = typeof AbortController === "function" ? new AbortController() : null;
                window.__activeGraphViz = this;

                this.canvas = document.getElementById("graph-canvas");
                if (!this.canvas) return;
                this.ctx = this.canvas.getContext("2d");
                this.resizeCanvas();
                const signalOpts = this._ac ? { signal: this._ac.signal } : undefined;
                window.addEventListener("resize", () => {
                    this.resizeCanvas();
                    this.render();
                }, signalOpts);
                document.addEventListener("visibilitychange", () => {
                    if (document.hidden) {
                        this.stopSimulation();
                    } else if (!this.settled) {
                        this.wakeSimulation();
                    } else {
                        this.render();
                    }
                }, signalOpts);

                this.bindEvents();
                await this.loadData();
                this.startSimulation();
            },

            destroy() {
                this.stopSimulation();
                if (this._ac) {
                    this._ac.abort();
                    this._ac = null;
                }
                if (window.__activeGraphViz === this) {
                    window.__activeGraphViz = null;
                }
            },

            async downloadCsv(url, filename) {
                try {
                    const resp = await fetch(url, { headers: this._authHeaders() });
                    if (!resp.ok) {
                        throw new Error("CSV export failed (HTTP " + resp.status + ")");
                    }
                    const blob = await resp.blob();
                    const blobUrl = URL.createObjectURL(blob);
                    const link = document.createElement("a");
                    link.href = blobUrl;
                    link.download = filename || "export.csv";
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                    setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
                } catch (err) {
                    this.error = "CSV export failed: " + (err && err.message ? err.message : String(err));
                }
            },

            resizeCanvas() {
                const container = this.canvas.parentElement;
                if (!container || !this.canvas) return;
                const rect = container.getBoundingClientRect();
                const dpr = window.devicePixelRatio || 1;
                this.canvas.width = (rect.width || 600) * dpr;
                this.canvas.height = (rect.height || 480) * dpr;
                this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            },

            _authHeaders() {
                const headers = {};
                try {
                    const token = (localStorage.getItem("kokertech_api_token") || "").trim();
                    if (token) {
                        headers["Authorization"] = "Bearer " + token;
                    }
                } catch (_) {
                    // localStorage unavailable
                }
                return headers;
            },

            async loadData() {
                this.loading = true;
                this.error = null;
                try {
                    const headers = this._authHeaders();
                    const [nResp, lResp] = await Promise.all([
                        fetch("/api/v2/graph/nodes?limit=120", { headers }),
                        fetch("/api/v2/graph/links?limit=250", { headers })
                    ]);
                    if (!nResp.ok) {
                        throw new Error("Nodes request failed (HTTP " + nResp.status + ")");
                    }
                    if (!lResp.ok) {
                        throw new Error("Links request failed (HTTP " + lResp.status + ")");
                    }
                    const [nRes, lRes] = await Promise.all([nResp.json(), lResp.json()]);
                    if (nRes && nRes.error) {
                        throw new Error(nRes.error);
                    }
                    if (lRes && lRes.error) {
                        throw new Error(lRes.error);
                    }

                    const rawNodes = nRes.nodes || [];
                    const rawLinks = lRes.links || [];

                    const width = (this.canvas.width / (window.devicePixelRatio || 1)) || 600;
                    const height = (this.canvas.height / (window.devicePixelRatio || 1)) || 480;
                    const cx = width / 2;
                    const cy = height / 2;

                    this.nodeMap.clear();
                    this.nodes = rawNodes.map((n, i) => {
                        const angle = (i / Math.max(1, rawNodes.length)) * 2 * Math.PI;
                        const dist = 60 + Math.random() * (Math.min(width, height) * 0.35);
                        const node = {
                            id: n.id,
                            content: n.content || "Empty Node",
                            node_type: (n.node_type || "concept").toLowerCase(),
                            importance: Number(n.importance || 5),
                            x: cx + Math.cos(angle) * dist,
                            y: cy + Math.sin(angle) * dist,
                            vx: 0,
                            vy: 0,
                            radius: 12 + Math.min(Number(n.importance || 5) * 1.5, 14)
                        };
                        this.nodeMap.set(node.id, node);
                        return node;
                    });

                    this.links = rawLinks.map(l => ({
                        id: l.id,
                        sourceId: l.source_id,
                        targetId: l.target_id,
                        relation_type: l.relation_type || "RELATES_TO",
                        weight: Number(l.weight || 1.0)
                    })).filter(l => this.nodeMap.has(l.sourceId) && this.nodeMap.has(l.targetId));

                    if (this.nodes.length > 0 && !this.selectedNode) {
                        this.selectNode(this.nodes[0]);
                    }
                } catch (err) {
                    this.error = "Failed to load graph data: " + err.message;
                } finally {
                    this.loading = false;
                }
            },

            isTypeVisible(type) {
                return this.activeTypes.includes((type || "").toLowerCase());
            },

            toggleType(type) {
                const t = type.toLowerCase();
                const idx = this.activeTypes.indexOf(t);
                if (idx >= 0) {
                    if (this.activeTypes.length > 1) {
                        this.activeTypes.splice(idx, 1);
                    }
                } else {
                    this.activeTypes.push(t);
                }
                this.wakeSimulation();
            },

            typeBadgeClass(type) {
                const t = (type || "").toLowerCase();
                if (t === "concept") return "bg-emerald-500/20 text-emerald-400 border border-emerald-500/40";
                if (t === "system") return "bg-indigo-500/20 text-indigo-400 border border-indigo-500/40";
                if (t === "entity") return "bg-pink-500/20 text-pink-400 border border-pink-500/40";
                if (t === "episodic") return "bg-amber-500/20 text-amber-400 border border-amber-500/40";
                return "bg-blue-500/20 text-blue-400 border border-blue-500/40";
            },

            selectNode(node) {
                this.selectedNode = node;
                if (!node) {
                    this.selectedNodeNeighbors = [];
                    return;
                }
                this.selectedNodeNeighbors = this.links.filter(
                    l => l.sourceId === node.id || l.targetId === node.id
                );
            },

            stopSimulation() {
                this.simRunning = false;
                if (this.animId) {
                    cancelAnimationFrame(this.animId);
                    this.animId = null;
                }
            },

            wakeSimulation() {
                this.settled = false;
                this.framesAtRest = 0;
                if (this.prefersReducedMotion) {
                    this.render();
                    return;
                }
                if (!this.animId && !document.hidden) {
                    this.startSimulation();
                } else {
                    this.render();
                }
            },

            startSimulation() {
                this.stopSimulation();
                if (this.prefersReducedMotion) {
                    for (let i = 0; i < 60; i++) {
                        if (this.tickPhysics() < 0.05) break;
                    }
                    this.settled = true;
                    this.render();
                    return;
                }
                if (document.hidden) {
                    return;
                }
                this.simRunning = true;
                this.settled = false;
                this.framesAtRest = 0;
                const loop = () => {
                    if (!this.canvas || !this.canvas.isConnected) {
                        this.stopSimulation();
                        return;
                    }
                    if (!this.simRunning || document.hidden) {
                        this.animId = null;
                        return;
                    }
                    const totalMovement = this.tickPhysics();
                    this.render();
                    if (!this.draggingNode && !this.isPanning && totalMovement < 0.05) {
                        this.framesAtRest += 1;
                        if (this.framesAtRest >= 10) {
                            this.settled = true;
                            this.simRunning = false;
                            this.animId = null;
                            return;
                        }
                    } else {
                        this.framesAtRest = 0;
                    }
                    this.animId = requestAnimationFrame(loop);
                };
                this.animId = requestAnimationFrame(loop);
            },

            tickPhysics() {
                const visibleNodes = this.nodes.filter(n => this.isTypeVisible(n.node_type));
                if (visibleNodes.length === 0) return 0;

                const width = (this.canvas.width / (window.devicePixelRatio || 1)) || 600;
                const height = (this.canvas.height / (window.devicePixelRatio || 1)) || 480;
                const cx = width / 2;
                const cy = height / 2;

                // 1. Repulsion between visible node pairs
                const repK = 1800;
                for (let i = 0; i < visibleNodes.length; i++) {
                    const a = visibleNodes[i];
                    for (let j = i + 1; j < visibleNodes.length; j++) {
                        const b = visibleNodes[j];
                        const dx = b.x - a.x;
                        const dy = b.y - a.y;
                        const distSq = dx * dx + dy * dy + 400;
                        const dist = Math.sqrt(distSq);
                        const f = repK / distSq;
                        const fx = (dx / dist) * f;
                        const fy = (dy / dist) * f;
                        if (a !== this.draggingNode) { a.vx -= fx; a.vy -= fy; }
                        if (b !== this.draggingNode) { b.vx += fx; b.vy += fy; }
                    }
                }

                // 2. Spring attraction along links
                const springK = 0.04;
                const restLength = 100;
                for (const l of this.links) {
                    const a = this.nodeMap.get(l.sourceId);
                    const b = this.nodeMap.get(l.targetId);
                    if (!a || !b || !this.isTypeVisible(a.node_type) || !this.isTypeVisible(b.node_type)) continue;

                    const dx = b.x - a.x;
                    const dy = b.y - a.y;
                    const dist = Math.sqrt(dx * dx + dy * dy) || 1;
                    const f = (dist - restLength) * springK;
                    const fx = (dx / dist) * f;
                    const fy = (dy / dist) * f;
                    if (a !== this.draggingNode) { a.vx += fx; a.vy += fy; }
                    if (b !== this.draggingNode) { b.vx -= fx; b.vy -= fy; }
                }

                // 3. Center gravity pull + velocity damping
                const gravityK = 0.008;
                const damping = 0.88;
                let totalMovement = 0;
                for (const n of visibleNodes) {
                    if (n === this.draggingNode) continue;
                    n.vx += (cx - n.x) * gravityK;
                    n.vy += (cy - n.y) * gravityK;

                    n.vx *= damping;
                    n.vy *= damping;
                    n.x += n.vx;
                    n.y += n.vy;

                    // Keep inside canvas bounds
                    n.x = Math.max(30, Math.min(width - 30, n.x));
                    n.y = Math.max(30, Math.min(height - 30, n.y));
                    totalMovement += Math.abs(n.vx) + Math.abs(n.vy);
                }
                return totalMovement;
            },

            render() {
                if (!this.ctx || !this.canvas) return;
                const ctx = this.ctx;
                const dpr = window.devicePixelRatio || 1;
                const width = this.canvas.width / dpr;
                const height = this.canvas.height / dpr;

                ctx.clearRect(0, 0, width, height);

                ctx.save();
                ctx.translate(this.panX, this.panY);
                ctx.scale(this.zoom, this.zoom);

                // 1. Draw Links
                for (const l of this.links) {
                    const a = this.nodeMap.get(l.sourceId);
                    const b = this.nodeMap.get(l.targetId);
                    if (!a || !b || !this.isTypeVisible(a.node_type) || !this.isTypeVisible(b.node_type)) continue;

                    const isHighlight = this.selectedNode && (a.id === this.selectedNode.id || b.id === this.selectedNode.id);
                    ctx.beginPath();
                    ctx.moveTo(a.x, a.y);
                    ctx.lineTo(b.x, b.y);
                    ctx.strokeStyle = isHighlight ? "#A855F7" : "rgba(113, 113, 122, 0.25)";
                    ctx.lineWidth = isHighlight ? 2.5 : 1.2;
                    ctx.stroke();

                    // Relation label for highlighted links or high zoom
                    if (isHighlight || this.zoom > 1.2) {
                        const midX = (a.x + b.x) / 2;
                        const midY = (a.y + b.y) / 2;
                        ctx.fillStyle = isHighlight ? "#E9D5FF" : "rgba(161, 161, 170, 0.7)";
                        ctx.font = "9px monospace";
                        ctx.textAlign = "center";
                        ctx.textBaseline = "middle";
                        ctx.fillText(l.relation_type, midX, midY - 6);
                    }
                }

                // 2. Draw Nodes
                const visibleNodes = this.nodes.filter(n => this.isTypeVisible(n.node_type));
                for (const n of visibleNodes) {
                    const isSelected = this.selectedNode && n.id === this.selectedNode.id;
                    const colors = NODE_COLORS[n.node_type] || NODE_COLORS.default;

                    // Glow circle for selected node
                    if (isSelected) {
                        ctx.beginPath();
                        ctx.arc(n.x, n.y, n.radius + 8, 0, Math.PI * 2);
                        ctx.fillStyle = "rgba(168, 85, 247, 0.2)";
                        ctx.fill();
                        ctx.lineWidth = 2;
                        ctx.strokeStyle = "#C084FC";
                        ctx.stroke();
                    }

                    // Base circle
                    ctx.beginPath();
                    ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
                    ctx.fillStyle = colors.fill;
                    ctx.fill();
                    ctx.lineWidth = isSelected ? 3 : 1.5;
                    ctx.strokeStyle = isSelected ? "#FFFFFF" : colors.stroke;
                    ctx.stroke();

                    // Node ID badge inside
                    ctx.fillStyle = colors.badgeText || "#FFFFFF";
                    ctx.font = "bold 10px monospace";
                    ctx.textAlign = "center";
                    ctx.textBaseline = "middle";
                    ctx.fillText("#" + n.id, n.x, n.y);

                    // Truncated Content Label below
                    const label = (n.content || "").slice(0, 18) + (n.content.length > 18 ? "…" : "");
                    ctx.fillStyle = isSelected ? "#FFFFFF" : colors.text;
                    ctx.font = isSelected ? "bold 10px sans-serif" : "9px sans-serif";
                    ctx.fillText(label, n.x, n.y + n.radius + 12);
                }

                ctx.restore();
            },

            bindEvents() {
                const signalOpts = this._ac ? { signal: this._ac.signal } : undefined;
                const wheelOpts = this._ac ? { passive: false, signal: this._ac.signal } : { passive: false };
                const getCoords = (e) => {
                    const rect = this.canvas.getBoundingClientRect();
                    return {
                        x: (e.clientX - rect.left - this.panX) / this.zoom,
                        y: (e.clientY - rect.top - this.panY) / this.zoom
                    };
                };

                this.canvas.addEventListener("mousedown", (e) => {
                    const { x, y } = getCoords(e);
                    // Check node hit
                    const visibleNodes = this.nodes.filter(n => this.isTypeVisible(n.node_type));
                    for (let i = visibleNodes.length - 1; i >= 0; i--) {
                        const n = visibleNodes[i];
                        const dx = n.x - x;
                        const dy = n.y - y;
                        if (dx * dx + dy * dy <= (n.radius + 4) * (n.radius + 4)) {
                            this.draggingNode = n;
                            this.selectNode(n);
                            this.wakeSimulation();
                            return;
                        }
                    }
                    // Else start pan
                    this.isPanning = true;
                    this.panStartX = e.clientX - this.panX;
                    this.panStartY = e.clientY - this.panY;
                    this.render();
                }, signalOpts);

                window.addEventListener("mousemove", (e) => {
                    if (this.draggingNode) {
                        const { x, y } = getCoords(e);
                        this.draggingNode.x = x;
                        this.draggingNode.y = y;
                        this.draggingNode.vx = 0;
                        this.draggingNode.vy = 0;
                        this.wakeSimulation();
                    } else if (this.isPanning) {
                        this.panX = e.clientX - this.panStartX;
                        this.panY = e.clientY - this.panStartY;
                        this.render();
                    }
                }, signalOpts);

                window.addEventListener("mouseup", () => {
                    this.draggingNode = null;
                    this.isPanning = false;
                }, signalOpts);

                this.canvas.addEventListener("wheel", (e) => {
                    e.preventDefault();
                    const zoomFactor = e.deltaY < 0 ? 1.1 : 0.9;
                    this.zoom = Math.max(0.4, Math.min(3.0, this.zoom * zoomFactor));
                    this.render();
                }, wheelOpts);

                this.canvas.addEventListener("keydown", (e) => {
                    const visibleNodes = this.nodes.filter(n => this.isTypeVisible(n.node_type));
                    if ((e.key === "ArrowRight" || e.key === "ArrowDown") && visibleNodes.length > 0) {
                        e.preventDefault();
                        const idx = this.selectedNode ? visibleNodes.findIndex(n => n.id === this.selectedNode.id) : -1;
                        const nextNode = visibleNodes[(idx + 1) % visibleNodes.length];
                        this.selectNode(nextNode);
                        this.render();
                    } else if ((e.key === "ArrowLeft" || e.key === "ArrowUp") && visibleNodes.length > 0) {
                        e.preventDefault();
                        const idx = this.selectedNode ? visibleNodes.findIndex(n => n.id === this.selectedNode.id) : 0;
                        const prevNode = visibleNodes[(idx - 1 + visibleNodes.length) % visibleNodes.length];
                        this.selectNode(prevNode);
                        this.render();
                    } else if (e.key === "+" || e.key === "=") {
                        e.preventDefault();
                        this.zoomIn();
                    } else if (e.key === "-") {
                        e.preventDefault();
                        this.zoomOut();
                    } else if (e.key === "0") {
                        e.preventDefault();
                        this.resetView();
                    }
                }, signalOpts);
            },

            zoomIn() {
                this.zoom = Math.min(3.0, this.zoom * 1.2);
                this.render();
            },

            zoomOut() {
                this.zoom = Math.max(0.4, this.zoom / 1.2);
                this.render();
            },

            resetView() {
                this.zoom = 1.0;
                this.panX = 0;
                this.panY = 0;
                this.render();
            }
        };
    };
})();
