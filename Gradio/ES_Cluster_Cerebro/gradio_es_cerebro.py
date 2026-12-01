# 실행 전 설치: pip install gradio requests
# 실행 명령어: python -u gradio_cerebro_white_app.py

import html
import json
import os
import gradio as gr
import requests
import dotenv
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

''' pip install python-dotenv'''
# load_dotenv() # will search for .env file in local folder and load variables 
# Reload the variables from your .env file, overriding existing ones
dotenv.load_dotenv(".env", override=True)

PRESETS_FILE = os.path.dirname(os.path.abspath(__file__)) + "/es_clusters.json"

INTERVAL=30

DEFAULT_PRESETS = {
    "Local_Dev1 (localhost:9201)": {
        "url": "http://localhost:9201",
        "username": "test1",
        "password": "test1"
    },
    "Local_Dev2 (localhost:9202)": {
        "url": "http://localhost:9202",
        "username": "test2",
        "password": "test2"
    }
}


# ==========================================
# 0. 다중 클러스터 프리셋 관리
# ==========================================
def load_presets():
    print(PRESETS_FILE)
    if os.path.exists(PRESETS_FILE):
        print("OK")
        try:
            with open(PRESETS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                print(data)
                # if isinstance(data, dict) and data:
                #     return data
                return data
        except Exception:
            pass
    return DEFAULT_PRESETS.copy()


def save_presets(presets):
    try:
        with open(PRESETS_FILE, "w", encoding="utf-8") as f:
            json.dump(presets, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def on_select_preset(preset_name):
    presets = load_presets()
    info = presets.get(preset_name, {"url": "http://localhost:9200", "username": "", "password": ""})
    return info.get("url", ""), info.get("username", ""), info.get("password", "")


def add_or_update_preset(name, url, user, pw):
    name = name.strip()
    if not name:
        presets = load_presets()
        return gr.Dropdown(choices=list(presets.keys())), "⚠️ 클러스터 별칭(이름)을 입력하세요."
    presets = load_presets()
    presets[name] = {"url": url.strip(), "username": user.strip(), "password": pw}
    save_presets(presets)
    return gr.Dropdown(choices=list(presets.keys()), value=name), f"✅ '{name}' 클러스터가 저장되었습니다."


def delete_preset(name):
    presets = load_presets()
    if name in presets and len(presets) > 1:
        del presets[name]
        save_presets(presets)
        first_key = list(presets.keys())[0]
        info = presets[first_key]
        return (
            gr.Dropdown(choices=list(presets.keys()), value=first_key),
            info.get("url", ""),
            info.get("username", ""),
            info.get("password", ""),
            f"🗑️ '{name}' 프리셋이 삭제되었습니다.",
        )
    return (
        gr.Dropdown(choices=list(presets.keys()), value=name),
        gr.update(),
        gr.update(),
        gr.update(),
        "⚠️ 최소 1개의 클러스터 프리셋은 유지되어야 합니다.",
    )


# ==========================================
# 1. Elasticsearch HTTP 통신 헬퍼
# ==========================================
def es_request(url, method="GET", endpoint="", data=None, username="", password=""):
    base_url = url.strip().rstrip("/")
    full_url = f"{base_url}/{endpoint.lstrip('/')}"
    auth = (username.strip(), password) if username.strip() and password else None
    headers = {"Content-Type": "application/json"}

    try:
        resp = requests.request(
            method=method,
            url=full_url,
            headers=headers,
            data=data.encode("utf-8") if isinstance(data, str) and data else data,
            auth=auth,
            timeout=10,
            verify=False,
        )
        return resp.status_code, resp.text
    except Exception as e:
        return 500, json.dumps({"error": str(e)}, ensure_ascii=False)


def format_json(text):
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except Exception:
        return text


# ==========================================
# 2. Cerebro 라이트(하얀바탕) HTML 샤드/노드 매트릭스 생성
# ==========================================
def build_cerebro_light_html(health, nodes, allocs, indices, shards, filter_text="", hide_system=True):
    status = health.get("status", "unknown").lower()
    banner_styles = {
        "green": ("#e8f5e9", "#1b5e20", "#a5d6a7", "#2e7d32"),
        "yellow": ("#fff8e1", "#e65100", "#ffe082", "#f57f17"),
        "red": ("#ffebee", "#b71c1c", "#ef9a9a", "#c62828"),
    }.get(status, ("#eceff1", "#263238", "#cfd8dc", "#546e7a"))

    bg_col, txt_col, border_col, badge_bg = banner_styles

    alloc_map = {a.get("node"): a for a in allocs}
    node_names = [n["name"] for n in nodes]

    def make_light_bar(pct_str, base_color="#1976d2"):
        try:
            val = min(max(float(pct_str), 0), 100)
            bar_col = "#d32f2f" if val >= 85 else ("#f57c00" if val >= 70 else base_color)
            return f"""
            <div style="background:#e9ecef; border-radius:3px; height:6px; width:100%; margin-top:3px; overflow:hidden; border:1px solid #dee2e6;">
                <div style="background:{bar_col}; width:{val}%; height:100%;"></div>
            </div>
            """
        except Exception:
            return ""

    total_docs, shown_indices_count = 0, 0
    for idx in indices:
        idx_name = idx.get("index", "")
        if hide_system and idx_name.startswith("."):
            continue
        if filter_text and filter_text.strip().lower() not in idx_name.lower():
            continue
        
        shown_indices_count += 1
        total_docs += int(idx.get("docs.count", "0"))

    html_parts = [
        f"""
        <style>
            .cbl-wrap {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; font-size: 13px; color: #212529; background: #ffffff; }}
            .cbl-banner {{ background: {bg_col}; color: {txt_col}; border: 1px solid {border_col}; padding: 11px 16px; border-radius: 6px; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; box-shadow: 0 1px 2px rgba(0,0,0,0.04); }}
            .cbl-status-pill {{ background: {badge_bg}; color: #ffffff; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 12px; }}
            .cbl-table-box {{ overflow-x: auto; border-radius: 6px; border: 1px solid #dee2e6; background: #ffffff; box-shadow: 0 1px 3px rgba(0,0,0,0.05); }}
            .cbl-table {{ width: 100%; border-collapse: collapse; background: #ffffff; color: #212529; min-width: 820px; }}
            .cbl-table th, .cbl-table td {{ border: 1px solid #dee2e6; padding: 9px 10px; vertical-align: top; }}
            .cbl-table th {{ background: #f8f9fa; color: #212529; text-align: left; position: sticky; top: 0; border-bottom: 2px solid #ced4da; }}
            .cbl-table tbody tr:nth-child(even) {{ background-color: #fcfcfd; }}
            .cbl-table tbody tr:hover {{ background-color: #f1f5f9; }}
            .cbl-node-title {{ font-weight: 700; font-size: 13px; color: #111827; margin-bottom: 4px; }}
            .cbl-node-meta {{ font-size: 11px; color: #495057; line-height: 1.45; }}
            .cbl-idx-name {{ font-weight: 600; color: #0d6efd; font-size: 13px; word-break: break-all; }}
            .cbl-idx-closed {{ color: #6c757d; text-decoration: line-through; }}
            .cbl-idx-meta {{ font-size: 11px; color: #6c757d; margin-top: 3px; }}
            .shard-badge {{
                display: inline-block; padding: 3px 7px; margin: 2px; border-radius: 4px;
                font-size: 11px; font-weight: 700; min-width: 25px; text-align: center; cursor: default;
            }}
            .shard-p {{ background: #2e7d32; color: #ffffff; border: 1.5px solid #1b5e20; }}
            .shard-r {{ background: #e8f5e9; color: #1b5e20; border: 1.5px dashed #43a047; }}
            .shard-reloc {{ background: #fff3e0; color: #e65100; border: 1.5px solid #fb8c00; }}
            .shard-init {{ background: #e1f5fe; color: #01579b; border: 1.5px solid #039be5; }}
            .shard-unassigned {{ background: #ffebee; color: #b71c1c; border: 1.5px solid #e53935; }}
            .cbl-legend {{ margin-bottom: 8px; font-size: 12px; color: #495057; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; background: #f8f9fa; padding: 6px 12px; border-radius: 5px; border: 1px solid #e9ecef; }}
        </style>
        <div class="cbl-wrap">
            <div class="cbl-banner">
                <div>
                    <strong>CLUSTER: {html.escape(str(health.get('cluster_name', '-')))}</strong> &nbsp;|&nbsp;
                    <span class="cbl-status-pill">{status.upper()}</span>
                </div>
                <div>
                    Nodes: <strong>{health.get('number_of_nodes', 0)}</strong> &nbsp;|&nbsp;
                    Data Nodes: <strong>{health.get('number_of_data_nodes', 0)}</strong> &nbsp;|&nbsp;
                    Active Shards: <strong>{health.get('active_shards', 0)}</strong> &nbsp;|&nbsp;
                    Relocating: <strong>{health.get('relocating_shards', 0)}</strong> &nbsp;|&nbsp;
                    Initializing: <strong>{health.get('initializing_shards', 0)}</strong> &nbsp;|&nbsp;
                    Unassigned: <strong>{health.get('unassigned_shards', 0)}</strong>
                </div>
            </div>
            <div class="cbl-banner">
                <div>
                    <strong>Total Docs: {int(total_docs):,}</strong>
                </div>
                <div>
                    ES Indices: <strong>{int(shown_indices_count):,}</strong> &nbsp;|&nbsp;
                </div>
            </div>
            <div class="cbl-legend">
                <span><strong>샤드 범례:</strong></span>
                <span><span class="shard-badge shard-p">P0</span> Primary (실선)</span>
                <span><span class="shard-badge shard-r">R0</span> Replica (점선)</span>
                <span><span class="shard-badge shard-reloc">P0</span> Relocating</span>
                <span><span class="shard-badge shard-init">R0</span> Initializing</span>
                <span><span class="shard-badge shard-unassigned">R0</span> Unassigned</span>
            </div>
            <div class="cbl-table-box">
            <table class="cbl-table">
                <thead>
                    <tr>
                        <th style="width: 240px;">Index (Docs / Size)</th>
                        <th style="width: 115px;">Unassigned</th>
        """
    ]

    for n in nodes:
        n_name = n.get("name", "-")
        is_master = "★ " if n.get("master") == "*" else ""
        alloc = alloc_map.get(n_name, {})
        disk_pct = alloc.get("disk.percent", "-")
        shard_cnt = alloc.get("shards", "0")
        cpu_pct = n.get("cpu", "-")
        heap_pct = n.get("heap.percent", "-")

        html_parts.append(
            f"""
            <th style="min-width: 165px;">
                <div class="cbl-node-title">{is_master}{html.escape(n_name)}</div>
                <div class="cbl-node-meta">
                    IP: {html.escape(str(n.get('ip', '-')))} | Role: {html.escape(str(n.get('node.role', '-')))}<br>
                    Shards: <strong>{shard_cnt}</strong> | CPU: {cpu_pct}%
                    <div style="margin-top:3px;">Heap: {heap_pct}% {make_light_bar(heap_pct, '#0288d1')}</div>
                    <div style="margin-top:3px;">Disk: {disk_pct}% {make_light_bar(disk_pct, '#2e7d32')}</div>
                </div>
            </th>
            """
        )

    html_parts.append("</tr></thead><tbody>")

    shown_count = 0
    for idx in indices:
        idx_name = idx.get("index", "")
        if hide_system and idx_name.startswith("."):
            continue
        if filter_text and filter_text.strip().lower() not in idx_name.lower():
            continue

        shown_count += 1
        idx_health = idx.get("health", "unknown")
        idx_status = idx.get("status", "open")
        dot = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(idx_health, "⚪")
        docs = idx.get("docs.count", "0")
        size = idx.get("store.size", "0b")
        pri = idx.get("pri", "-")
        rep = idx.get("rep", "-")
        closed_cls = "cbl-idx-closed" if idx_status == "close" else ""
        closed_tag = " [CLOSED]" if idx_status == "close" else ""

        idx_shards = [s for s in shards if s.get("index") == idx_name]
        node_cells = {n: [] for n in node_names}
        unassigned_cells = []

        for s in sorted(idx_shards, key=lambda x: (int(x.get("shard", 0)), x.get("prirep", ""))):
            s_num = s.get("shard", "?")
            is_pri = s.get("prirep") == "p"
            state = s.get("state", "")
            label = f"{'P' if is_pri else 'R'}{s_num}"
            tooltip = (
                f"Index: {idx_name} | Shard: {label} ({'Primary' if is_pri else 'Replica'}) | "
                f"State: {state} | Docs: {s.get('docs', '-')} | Size: {s.get('store', '-')}"
            )

            if state == "UNASSIGNED" or not s.get("node"):
                unassigned_cells.append(
                    f'<span class="shard-badge shard-unassigned" title="{html.escape(tooltip)}">{label}</span>'
                )
            else:
                if state == "RELOCATING":
                    css_cls = "shard-reloc"
                elif state == "INITIALIZING":
                    css_cls = "shard-init"
                else:
                    css_cls = "shard-p" if is_pri else "shard-r"

                target_node = s.get("node")
                if target_node in node_cells:
                    node_cells[target_node].append(
                        f'<span class="shard-badge {css_cls}" title="{html.escape(tooltip)}">{label}</span>'
                    )

        html_parts.append(
            f"""
            <tr>
                <td>
                    <div class="cbl-idx-name {closed_cls}">{dot} {html.escape(idx_name)}{closed_tag}</div>
                    <div class="cbl-idx-meta">Docs: {int(docs):,} | Size: {size} | {pri}P / {rep}R</div>
                </td>
                <td>{''.join(unassigned_cells) if unassigned_cells else '<span style="color:#adb5bd;">-</span>'}</td>
            """
        )

        for n in node_names:
            badges = "".join(node_cells[n])
            html_parts.append(f"<td>{badges if badges else '<span style=color:#ced4da;>-</span>'}</td>")

        html_parts.append("</tr>")

    if shown_count == 0:
        colspan = len(node_names) + 2
        html_parts.append(
            f"<tr><td colspan='{colspan}' style='text-align:center; padding:24px; color:#6c757d; background:#ffffff;'>표시할 인덱스가 없습니다.</td></tr>"
        )

    html_parts.append("</tbody></table></div></div>")
    return "".join(html_parts)


# ==========================================
# 3. 대시보드 데이터 로드 및 드롭다운 동기화
# ==========================================
def load_dashboard(url, user, pw, filter_text, hide_system):
    status, health_text = es_request(url, "GET", "_cluster/health", None, user, pw)
    if status != 200:
        err_html = (
            f"<div style='padding:15px; background:#ffebee; color:#b71c1c; border:1px solid #ef9a9a; border-radius:6px;'>"
            f"<strong>Elasticsearch 연결 실패 (HTTP {status})</strong><br>{html.escape(health_text)}</div>"
        )
        empty_dd = gr.Dropdown(choices=[], value=None)
        empty_ms = gr.Dropdown(choices=[], value=[])
        return err_html, empty_dd, empty_dd, empty_dd, empty_dd, empty_dd, empty_ms

    health = json.loads(health_text)

    _, nodes_text = es_request(
        url, "GET", "_cat/nodes?format=json&h=name,ip,heap.percent,ram.percent,cpu,node.role,master&s=name", None, user, pw
    )
    nodes = json.loads(nodes_text) if nodes_text else []

    _, alloc_text = es_request(
        url, "GET", "_cat/allocation?format=json&h=node,shards,disk.percent", None, user, pw
    )
    allocs = json.loads(alloc_text) if alloc_text else []

    _, indices_text = es_request(
        url, "GET", "_cat/indices?format=json&h=health,status,index,pri,rep,docs.count,store.size&s=index", None, user, pw
    )
    indices = json.loads(indices_text) if indices_text else []

    _, shards_text = es_request(
        url, "GET", "_cat/shards?format=json&h=index,shard,prirep,state,docs,store,node", None, user, pw
    )
    shards = json.loads(shards_text) if shards_text else []

    board_html = build_cerebro_light_html(health, nodes, allocs, indices, shards, filter_text, hide_system)

    node_names = [n["name"] for n in nodes]
    index_names = [i["index"] for i in indices]

    first_idx = index_names[0] if index_names else None
    first_node = node_names[0] if node_names else None

    return (
        board_html,
        gr.Dropdown(choices=index_names, value=first_idx),  # reroute_idx
        gr.Dropdown(choices=index_names, value=first_idx),  # mgmt_idx
        gr.Dropdown(choices=index_names, value=first_idx),  # exp_idx
        gr.Dropdown(choices=node_names, value=first_node),  # from_node
        gr.Dropdown(choices=node_names, value=first_node),  # to_node
        gr.Dropdown(choices=node_names, value=[]),          # exclude_nodes_ms
    )


# ==========================================
# 4. 샤드 재배치 / 노드 드레이닝 / 클러스터 설정
# ==========================================
def execute_reroute(url, user, pw, action, index_name, shard_num, from_node, to_node):
    if not index_name:
        return "대상 인덱스를 선택하세요."
    shard_id = int(shard_num)

    if action == "move":
        cmd = {"move": {"index": index_name, "shard": shard_id, "from_node": from_node, "to_node": to_node}}
    elif action == "allocate_replica":
        cmd = {"allocate_replica": {"index": index_name, "shard": shard_id, "node": to_node}}
    else:
        cmd = {
            "allocate_empty_primary": {
                "index": index_name,
                "shard": shard_id,
                "node": to_node,
                "accept_data_loss": True,
            }
        }

    status, text = es_request(url, "POST", "_cluster/reroute", json.dumps({"commands": [cmd]}), user, pw)
    return f"HTTP {status} {format_json(text)}"


def set_node_exclude(url, user, pw, nodes_to_exclude):
    val = ",".join(nodes_to_exclude) if nodes_to_exclude else None
    payload = json.dumps({"transient": {"cluster.routing.allocation.exclude._name": val}})
    status, text = es_request(url, "PUT", "_cluster/settings", payload, user, pw)
    return f"HTTP {status} (Exclude Nodes: {val}) {format_json(text)}"


def set_allocation_enable(url, user, pw, mode):
    payload = json.dumps({"transient": {"cluster.routing.allocation.enable": mode}})
    status, text = es_request(url, "PUT", "_cluster/settings", payload, user, pw)
    return f"HTTP {status} (Allocation Mode: {mode}) {format_json(text)}"


def explain_allocation(url, user, pw, index_name, shard_num, shard_type):
    if not index_name:
        return "인덱스를 선택하세요."
    payload = json.dumps({
        "index": index_name,
        "shard": int(shard_num),
        "primary": shard_type == "Primary",
    })
    status, text = es_request(url, "POST", "_cluster/allocation/explain", payload, user, pw)
    return f"HTTP {status} {format_json(text)}"


# ==========================================
# 5. 인덱스 및 Alias 관리
# ==========================================
def create_index(url, user, pw, index_name, shards, replicas):
    if not index_name.strip():
        return "생성할 인덱스 이름을 입력하세요."
    payload = json.dumps({
        "settings": {
            "number_of_shards": int(shards),
            "number_of_replicas": int(replicas),
        }
    })
    status, text = es_request(url, "PUT", index_name.strip(), payload, user, pw)
    return f"HTTP {status} {format_json(text)}"


def update_replicas(url, user, pw, index_name, replicas):
    if not index_name:
        return "대상 인덱스를 선택하세요."
    payload = json.dumps({"index": {"number_of_replicas": int(replicas)}})
    status, text = es_request(url, "PUT", f"{index_name}/_settings", payload, user, pw)
    return f"HTTP {status} {format_json(text)}"


def index_action(url, user, pw, index_name, op):
    if not index_name:
        return "대상 인덱스를 선택하세요."
    if op == "DELETE":
        status, text = es_request(url, "DELETE", index_name, None, user, pw)
    else:
        status, text = es_request(url, "POST", f"{index_name}/{op}", None, user, pw)
    return f"HTTP {status} ({op} -> {index_name}) {format_json(text)}"


def manage_alias(url, user, pw, action_type, index_name, alias_name):
    if not index_name or not alias_name.strip():
        return "인덱스와 Alias 이름을 모두 입력하세요."
    op_key = "add" if action_type == "Add Alias" else "remove"
    payload = json.dumps({"actions": [{op_key: {"index": index_name, "alias": alias_name.strip()}}]})
    status, text = es_request(url, "POST", "_aliases", payload, user, pw)
    return f"HTTP {status} {format_json(text)}"


# ==========================================
# 6. REST 콘솔 실행
# ==========================================
def run_rest(url, user, pw, method, endpoint, body):
    status, text = es_request(url, method, endpoint, body, user, pw)
    return f"HTTP {status}", format_json(text)


# ==========================================
# 7. Gradio 라이트 테마 UI 구성
# ==========================================
light_theme = gr.themes.Default(
    primary_hue="blue",
    secondary_hue="slate",
    neutral_hue="slate",
).set(
    body_background_fill="#ffffff",
    body_background_fill_dark="#ffffff",
    block_background_fill="#ffffff",
    block_background_fill_dark="#ffffff",
    block_border_color="#dee2e6",
    block_border_color_dark="#dee2e6",
    input_background_fill="#ffffff",
    input_background_fill_dark="#ffffff",
    body_text_color="#212529",
    body_text_color_dark="#212529",
    block_label_text_color="#495057",
    block_label_text_color_dark="#495057",
)

initial_presets = load_presets()
first_preset_name = list(initial_presets.keys())[0]
first_preset_info = initial_presets[first_preset_name]

with gr.Blocks(title="Gradio Cerebro (Light Theme)", theme=light_theme) as demo:
    gr.Markdown("## 🔍 Gradio Cerebro — Elasticsearch Cluster & Shard Admin")

    # 상단 클러스터 프리셋 선택 및 연결 바
    with gr.Row():
        cluster_select = gr.Dropdown(
            label="📋 클러스터 리스트 선택",
            choices=list(initial_presets.keys()),
            value=first_preset_name,
            scale=2,
        )
        es_url = gr.Textbox(
            label="Cluster URL",
            value=first_preset_info.get("url", "http://localhost:9200"),
            scale=3,
        )
        es_user = gr.Textbox(
            label="Username",
            value=first_preset_info.get("username", ""),
            placeholder="elastic",
            scale=1,
        )
        es_pw = gr.Textbox(
            label="Password",
            value=first_preset_info.get("password", ""),
            type="password",
            placeholder="password",
            scale=1,
        )
        refresh_btn = gr.Button("🔄 연결 / 새로고침", variant="primary", scale=1)

    with gr.Accordion("⚙️ 클러스터 프리셋 추가 / 수정 / 삭제", open=False, visible=False):
        with gr.Row():
            preset_name_input = gr.Textbox(
                label="클러스터 별칭 (예: Prod-ES-01)",
                value=first_preset_name,
                scale=2,
            )
            save_preset_btn = gr.Button("💾 현재 연결 정보 저장/수정", variant="secondary", scale=1)
            del_preset_btn = gr.Button("🗑️ 선택 프리셋 삭제", variant="stop", scale=1)
        preset_msg = gr.Textbox(label="알림", interactive=False)

    with gr.Tabs():
        # [탭 1] Overview (Cerebro 라이트 샤드·노드 매트릭스)
        with gr.Tab("📊 Overview (Shard & Node Grid)"):
            with gr.Row():
                filter_input = gr.Textbox(label="인덱스 검색 필터", placeholder="인덱스 이름 일부 입력...", scale=3)
                hide_sys_chk = gr.Checkbox(label="시스템 인덱스(.으로 시작) 숨기기", value=True, scale=1)
                auto_refresh_chk = gr.Checkbox(label=f"⏱️ {INTERVAL}초 자동 새로고침", value=False, scale=1)

            cerebro_board = gr.HTML(
                "<div style='padding:24px; text-align:center; color:#6c757d; background:#f8f9fa; border:1px solid #dee2e6; border-radius:6px;'>상단에서 클러스터를 선택하고 <b>🔄 연결 / 새로고침</b> 버튼을 눌러주세요.</div>"
            )

        
        # [탭 2] Shard Reroute & Node Drain
        with gr.Tab("🔀 Shard Reroute & Node Drain", visible=False):
            gr.Markdown("### 1. 개별 샤드 수동 이동 및 강제 할당 (`_cluster/reroute`)")
            with gr.Row():
                reroute_action = gr.Dropdown(
                    choices=["move", "allocate_replica", "allocate_empty_primary"],
                    value="move",
                    label="Action",
                )
                reroute_idx = gr.Dropdown(label="Index", choices=[], allow_custom_value=True)
                reroute_shard = gr.Number(label="Shard 번호", value=0, precision=0)

            with gr.Row():
                from_node_dd = gr.Dropdown(label="From Node (move 시 필수)", choices=[], allow_custom_value=True)
                to_node_dd = gr.Dropdown(label="To Node", choices=[], allow_custom_value=True)
                reroute_btn = gr.Button("🚀 샤드 이동/할당 실행", variant="primary")

            gr.Markdown("---")
            with gr.Row():
                with gr.Column():
                    gr.Markdown("### 2. 노드 드레이닝 (특정 노드에서 샤드 전체 방출)")
                    exclude_nodes_ms = gr.Dropdown(
                        label="제외할 노드 선택 (비우고 적용 시 전체 복구)",
                        multiselect=True,
                        choices=[],
                    )
                    exclude_btn = gr.Button("🚫 노드 Exclude 적용 / 해제", variant="secondary")

                with gr.Column():
                    gr.Markdown("### 3. 클러스터 자동 샤드 분산(Allocation) 제어")
                    alloc_mode_radio = gr.Radio(
                        choices=["all", "primaries", "new_primaries", "none"],
                        value="all",
                        label="cluster.routing.allocation.enable",
                    )
                    alloc_mode_btn = gr.Button("⚙️ 분산 모드 적용", variant="secondary")

            gr.Markdown("---")
            gr.Markdown("### 4. 미할당(Unassigned) 샤드 원인 분석 (`_cluster/allocation/explain`)")
            with gr.Row():
                exp_idx = gr.Dropdown(label="Index", choices=[], allow_custom_value=True)
                exp_shard = gr.Number(label="Shard 번호", value=0, precision=0)
                exp_type = gr.Radio(choices=["Primary", "Replica"], value="Primary", label="Shard 유형")
                exp_btn = gr.Button("🔎 원인 분석")

            reroute_output = gr.Code(label="실행 및 분석 결과 (JSON)", language="json")

        # [탭 3] Index & Alias Management
        with gr.Tab("🛠️ Index & Alias Management", visible=False):
            with gr.Row():
                with gr.Column():
                    gr.Markdown("### ➕ 새 인덱스 생성")
                    new_idx_name = gr.Textbox(label="새 인덱스 이름", placeholder="my-index-01")
                    with gr.Row():
                        new_shards = gr.Number(label="Primary Shards", value=1, precision=0)
                        new_replicas = gr.Number(label="Replicas", value=1, precision=0)
                    create_idx_btn = gr.Button("인덱스 생성", variant="primary")

                with gr.Column():
                    gr.Markdown("### ⚙️ 기존 인덱스 제어 및 설정 변경")
                    mgmt_idx = gr.Dropdown(label="대상 인덱스 선택", choices=[], allow_custom_value=True)
                    with gr.Row():
                        upd_replicas = gr.Number(label="Replicas 수", value=1, precision=0)
                        upd_rep_btn = gr.Button("레플리카 변경")
                    with gr.Row():
                        open_btn = gr.Button("Open (_open)")
                        close_btn = gr.Button("Close (_close)")
                        refresh_idx_btn = gr.Button("Refresh (_refresh)")
                        flush_btn = gr.Button("Flush (_flush)")
                        merge_btn = gr.Button("Force Merge")
                        del_idx_btn = gr.Button("🗑️ Delete", variant="stop")

            gr.Markdown("---")
            gr.Markdown("### 🏷️ 인덱스 Alias(별칭) 관리")
            with gr.Row():
                alias_op = gr.Radio(choices=["Add Alias", "Remove Alias"], value="Add Alias", label="작업")
                alias_name_tb = gr.Textbox(label="Alias 이름", placeholder="my-index-alias")
                alias_btn = gr.Button("Alias 적용", variant="secondary")

            mgmt_output = gr.Code(label="작업 결과 (JSON)", language="json")

        # [탭 4] REST API Console
        with gr.Tab("⚡ REST Console", visible=False):
            with gr.Row():
                method_dd = gr.Dropdown(choices=["GET", "POST", "PUT", "DELETE", "HEAD"], value="GET", label="Method", scale=1)
                endpoint_tb = gr.Textbox(value="_cat/allocation?v", label="Endpoint", scale=4)
                rest_btn = gr.Button("▶ 실행 (Send)", variant="primary", scale=1)

            query = {
                "query": {
                    "match_all": {}
                        },
                    "size": 10
                }
            
            with gr.Row():
                req_body = gr.Code(
                    label="Request Body (JSON)",
                    language="json",
                    value=f"{query}",
                )
                with gr.Column():
                    res_status = gr.Textbox(label="Status", interactive=False)
                    res_body = gr.Code(label="Response", language="json", interactive=False)

    timer = gr.Timer(value=INTERVAL, active=False)

    dashboard_outputs = [
        cerebro_board,
        reroute_idx,
        mgmt_idx,
        exp_idx,
        from_node_dd,
        to_node_dd,
        exclude_nodes_ms,
    ]

    # 클러스터 프리셋 선택 시 URL/계정 자동 입력 후 대시보드 즉시 갱신
    cluster_select.change(
        fn=on_select_preset,
        inputs=cluster_select,
        outputs=[es_url, es_user, es_pw],
    ).then(
        fn=lambda name: name,
        inputs=cluster_select,
        outputs=preset_name_input,
    ).then(
        fn=load_dashboard,
        inputs=[es_url, es_user, es_pw, filter_input, hide_sys_chk],
        outputs=dashboard_outputs,
    )

    save_preset_btn.click(
        fn=add_or_update_preset,
        inputs=[preset_name_input, es_url, es_user, es_pw],
        outputs=[cluster_select, preset_msg],
    )

    del_preset_btn.click(
        fn=delete_preset,
        inputs=cluster_select,
        outputs=[cluster_select, es_url, es_user, es_pw, preset_msg],
    )

    refresh_btn.click(
        fn=load_dashboard,
        inputs=[es_url, es_user, es_pw, filter_input, hide_sys_chk],
        outputs=dashboard_outputs,
    )
    filter_input.change(
        fn=load_dashboard,
        inputs=[es_url, es_user, es_pw, filter_input, hide_sys_chk],
        outputs=dashboard_outputs,
    )
    hide_sys_chk.change(
        fn=load_dashboard,
        inputs=[es_url, es_user, es_pw, filter_input, hide_sys_chk],
        outputs=dashboard_outputs,
    )
    auto_refresh_chk.change(
        fn=lambda active: gr.Timer(active=active),
        inputs=auto_refresh_chk,
        outputs=timer,
    )
    timer.tick(
        fn=load_dashboard,
        inputs=[es_url, es_user, es_pw, filter_input, hide_sys_chk],
        outputs=dashboard_outputs,
    )

    reroute_btn.click(
        fn=execute_reroute,
        inputs=[es_url, es_user, es_pw, reroute_action, reroute_idx, reroute_shard, from_node_dd, to_node_dd],
        outputs=reroute_output,
    )
    exclude_btn.click(
        fn=set_node_exclude,
        inputs=[es_url, es_user, es_pw, exclude_nodes_ms],
        outputs=reroute_output,
    )
    alloc_mode_btn.click(
        fn=set_allocation_enable,
        inputs=[es_url, es_user, es_pw, alloc_mode_radio],
        outputs=reroute_output,
    )
    exp_btn.click(
        fn=explain_allocation,
        inputs=[es_url, es_user, es_pw, exp_idx, exp_shard, exp_type],
        outputs=reroute_output,
    )

    create_idx_btn.click(
        fn=create_index,
        inputs=[es_url, es_user, es_pw, new_idx_name, new_shards, new_replicas],
        outputs=mgmt_output,
    )
    upd_rep_btn.click(
        fn=update_replicas,
        inputs=[es_url, es_user, es_pw, mgmt_idx, upd_replicas],
        outputs=mgmt_output,
    )
    open_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "_open"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)
    close_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "_close"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)
    refresh_idx_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "_refresh"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)
    flush_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "_flush"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)
    merge_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "_forcemerge"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)
    del_idx_btn.click(fn=lambda u, usr, p, i: index_action(u, usr, p, i, "DELETE"), inputs=[es_url, es_user, es_pw, mgmt_idx], outputs=mgmt_output)

    alias_btn.click(
        fn=manage_alias,
        inputs=[es_url, es_user, es_pw, alias_op, mgmt_idx, alias_name_tb],
        outputs=mgmt_output,
    )

    rest_btn.click(
        fn=run_rest,
        inputs=[es_url, es_user, es_pw, method_dd, endpoint_tb, req_body],
        outputs=[res_status, res_body],
    )

if __name__ == "__main__":
    ''' pip install gradio elasticsearch pandas pyyaml '''
    ''' offline install library on window to linux'''
    ''' ldd --version on Linux'''
    ''' pip download --platform manylinux2014_x86_64  --only-binary=:all: --no-binary=:none: -r requirements.txt --python-version 3.9 -d ./Gradio/ES_Cluster_Cerebro/offline_packages'''
    ''' pip download --platform manylinux2014_x86_64  --only-binary=:all: --no-binary=:none: pillow==11.1.0 --python-version 3.9 -d ./Gradio/ES_Cluster_Cerebro/offline_packages'''
    ''' pip install ./pillow....whl --no-deps  '''
    ''' pip install --no-index --find-links=./offline_packages -r requirements.txt'''
    demo.launch(server_name="0.0.0.0", server_port=7860)
    # demo.launch(auth = (os.getenv('GRADIO_USER'),os.getenv('GRADIO_PASSWORD')), server_name="0.0.0.0", server_port=7860)
