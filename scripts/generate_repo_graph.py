"""
generate_repo_graph.py — Extract complete AST module graph, metrics, and generate
standalone 100% offline interactive HTML graph visualizer and JSON dataset for KokertechAI.
"""

import ast
import json
import os
import sys
from collections import defaultdict
from typing import Any, Dict, List, Set, Tuple

# Ensure repository root is on sys.path when invoked from any directory
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from logging_config import get_logger

logger = get_logger("RepoGraph")

EXCLUDE_DIRS = {
    '.venv', 'venv', 'env', 'dist', 'build', '.tox', '.git', '__pycache__', 'node_modules',
    'vscode-freebuff-agents', '_scratch', '_runs', '_diag', 'Backups', 'tests', '.agents', '.claude',
    '.blackbox', '.blackboxcli', '.freebuff', '.fsc', '.sessions', '.vs', '.vscode'
}

SUBSYSTEMS = {
    'presentation': {
        'name': 'Presentation & App Shell',
        'color': '#8B5CF6',  # Violet
        'badge': 'bg-purple-900/40 text-purple-300 border-purple-500/50',
        'desc': 'PyQt6 window, mixins, lifecycle management, hotkeys, theme builder'
    },
    'tabs': {
        'name': 'GUI Tabs Ecosystem',
        'color': '#EC4899',  # Pink
        'badge': 'bg-pink-900/40 text-pink-300 border-pink-500/50',
        'desc': '34 modular PyQt6 tabs (chat, memory, neural graph, settings, rlhf, etc.)'
    },
    'orchestration': {
        'name': 'Executive & Orchestration',
        'color': '#F59E0B',  # Amber
        'badge': 'bg-amber-900/40 text-amber-300 border-amber-500/50',
        'desc': 'KokertechController, subagent personas, CrewAI, workflows, cognitive auditor'
    },
    'inference': {
        'name': 'Models & Inference',
        'color': '#3B82F6',  # Blue
        'badge': 'bg-blue-900/40 text-blue-300 border-blue-500/50',
        'desc': 'Multi-provider routing, prompt construction, model registry, token budgeter'
    },
    'services': {
        'name': 'Modular Services Bus',
        'color': '#10B981',  # Emerald
        'badge': 'bg-emerald-900/40 text-emerald-300 border-emerald-500/50',
        'desc': 'Decoupled service registry, hook bus, history, context, and code intelligence'
    },
    'vault': {
        'name': 'Memory Vault & Storage',
        'color': '#06B6D4',  # Cyan
        'badge': 'bg-cyan-900/40 text-cyan-300 border-cyan-500/50',
        'desc': 'SQLite persistent store, GraphRAG, hybrid FTS5+vector search, core/journal'
    },
    'plugins': {
        'name': 'Tool & Plugin Ecosystem',
        'color': '#F97316',  # Orange
        'badge': 'bg-orange-900/40 text-orange-300 border-orange-500/50',
        'desc': 'Plugin registry, 28 executable tool skills, Docker sandbox, MCP client/server'
    },
    'sensory': {
        'name': 'Sensory & Hardware',
        'color': '#14B8A6',  # Teal
        'badge': 'bg-teal-900/40 text-teal-300 border-teal-500/50',
        'desc': 'Speech pipeline (Whisper/TTS), wake word listener, GPU VRAM, computer use'
    },
    'surfaces': {
        'name': 'Headless & Web Surfaces',
        'color': '#6366F1',  # Indigo
        'badge': 'bg-indigo-900/40 text-indigo-300 border-indigo-500/50',
        'desc': 'Rich terminal CLI, slash commands, FastAPI/Flask web dashboards'
    },
    'infrastructure': {
        'name': 'Infrastructure & Utilities',
        'color': '#64748B',  # Slate
        'badge': 'bg-slate-800/40 text-slate-300 border-slate-600/50',
        'desc': 'CONFIG, logging, telemetry, background workers, keepalive, git tracker'
    },
    'scripts': {
        'name': 'Scripts & Quality Gates',
        'color': '#EAB308',  # Yellow
        'badge': 'bg-yellow-900/40 text-yellow-300 border-yellow-500/50',
        'desc': '12 quality gates, benchmarks, CI checks, and maintenance utilities'
    }
}


def classify_module(rel_path: str) -> str:
    norm = rel_path.replace('\\', '/')
    parts = norm.split('/')
    if len(parts) == 1:
        fname = parts[0]
        if fname in ['main.py', 'app_core.py', 'app_ui.py', 'app_lifecycle.py', 'app_hotkeys.py', 'app_plugins.py', 'app_types.py', 'ui_components.py', 'onboarding.py', 'onboarding_wizard.py']:
            return 'presentation'
        elif fname in ['kokertechController.py', 'kokertech_bridge.py', 'sub_agents.py', 'crew_integration.py', 'workflow_engine.py', 'agentic_rag.py', 'doc_pipeline.py', 'code_review_workflow.py', 'desire_engine.py', 'cognitive_auditor.py']:
            return 'orchestration'
        elif fname in ['models.py', 'model_registry.py', 'ai_base.py', 'prompt_builder.py', 'auto_linker.py', 'copilot_features.py']:
            return 'inference'
        elif fname in ['memory_vault.py', 'vault_explorer.py', 'vault_upgrade.py', 'vault_cleaner.py', 'visualize_graph.py']:
            return 'vault'
        elif fname in ['plugin_registry.py', 'mcp_client.py', 'mcp_server.py', 'docker_sandbox.py']:
            return 'plugins'
        elif fname in ['kokertech_terminal.py', 'kokerpro_web.py', 'kokerpro_fastapi.py']:
            return 'surfaces'
        elif fname in ['acoustic_pipeline.py', 'wake_word.py', 'computer_use.py']:
            return 'sensory'
        elif fname in ['config.py', 'logging_config.py', 'kokertech_logger.py', 'auto_logger.py', 'resource_history.py', 'session_stats.py', 'action_replay.py', 'keepalive_helper.py', 'html_sanitizer.py', 'notifications.py', 'workers.py', 'git_tracker.py', 'Discovery.py', '_smoke_test.py']:
            return 'infrastructure'
        elif fname == 'conftest.py':
            return 'scripts'
        return 'infrastructure'
    elif parts[0] == 'tabs':
        return 'tabs'
    elif parts[0] == 'services':
        return 'services'
    elif parts[0] == 'vault':
        return 'vault'
    elif parts[0] == 'plugins':
        return 'plugins'
    elif parts[0] == 'cli':
        return 'surfaces'
    elif parts[0] == 'utils':
        return 'infrastructure'
    elif parts[0] == 'subagents':
        return 'orchestration'
    elif parts[0] == 'scripts':
        return 'scripts'
    return 'infrastructure'


def analyze_repo() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
    repo_files: Dict[str, str] = {}
    for root, dirs, files in os.walk(_REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith('.')]
        for f in files:
            if f.endswith('.py'):
                rel = os.path.relpath(os.path.join(root, f), _REPO_ROOT).replace('\\', '/')
                mod_name = os.path.splitext(rel)[0].replace('/', '.')
                if mod_name.endswith('.__init__'):
                    mod_name = mod_name[:-9]
                repo_files[mod_name] = rel

    raw_nodes: Dict[str, Dict[str, Any]] = {}
    raw_edges: List[Dict[str, Any]] = []
    imports_map: Dict[str, Set[str]] = defaultdict(set)

    for mod_name, rel in repo_files.items():
        doc = ''
        loc = 0
        classes: List[str] = []
        functions: List[str] = []

        try:
            file_abs = os.path.join(_REPO_ROOT, rel)
            with open(file_abs, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
            lines = content.splitlines()
            loc = len([line for line in lines if line.strip() and not line.strip().startswith('#')])
            tree = ast.parse(content, filename=rel)
            raw_doc = ast.get_docstring(tree) or ''
            doc = raw_doc.strip().split('\n')[0] if raw_doc else f"Module {mod_name}"

            for item in tree.body:
                if isinstance(item, ast.ClassDef):
                    classes.append(item.name)
                elif isinstance(item, ast.FunctionDef) or isinstance(item, ast.AsyncFunctionDef):
                    functions.append(item.name)

            pkg_parts = mod_name.split('.')[:-1]
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for cand in repo_files:
                            if alias.name == cand or alias.name.startswith(cand + '.'):
                                imports_map[mod_name].add(cand)
                elif isinstance(node, ast.ImportFrom):
                    target = None
                    if node.level and node.level > 0:
                        base = pkg_parts[:len(pkg_parts) - (node.level - 1)]
                        target = '.'.join(base + ([node.module] if node.module else []))
                    else:
                        target = node.module
                    if target:
                        for cand in repo_files:
                            if target == cand or target.startswith(cand + '.'):
                                imports_map[mod_name].add(cand)
                    if node.names:
                        for n in node.names:
                            comb = f"{target}.{n.name}" if target else n.name
                            for cand in repo_files:
                                if comb == cand or comb.startswith(cand + '.'):
                                    imports_map[mod_name].add(cand)
        except (OSError, SyntaxError, UnicodeDecodeError) as err:
            logger.debug(f"Failed to parse {rel}: {err}")

        subsystem_key = classify_module(rel)
        raw_nodes[mod_name] = {
            'id': mod_name,
            'rel_path': rel,
            'subsystem': subsystem_key,
            'subsystem_name': SUBSYSTEMS[subsystem_key]['name'],
            'color': SUBSYSTEMS[subsystem_key]['color'],
            'loc': loc,
            'doc': doc,
            'classes': classes[:8],
            'functions': functions[:8],
            'imported_by': [],
            'imports': []
        }

    # Populate edges and in/out lists
    edge_set = set()
    for src, tgts in imports_map.items():
        if src not in raw_nodes:
            continue
        for tgt in tgts:
            if tgt not in raw_nodes or tgt == src:
                continue
            pair = (src, tgt)
            if pair not in edge_set:
                edge_set.add(pair)
                raw_edges.append({
                    'source': src,
                    'target': tgt,
                    'src_subsystem': raw_nodes[src]['subsystem'],
                    'tgt_subsystem': raw_nodes[tgt]['subsystem']
                })
                raw_nodes[src]['imports'].append(tgt)
                raw_nodes[tgt]['imported_by'].append(src)

    # Sort imports and imported_by for clean display
    for node in raw_nodes.values():
        node['imports'].sort()
        node['imported_by'].sort()
        node['in_degree'] = len(node['imported_by'])
        node['out_degree'] = len(node['imports'])

    # Compute macro subsystem graph
    macro_edges: Dict[Tuple[str, str], int] = defaultdict(int)
    for edge in raw_edges:
        s_sub = edge['src_subsystem']
        t_sub = edge['tgt_subsystem']
        if s_sub != t_sub:
            macro_edges[(s_sub, t_sub)] += 1

    macro_data = {
        'subsystems': SUBSYSTEMS,
        'macro_links': [
            {'source': s, 'target': t, 'count': count}
            for (s, t), count in sorted(macro_edges.items(), key=lambda x: x[1], reverse=True)
        ]
    }

    return raw_nodes, raw_edges, macro_data


def generate_html(nodes: Dict[str, Any], edges: List[Dict[str, Any]], macro_data: Dict[str, Any]) -> str:
    # Escape </ inside embedded JSON blobs so docstrings containing </script> cannot break out of <script>.
    nodes_json = json.dumps(list(nodes.values())).replace("</", "<\\/")
    edges_json = json.dumps(edges).replace("</", "<\\/")
    macro_json = json.dumps(macro_data).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>KokertechAI — Repository Architecture Graph Map</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: #090D16;
      color: #E2E8F0;
      overflow: hidden;
      height: 100vh;
      width: 100vw;
    }}
    #app-container {{
      display: flex;
      height: 100vh;
      width: 100vw;
    }}
    #sidebar {{
      width: 380px;
      min-width: 380px;
      background: #0F172A;
      border-right: 1px solid #1E293B;
      display: flex;
      flex-direction: column;
      z-index: 20;
      box-shadow: 4px 0 24px rgba(0,0,0,0.5);
    }}
    #canvas-container {{
      flex: 1;
      position: relative;
      background: radial-gradient(circle at center, #111827 0%, #090D16 100%);
      overflow: hidden;
    }}
    canvas {{
      display: block;
      width: 100%;
      height: 100%;
      cursor: grab;
    }}
    canvas:active {{
      cursor: grabbing;
    }}
    .header {{
      padding: 16px;
      border-bottom: 1px solid #1E293B;
      background: #0B1120;
    }}
    .title {{
      font-size: 16px;
      font-weight: 700;
      letter-spacing: 0.5px;
      color: #F8FAFC;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .subtitle {{
      font-size: 11px;
      color: #94A3B8;
      margin-top: 4px;
    }}
    .search-box {{
      padding: 12px 16px;
      border-bottom: 1px solid #1E293B;
    }}
    .search-input {{
      width: 100%;
      background: #1E293B;
      border: 1px solid #334155;
      color: #F1F5F9;
      padding: 8px 12px;
      border-radius: 6px;
      font-size: 12px;
      outline: none;
      transition: border-color 0.2s;
    }}
    .search-input:focus {{
      border-color: #8B5CF6;
    }}
    .subsystems-filter {{
      padding: 12px 16px;
      border-bottom: 1px solid #1E293B;
      max-height: 220px;
      overflow-y: auto;
    }}
    .filter-title {{
      font-size: 11px;
      text-transform: uppercase;
      font-weight: 600;
      color: #64748B;
      margin-bottom: 8px;
    }}
    .subsystem-item {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 4px 0;
      font-size: 11px;
      cursor: pointer;
      user-select: none;
    }}
    .subsystem-left {{
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .color-dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
    }}
    .count-badge {{
      background: #1E293B;
      color: #94A3B8;
      font-size: 10px;
      padding: 1px 6px;
      border-radius: 10px;
    }}
    .details-pane {{
      flex: 1;
      padding: 16px;
      overflow-y: auto;
    }}
    .details-empty {{
      color: #64748B;
      font-size: 12px;
      text-align: center;
      margin-top: 40px;
    }}
    .card {{
      background: #1E293B;
      border: 1px solid #334155;
      border-radius: 8px;
      padding: 12px;
      margin-bottom: 12px;
    }}
    .card-title {{
      font-size: 14px;
      font-weight: 600;
      color: #F8FAFC;
      word-break: break-all;
    }}
    .card-meta {{
      display: flex;
      gap: 8px;
      margin-top: 6px;
      font-size: 11px;
    }}
    .tag {{
      display: inline-block;
      padding: 2px 6px;
      border-radius: 4px;
      font-size: 10px;
      font-weight: 600;
    }}
    .doc-text {{
      font-size: 11px;
      color: #CBD5E1;
      margin-top: 8px;
      line-height: 1.4;
      background: #0F172A;
      padding: 8px;
      border-radius: 4px;
      border-left: 3px solid #8B5CF6;
    }}
    .section-head {{
      font-size: 11px;
      text-transform: uppercase;
      font-weight: 600;
      color: #94A3B8;
      margin: 12px 0 6px;
    }}
    .link-list {{
      list-style: none;
      max-height: 140px;
      overflow-y: auto;
    }}
    .link-item {{
      font-size: 11px;
      color: #93C5FD;
      padding: 3px 6px;
      border-radius: 4px;
      cursor: pointer;
      display: flex;
      justify-content: space-between;
    }}
    .link-item:hover {{
      background: #334155;
    }}
    .controls-overlay {{
      position: absolute;
      top: 16px;
      right: 16px;
      display: flex;
      gap: 8px;
      z-index: 10;
    }}
    .btn {{
      background: #0F172A;
      border: 1px solid #334155;
      color: #F1F5F9;
      padding: 6px 12px;
      border-radius: 6px;
      font-size: 12px;
      cursor: pointer;
      box-shadow: 0 4px 12px rgba(0,0,0,0.3);
      transition: background 0.2s, border-color 0.2s;
    }}
    .btn:hover {{
      background: #1E293B;
      border-color: #8B5CF6;
    }}
    .btn.active {{
      background: #8B5CF6;
      border-color: #7C3AED;
      color: #FFFFFF;
    }}
    .hud-stats {{
      position: absolute;
      bottom: 16px;
      right: 16px;
      background: rgba(15, 23, 42, 0.85);
      backdrop-filter: blur(8px);
      border: 1px solid #334155;
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 11px;
      color: #94A3B8;
      display: flex;
      gap: 16px;
      z-index: 10;
      pointer-events: none;
    }}
    .hud-stat-val {{
      color: #F8FAFC;
      font-weight: 700;
    }}
    ::-webkit-scrollbar {{
      width: 6px;
      height: 6px;
    }}
    ::-webkit-scrollbar-track {{
      background: #0F172A;
    }}
    ::-webkit-scrollbar-thumb {{
      background: #334155;
      border-radius: 3px;
    }}
    ::-webkit-scrollbar-thumb:hover {{
      background: #475569;
    }}
  </style>
</head>
<body>
  <div id="app-container">
    <div id="sidebar">
      <div class="header">
        <div class="title">
          <span>⚖️</span>
          <span>KokertechAI Architecture</span>
        </div>
        <div class="subtitle">System Graph Map • 100% Offline Single-User Core</div>
      </div>

      <div class="search-box">
        <input type="text" id="search-input" class="search-input" placeholder="Search module, class, or tab...">
      </div>

      <div class="subsystems-filter">
        <div class="filter-title">Subsystem Layers</div>
        <div id="subsystems-list"></div>
      </div>

      <div class="details-pane" id="details-pane">
        <div class="details-empty">
          Click any node in the graph or select from search to inspect its architecture details, dependencies, and docstrings.
        </div>
      </div>
    </div>

    <div id="canvas-container">
      <canvas id="graph-canvas"></canvas>

      <div class="controls-overlay">
        <button id="btn-mode-module" class="btn active">Module Graph</button>
        <button id="btn-mode-macro" class="btn">Subsystem Macro</button>
        <button id="btn-reset" class="btn">Center View</button>
        <button id="btn-pause" class="btn">Freeze Simulation</button>
      </div>

      <div class="hud-stats">
        <div>Modules: <span id="stat-nodes" class="hud-stat-val">0</span></div>
        <div>Dependency Edges: <span id="stat-edges" class="hud-stat-val">0</span></div>
        <div>Visible: <span id="stat-visible" class="hud-stat-val">0</span></div>
      </div>
    </div>
  </div>

  <script>
    const RAW_NODES = {nodes_json};
    const RAW_EDGES = {edges_json};
    const MACRO_DATA = {macro_json};

    (function() {{
      const canvas = document.getElementById('graph-canvas');
      const ctx = canvas.getContext('2d');
      const detailsPane = document.getElementById('details-pane');
      const searchInput = document.getElementById('search-input');
      const subsystemsList = document.getElementById('subsystems-list');
      const statNodes = document.getElementById('stat-nodes');
      const statEdges = document.getElementById('stat-edges');
      const statVisible = document.getElementById('stat-visible');
      const btnReset = document.getElementById('btn-reset');
      const btnPause = document.getElementById('btn-pause');
      const btnModeModule = document.getElementById('btn-mode-module');
      const btnModeMacro = document.getElementById('btn-mode-macro');

      let viewMode = 'module'; // 'module' or 'macro'
      let activeSubsystems = new Set(Object.keys(MACRO_DATA.subsystems));
      let searchQuery = '';
      let selectedNode = null;
      let simRunning = true;

      let zoom = 0.85;
      let panX = 0;
      let panY = 0;
      let isDragging = false;
      let isPanning = false;
      let dragNode = null;
      let lastMouseX = 0;
      let lastMouseY = 0;

      // Prepare Macro Graph nodes and links
      const macroNodes = Object.entries(MACRO_DATA.subsystems).map(([key, info], i) => {{
        const angle = (i / Object.keys(MACRO_DATA.subsystems).length) * 2 * Math.PI;
        return {{
          id: key,
          name: info.name,
          color: info.color,
          badge: info.badge,
          desc: info.desc,
          radius: 32,
          x: Math.cos(angle) * 260,
          y: Math.sin(angle) * 260,
          vx: 0,
          vy: 0,
          moduleCount: RAW_NODES.filter(n => n.subsystem === key).length
        }};
      }});
      const macroNodeMap = new Map(macroNodes.map(n => [n.id, n]));

      // Prepare Module Graph nodes
      const nodeMap = new Map();
      const nodes = RAW_NODES.map((n, i) => {{
        const angle = (i / RAW_NODES.length) * 2 * Math.PI;
        const dist = 120 + Math.random() * 480;
        const radius = Math.max(7, Math.min(24, 7 + Math.sqrt(n.in_degree || 0) * 2.8));
        const nodeObj = {{
          ...n,
          radius,
          x: Math.cos(angle) * dist,
          y: Math.sin(angle) * dist,
          vx: 0,
          vy: 0
        }};
        nodeMap.set(n.id, nodeObj);
        return nodeObj;
      }});

      statNodes.textContent = nodes.length;
      statEdges.textContent = RAW_EDGES.length;

      // Resize canvas
      function resize() {{
        const rect = canvas.parentElement.getBoundingClientRect();
        const dpr = window.devicePixelRatio || 1;
        canvas.width = rect.width * dpr;
        canvas.height = rect.height * dpr;
        ctx.resetTransform();
        ctx.scale(dpr, dpr);
        if (panX === 0 && panY === 0) {{
          panX = rect.width / 2;
          panY = rect.height / 2;
        }}
      }}
      window.addEventListener('resize', resize);
      resize();

      // Render Subsystems Sidebar List
      function renderSubsystemsList() {{
        subsystemsList.innerHTML = '';
        Object.entries(MACRO_DATA.subsystems).forEach(([key, info]) => {{
          const count = RAW_NODES.filter(n => n.subsystem === key).length;
          const item = document.createElement('div');
          item.className = 'subsystem-item';
          const isAct = activeSubsystems.has(key);
          item.style.opacity = isAct ? '1' : '0.4';

          item.innerHTML = `
            <div class="subsystem-left">
              <span class="color-dot" style="background: ${{info.color}}"></span>
              <span>${{info.name}}</span>
            </div>
            <span class="count-badge">${{count}}</span>
          `;
          item.addEventListener('click', () => {{
            if (activeSubsystems.has(key)) {{
              if (activeSubsystems.size > 1) activeSubsystems.delete(key);
            }} else {{
              activeSubsystems.add(key);
            }}
            renderSubsystemsList();
          }});
          subsystemsList.appendChild(item);
        }});
      }}
      renderSubsystemsList();

      // Physics Simulation Step
      function updatePhysics() {{
        if (!simRunning) return;

        if (viewMode === 'module') {{
          const visibleNodes = nodes.filter(n => activeSubsystems.has(n.subsystem));
          const repConst = 900;
          const centerForce = 0.0006;

          // Repulsion
          for (let i = 0; i < visibleNodes.length; i++) {{
            const a = visibleNodes[i];
            for (let j = i + 1; j < visibleNodes.length; j++) {{
              const b = visibleNodes[j];
              const dx = b.x - a.x;
              const dy = b.y - a.y;
              const distSq = dx * dx + dy * dy + 1;
              const dist = Math.sqrt(distSq);
              if (dist < 400) {{
                const force = repConst / distSq;
                const fx = (dx / dist) * force;
                const fy = (dy / dist) * force;
                a.vx -= fx;
                a.vy -= fy;
                b.vx += fx;
                b.vy += fy;
              }}
            }}
            // Gravity to center
            a.vx -= a.x * centerForce;
            a.vy -= a.y * centerForce;
          }}

          // Link Springs
          RAW_EDGES.forEach(e => {{
            const src = nodeMap.get(e.source);
            const tgt = nodeMap.get(e.target);
            if (src && tgt && activeSubsystems.has(src.subsystem) && activeSubsystems.has(tgt.subsystem)) {{
              const dx = tgt.x - src.x;
              const dy = tgt.y - src.y;
              const dist = Math.sqrt(dx * dx + dy * dy) || 1;
              const spring = (dist - 110) * 0.003;
              const fx = (dx / dist) * spring;
              const fy = (dy / dist) * spring;
              src.vx += fx;
              src.vy += fy;
              tgt.vx -= fx;
              tgt.vy -= fy;
            }}
          }});

          // Position integration with damping
          visibleNodes.forEach(n => {{
            if (n === dragNode) return;
            n.vx *= 0.84;
            n.vy *= 0.84;
            n.x += n.vx;
            n.y += n.vy;
          }});
        }} else {{
          // Macro mode simulation
          macroNodes.forEach(a => {{
            macroNodes.forEach(b => {{
              if (a === b) return;
              const dx = b.x - a.x;
              const dy = b.y - a.y;
              const dist = Math.sqrt(dx * dx + dy * dy) || 1;
              if (dist < 320) {{
                const f = 1200 / (dist * dist);
                a.vx -= (dx / dist) * f;
                a.vy -= (dy / dist) * f;
              }}
            }});
            a.vx -= a.x * 0.002;
            a.vy -= a.y * 0.002;
          }});

          MACRO_DATA.macro_links.forEach(l => {{
            const s = macroNodeMap.get(l.source);
            const t = macroNodeMap.get(l.target);
            if (s && t) {{
              const dx = t.x - s.x;
              const dy = t.y - s.y;
              const dist = Math.sqrt(dx * dx + dy * dy) || 1;
              const f = (dist - 240) * 0.004;
              s.vx += (dx / dist) * f;
              s.vy += (dy / dist) * f;
              t.vx -= (dx / dist) * f;
              t.vy -= (dy / dist) * f;
            }}
          }});

          macroNodes.forEach(n => {{
            if (n === dragNode) return;
            n.vx *= 0.85;
            n.vy *= 0.85;
            n.x += n.vx;
            n.y += n.vy;
          }});
        }}
      }}

      // Canvas Draw Loop
      function draw() {{
        updatePhysics();

        const rect = canvas.parentElement.getBoundingClientRect();
        ctx.clearRect(0, 0, rect.width, rect.height);

        ctx.save();
        ctx.translate(panX, panY);
        ctx.scale(zoom, zoom);

        if (viewMode === 'module') {{
          const visibleNodes = nodes.filter(n => {{
            if (!activeSubsystems.has(n.subsystem)) return false;
            if (!searchQuery) return true;
            return n.id.toLowerCase().includes(searchQuery) ||
                   n.doc.toLowerCase().includes(searchQuery) ||
                   (n.classes && n.classes.some(c => c.toLowerCase().includes(searchQuery)));
          }});
          const visibleSet = new Set(visibleNodes.map(n => n.id));
          statVisible.textContent = visibleNodes.length;

          // Draw Edges
          RAW_EDGES.forEach(e => {{
            if (!visibleSet.has(e.source) || !visibleSet.has(e.target)) return;
            const src = nodeMap.get(e.source);
            const tgt = nodeMap.get(e.target);
            if (!src || !tgt) return;

            const isHighlighted = selectedNode && (selectedNode.id === src.id || selectedNode.id === tgt.id);
            ctx.beginPath();
            ctx.moveTo(src.x, src.y);
            ctx.lineTo(tgt.x, tgt.y);
            ctx.strokeStyle = isHighlighted ? '#A78BFA' : 'rgba(75, 85, 99, 0.22)';
            ctx.lineWidth = isHighlighted ? 2.2 : 0.9;
            ctx.stroke();

            // Arrowhead on highlight
            if (isHighlighted) {{
              const angle = Math.atan2(tgt.y - src.y, tgt.x - src.x);
              const headLen = 8;
              const tox = tgt.x - Math.cos(angle) * (tgt.radius + 3);
              const toy = tgt.y - Math.sin(angle) * (tgt.radius + 3);
              ctx.beginPath();
              ctx.moveTo(tox, toy);
              ctx.lineTo(tox - headLen * Math.cos(angle - Math.PI / 7), toy - headLen * Math.sin(angle - Math.PI / 7));
              ctx.lineTo(tox - headLen * Math.cos(angle + Math.PI / 7), toy - headLen * Math.sin(angle + Math.PI / 7));
              ctx.fillStyle = '#A78BFA';
              ctx.fill();
            }}
          }});

          // Draw Nodes
          visibleNodes.forEach(n => {{
            const isSelected = selectedNode && selectedNode.id === n.id;
            const isNeighbor = selectedNode && (
              selectedNode.imports.includes(n.id) || selectedNode.imported_by.includes(n.id)
            );

            // Node Circle
            ctx.beginPath();
            ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
            ctx.fillStyle = n.color;
            ctx.fill();

            if (isSelected) {{
              ctx.lineWidth = 4;
              ctx.strokeStyle = '#FFFFFF';
              ctx.stroke();
            }} else if (isNeighbor) {{
              ctx.lineWidth = 2.5;
              ctx.strokeStyle = '#FCD34D';
              ctx.stroke();
            }} else {{
              ctx.lineWidth = 1.2;
              ctx.strokeStyle = 'rgba(255,255,255,0.3)';
              ctx.stroke();
            }}

            // Node Label
            if (zoom > 0.65 || isSelected || isNeighbor || n.radius > 15) {{
              ctx.font = `${{isSelected ? 'bold 12px' : '10px'}} -apple-system, sans-serif`;
              ctx.fillStyle = isSelected ? '#FFFFFF' : '#CBD5E1';
              ctx.textAlign = 'center';
              ctx.fillText(n.id.split('.').pop(), n.x, n.y + n.radius + 12);
            }}
          }});
        }} else {{
          // Macro Mode Drawing
          statVisible.textContent = macroNodes.length;

          // Macro links
          MACRO_DATA.macro_links.forEach(l => {{
            const s = macroNodeMap.get(l.source);
            const t = macroNodeMap.get(l.target);
            if (!s || !t) return;
            ctx.beginPath();
            ctx.moveTo(s.x, s.y);
            ctx.lineTo(t.x, t.y);
            ctx.strokeStyle = 'rgba(148, 163, 184, 0.28)';
            ctx.lineWidth = Math.min(10, Math.max(1.5, l.count * 0.35));
            ctx.stroke();

            // link count label at midpoint
            const mx = (s.x + t.x) / 2;
            const my = (s.y + t.y) / 2;
            ctx.fillStyle = '#64748B';
            ctx.font = '10px sans-serif';
            ctx.textAlign = 'center';
            ctx.fillText(`${{l.count}}`, mx, my - 4);
          }});

          // Macro Nodes
          macroNodes.forEach(n => {{
            ctx.beginPath();
            ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
            ctx.fillStyle = n.color;
            ctx.fill();
            ctx.lineWidth = 2.5;
            ctx.strokeStyle = '#FFFFFF';
            ctx.stroke();

            ctx.font = 'bold 12px sans-serif';
            ctx.fillStyle = '#FFFFFF';
            ctx.textAlign = 'center';
            ctx.fillText(n.name, n.x, n.y + n.radius + 15);
            ctx.font = '10px sans-serif';
            ctx.fillStyle = '#94A3B8';
            ctx.fillText(`${{n.moduleCount}} modules`, n.x, n.y + n.radius + 28);
          }});
        }}

        ctx.restore();
        requestAnimationFrame(draw);
      }}

      // Inspection details card
      function showNodeDetails(n) {{
        selectedNode = n;
        const classesHtml = (n.classes && n.classes.length)
          ? `<div class="section-head">Key Classes</div><div>${{n.classes.map(c => `<span class="tag" style="background:#334155;color:#E2E8F0;margin:2px;">${{c}}</span>`).join('')}}</div>`
          : '';

        const importedByHtml = n.imported_by && n.imported_by.length
          ? `<div class="section-head">Imported By (${{n.imported_by.length}})</div><ul class="link-list">${{n.imported_by.map(m => `<li class="link-item" onclick="window.selectNodeById('${{m}}')"><span>${{m}}</span></li>`).join('')}}</ul>`
          : '<div class="section-head">Imported By</div><div style="color:#64748B;font-size:11px;">Standalone entrypoint or top-level UI</div>';

        const importsHtml = n.imports && n.imports.length
          ? `<div class="section-head">Imports (${{n.imports.length}})</div><ul class="link-list">${{n.imports.map(m => `<li class="link-item" onclick="window.selectNodeById('${{m}}')"><span>${{m}}</span></li>`).join('')}}</ul>`
          : '<div class="section-head">Imports</div><div style="color:#64748B;font-size:11px;">Zero internal dependencies (Leaf module)</div>';

        detailsPane.innerHTML = `
          <div class="card">
            <div class="card-title">${{n.id}}</div>
            <div class="card-meta">
              <span class="tag" style="background:${{n.color}};color:#fff;">${{n.subsystem_name}}</span>
              <span class="tag" style="background:#334155;color:#94A3B8;">${{n.loc}} LOC</span>
            </div>
            <div class="doc-text">${{n.doc}}</div>
            <div style="margin-top:8px;font-size:10px;color:#64748B;word-break:break-all;">Path: ${{n.rel_path}}</div>
          </div>
          ${{classesHtml}}
          ${{importedByHtml}}
          ${{importsHtml}}
        `;
      }}

      window.selectNodeById = function(id) {{
        const target = nodeMap.get(id);
        if (target) {{
          showNodeDetails(target);
          panX = (canvas.parentElement.clientWidth / 2) - target.x * zoom;
          panY = (canvas.parentElement.clientHeight / 2) - target.y * zoom;
        }}
      }};

      // Mouse & Drag handlers
      function getGraphPos(e) {{
        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const gx = (mx - panX) / zoom;
        const gy = (my - panY) / zoom;
        return {{ mx, my, gx, gy }};
      }}

      canvas.addEventListener('mousedown', e => {{
        const {{ mx, my, gx, gy }} = getGraphPos(e);
        lastMouseX = mx;
        lastMouseY = my;

        if (viewMode === 'module') {{
          const hit = nodes.find(n => {{
            if (!activeSubsystems.has(n.subsystem)) return false;
            const dx = n.x - gx;
            const dy = n.y - gy;
            return dx * dx + dy * dy <= (n.radius + 4) * (n.radius + 4);
          }});

          if (hit) {{
            isDragging = true;
            dragNode = hit;
            showNodeDetails(hit);
            return;
          }}
        }} else {{
          const hit = macroNodes.find(n => {{
            const dx = n.x - gx;
            const dy = n.y - gy;
            return dx * dx + dy * dy <= (n.radius + 6) * (n.radius + 6);
          }});
          if (hit) {{
            isDragging = true;
            dragNode = hit;
            return;
          }}
        }}

        isPanning = true;
      }});

      window.addEventListener('mousemove', e => {{
        const {{ mx, my, gx, gy }} = getGraphPos(e);
        if (isDragging && dragNode) {{
          dragNode.x = gx;
          dragNode.y = gy;
          dragNode.vx = 0;
          dragNode.vy = 0;
        }} else if (isPanning) {{
          panX += mx - lastMouseX;
          panY += my - lastMouseY;
          lastMouseX = mx;
          lastMouseY = my;
        }}
      }});

      window.addEventListener('mouseup', () => {{
        isDragging = false;
        isPanning = false;
        dragNode = null;
      }});

      canvas.addEventListener('wheel', e => {{
        e.preventDefault();
        const {{ mx, my }} = getGraphPos(e);
        const factor = e.deltaY < 0 ? 1.15 : 0.87;
        const newZoom = Math.max(0.15, Math.min(3.5, zoom * factor));
        panX = mx - (mx - panX) * (newZoom / zoom);
        panY = my - (my - panY) * (newZoom / zoom);
        zoom = newZoom;
      }});

      // UI Controls
      searchInput.addEventListener('input', e => {{
        searchQuery = e.target.value.trim().toLowerCase();
        if (searchQuery) {{
          const matched = nodes.find(n => n.id.toLowerCase().includes(searchQuery));
          if (matched) {{
            showNodeDetails(matched);
            panX = (canvas.parentElement.clientWidth / 2) - matched.x * zoom;
            panY = (canvas.parentElement.clientHeight / 2) - matched.y * zoom;
          }}
        }}
      }});

      btnReset.addEventListener('click', () => {{
        const rect = canvas.parentElement.getBoundingClientRect();
        panX = rect.width / 2;
        panY = rect.height / 2;
        zoom = viewMode === 'macro' ? 1.0 : 0.85;
      }});

      btnPause.addEventListener('click', () => {{
        simRunning = !simRunning;
        btnPause.textContent = simRunning ? 'Freeze Simulation' : 'Resume Simulation';
        btnPause.classList.toggle('active', !simRunning);
      }});

      btnModeModule.addEventListener('click', () => {{
        viewMode = 'module';
        btnModeModule.classList.add('active');
        btnModeMacro.classList.remove('active');
        btnReset.click();
      }});

      btnModeMacro.addEventListener('click', () => {{
        viewMode = 'macro';
        btnModeMacro.classList.add('active');
        btnModeModule.classList.remove('active');
        btnReset.click();
      }});

      // Start initial selection
      const appCore = nodeMap.get('app_core');
      if (appCore) showNodeDetails(appCore);

      requestAnimationFrame(draw);
    }})();
  </script>
</body>
</html>
"""


def main():
    print("Extracting repository modules and AST import dependencies...")
    nodes, edges, macro_data = analyze_repo()
    print(f"Discovered {len(nodes)} modules and {len(edges)} internal import dependencies.")

    assets_dir = os.path.join(_REPO_ROOT, 'assets')
    os.makedirs(assets_dir, exist_ok=True)
    html_content = generate_html(nodes, edges, macro_data)

    html_path = os.path.join(assets_dir, 'repo_graph_map.html')
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(html_content)
    print(f"Saved interactive standalone offline graph visualizer to {html_path}")

    json_path = os.path.join(assets_dir, 'repo_graph_data.json')
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump({
            'nodes': list(nodes.values()),
            'edges': edges,
            'macro': macro_data
        }, f, indent=2)
    print(f"Saved graph data to {json_path}")


if __name__ == '__main__':
    main()
