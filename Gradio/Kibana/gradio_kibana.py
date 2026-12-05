import gradio as gr
import requests
import json
import re
from urllib3.exceptions import InsecureRequestWarning

# 로컬/테스트 환경의 자체 서명 SSL 인증서 경고 무시
requests.packages.urllib3.disable_warnings(category=InsecureRequestWarning)

def test_es_connection(url, username, password, verify_ssl):
    """Elasticsearch 클러스터 연결 및 인증 테스트"""
    url = url.strip().rstrip("/")
    if not url:
        return (
            "❌ URL을 입력해주세요.",
            gr.update(visible=True),   # 안내 문구 유지
            gr.update(visible=False),  # Dev Tools 숨김
            False                      # 연결 상태 False
        )
    
    try:
        auth = (username, password) if username else None
        res = requests.get(url, auth=auth, verify=verify_ssl, timeout=5)
        if res.status_code == 200:
            info = res.json()
            cluster_name = info.get("cluster_name", "unknown")
            version = info.get("version", {}).get("number", "unknown")
            return (
                f"✅ 연결 성공! (Cluster: {cluster_name}, Version: {version})",
                gr.update(visible=False),  # 안내 문구 숨김
                gr.update(visible=True),   # Dev Tools 활성화
                True                       # 연결 상태 True
            )
        elif res.status_code == 401:
            return (
                "🔒 인증 대기 중 (HTTP 401): 유효한 Username / Password를 입력해주세요.",
                gr.update(visible=True),
                gr.update(visible=False),
                False
            )
        else:
            return (
                f"❌ 인증/연결 실패 (HTTP {res.status_code}): {res.text}",
                gr.update(visible=True),
                gr.update(visible=False),
                False
            )
    except Exception as e:
        return (
            f"❌ 연결 오류: {str(e)}",
            gr.update(visible=True),
            gr.update(visible=False),
            False
        )

def auto_connect_on_input(url, username, password, verify_ssl):
    """URL, Username, Password 또는 SSL 설정 입력 시 자동으로 연결 시도"""
    url_clean = (url or "").strip()
    if not url_clean or not (url_clean.startswith("http://") or url_clean.startswith("https://")):
        return (
            "⚠️ 올바른 Elasticsearch URL(http:// 또는 https://)을 입력해주세요.",
            gr.update(visible=True),
            gr.update(visible=False),
            False
        )
    return test_es_connection(url_clean, username, password, verify_ssl)

def parse_query_at_cursor(full_text, cursor_pos):
    """커서 위치를 기준으로 Kibana Dev Tools 형식의 단일 쿼리 블록 추출"""
    if not full_text.strip():
        return None, None, None, "쿼리를 입력해주세요."
    
    try:
        cursor_pos = int(float(cursor_pos))
    except (ValueError, TypeError):
        cursor_pos = 0

    lines = full_text.splitlines(keepends=True)
    
    # 커서가 몇 번째 줄(0-indexed)에 있는지 계산
    current_char = 0
    cursor_line = 0
    for idx, line in enumerate(lines):
        if current_char <= cursor_pos <= current_char + len(line):
            cursor_line = idx
            break
        current_char += len(line)
    else:
        cursor_line = max(0, len(lines) - 1)

    # HTTP Method로 시작하는 라인 패턴 (예: GET /index/_search)
    method_pattern = re.compile(r'^\s*(GET|POST|PUT|DELETE|HEAD)\s+(\S+)', re.IGNORECASE)
    
    # 모든 쿼리의 시작 줄 인덱스 찾기
    block_starts = [i for i, line in enumerate(lines) if method_pattern.match(line)]
    
    if not block_starts:
        return None, None, None, "❌ 유효한 HTTP 메서드(GET, POST, PUT, DELETE, HEAD)로 시작하는 쿼리를 찾을 수 없습니다."

    # 커서 위치보다 위거나 같은 가장 가까운 시작 줄 선택
    selected_start = block_starts[0]
    for start_idx in block_starts:
        if start_idx <= cursor_line:
            selected_start = start_idx
        else:
            break

    # 다음 쿼리 시작 전까지를 현재 블록으로 지정
    next_starts = [s for s in block_starts if s > selected_start]
    selected_end = next_starts[0] if next_starts else len(lines)
    
    block_lines = lines[selected_start:selected_end]
    
    # 첫 줄에서 Method와 Endpoint 파싱
    first_line = block_lines[0].strip()
    match = method_pattern.match(first_line)
    method = match.group(1).upper()
    path = match.group(2)
    
    # 나머지 줄에서 주석(//, #) 및 공백 제거 후 Body 추출
    body_lines = []
    for line in block_lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("#"):
            continue
        body_lines.append(line)
        
    body_str = "".join(body_lines).strip()
    return method, path, body_str, None

def execute_selected_query(is_connected, url, username, password, verify_ssl, full_text, cursor_pos):
    """연결 완료 상태 확인 후 추출된 단일 쿼리를 Elasticsearch로 전송"""
    if not is_connected:
        return "🔒 Elasticsearch 연결이 완료되지 않았습니다. 상단에서 먼저 로그인 및 연결 테스트를 완료해주세요."

    url = url.strip().rstrip("/")
    if not url:
        return "❌ 상단에서 Elasticsearch 연결 설정을 먼저 완료해주세요."

    method, path, body_str, err = parse_query_at_cursor(full_text, cursor_pos)
    if err:
        return err

    target_url = f"{url}/{path.lstrip('/')}"
    auth = (username, password) if username else None
    headers = {"Content-Type": "application/json"}

    # Body가 있는 경우 JSON 유효성 검사
    data = None
    if body_str:
        try:
            json.loads(body_str)
            data = body_str.encode("utf-8")
        except json.JSONDecodeError as e:
            return f"❌ JSON 문법 오류 (선택된 쿼리: {method} {path}):\n{str(e)}"

    try:
        response = requests.request(
            method=method,
            url=target_url,
            auth=auth,
            headers=headers,
            data=data,
            verify=verify_ssl,
            timeout=15
        )
        
        header_info = f"// 실행된 쿼리: {method} {path}\n// Status: {response.status_code} {response.reason}\n\n"
        try:
            formatted_json = json.dumps(response.json(), indent=2, ensure_ascii=False)
            return header_info + formatted_json
        except ValueError:
            return header_info + response.text
            
    except Exception as e:
        return f"❌ 요청 실행 중 오류 발생:\n{str(e)}"

# 기본 예제 쿼리
SAMPLE_QUERIES = """// 1. 클러스터 상태 확인
GET /_cluster/health

// 2. 인덱스 목록 조회
GET /_cat/indices?v

// 3. 검색 쿼리 예제 (여기에 커서를 두고 Ctrl+Enter 또는 실행 버튼을 누르세요)
POST /my-index/_search
{
  "query": {
    "match_all": {}
  },
  "size": 5
}
"""

# 커서 위치 추출용 JS 함수 (버튼 클릭 시 실행)
GET_CURSOR_JS = """
(is_conn, url, user, pw, ssl, query_text, dummy_pos) => {
    const textarea = document.querySelector('#dev_tools_editor textarea');
    const pos = textarea ? textarea.selectionStart : 0;
    return [is_conn, url, user, pw, ssl, query_text, pos];
}
"""

# Query DSL Editor 포커스 시 Ctrl+Enter (또는 Cmd+Enter) 단축키로 즉시 실행
SHORTCUT_JS = """
() => {
    document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
            const editor = document.querySelector('#dev_tools_editor textarea');
            if (editor && document.activeElement === editor) {
                e.preventDefault();
                e.stopPropagation();
                const runBtn = document.querySelector('#run_selected_btn');
                if (runBtn) runBtn.click();
            }
        }
    }, true);
}
"""

# 좌우 에디터 세로 높이 동기화, Response Output 내부 프레임 제거, 흰색 배경, 가로 스크롤 제거 CSS
CUSTOM_CSS = """
/* 좌측 실행 버튼 높이 고정 */
#run_selected_btn {
    height: 42px !important;
    min-height: 42px !important;
}

/* 좌측 Query DSL Editor: 브라우저 창 높이에 맞춰 자동 조절 */
#dev_tools_editor textarea {
    height: calc(100vh - 360px) !important;
    min-height: 320px !important;
    max-height: none !important;
    resize: none !important;
    overflow-y: auto !important;
    overflow-x: hidden !important;
    white-space: pre-wrap !important;
    word-break: break-word !important;
    font-family: 'JetBrains Mono', 'Fira Code', 'Consolas', monospace !important;
    font-size: 13.5px !important;
    line-height: 1.6 !important;
}

/* 우측 Response Output: 내부 이중 프레임 제거, 흰색 배경 및 좌측과 세로 높이 동기화 */
#dev_tools_output,
#dev_tools_output > div,
#dev_tools_output .cm-editor {
    background-color: #ffffff !important;
    border: none !important;
    box-shadow: none !important;
    outline: none !important;
}
#dev_tools_output .cm-editor {
    height: calc(100vh - 308px) !important;
    min-height: 372px !important;
    border-radius: 8px !important;
}
#dev_tools_output .cm-editor.cm-focused {
    outline: none !important;
}
#dev_tools_output .cm-gutters {
    background-color: #ffffff !important;
    border-right: none !important;
}
#dev_tools_output .cm-activeLine,
#dev_tools_output .cm-activeLineGutter {
    background-color: transparent !important;
}
#dev_tools_output .cm-scroller {
    background-color: #ffffff !important;
    overflow-x: hidden !important;
    overflow-y: auto !important;
    font-family: 'JetBrains Mono', 'Fira Code', 'Consolas', monospace !important;
    font-size: 13.5px !important;
    line-height: 1.6 !important;
}
#dev_tools_output .cm-content,
#dev_tools_output .cm-line {
    white-space: pre-wrap !important;
    word-break: break-word !important;
    overflow-wrap: anywhere !important;
}
"""

with gr.Blocks(title="Kibana Dev Tools Clone", theme=gr.themes.Soft(), css=CUSTOM_CSS, js=SHORTCUT_JS) as demo:
    gr.Markdown("## 🔍 Elasticsearch 로그인 & Dev Tools Console")
    
    # 연결 성공 여부를 저장하는 상태 변수
    is_connected_state = gr.State(value=False)

    # 1. 로그인 / 연결 설정 영역 (입력 시 자동 연결)
    with gr.Accordion("🔐 Elasticsearch 연결 설정 (URL · ID · PW 입력 시 자동 연결)", open=True):
        with gr.Row():
            es_url = gr.Textbox(label="Elasticsearch URL", placeholder="https://localhost:9200", value="http://localhost:9200", scale=2)
            es_user = gr.Textbox(label="Username", placeholder="elastic", scale=1)
            es_pass = gr.Textbox(label="Password", type="password", placeholder="비밀번호 입력", scale=1)
            verify_ssl = gr.Checkbox(label="SSL 인증서 검증", value=False, scale=0)
        
        with gr.Row():
            connect_btn = gr.Button("수동 재연결", variant="secondary", scale=1)
            conn_status = gr.Textbox(
                label="연결 상태",
                value="🔄 접속 대기 중 - URL 및 Username / Password를 입력하면 자동으로 연결됩니다.",
                interactive=False,
                scale=4
            )

    # 2-A. 미연결 시 표시되는 안내 문구
    with gr.Group(visible=True) as login_notice:
        gr.Markdown(
            """
            > 🔒 **Dev Tools Console 잠금 상태**  
            > 상단의 **Elasticsearch 연결 설정**에서 URL과 **Username / Password**를 입력하면 **자동으로 연결**되며 쿼리 실행창이 활성화됩니다.
            """
        )

    # 2-B. Dev Tools 쿼리 에디터 및 결과창 영역 (연결 완료 후에만 visible=True)
    with gr.Group(visible=False) as dev_tools_group:
        gr.Markdown("### 💻 Dev Tools Console (실행할 쿼리 블록 안에 커서를 두고 `Ctrl+Enter` 또는 실행 버튼을 누르세요)")
        with gr.Row(equal_height=True):
            with gr.Column(scale=1):
                # 실행 버튼을 Query DSL Editor 위로 배치
                run_btn = gr.Button(
                    "▶ 커서 위치 쿼리 실행 (Ctrl + Enter)",
                    variant="primary",
                    elem_id="run_selected_btn"
                )
                cursor_pos_state = gr.Number(value=0, visible=False)
                query_editor = gr.Textbox(
                    label="Query DSL Editor",
                    value=SAMPLE_QUERIES,
                    lines=20,
                    elem_id="dev_tools_editor"
                )
                
            with gr.Column(scale=1):
                result_viewer = gr.Code(
                    label="Response Output",
                    language="json",
                    lines=24,
                    # wrap_lines=True,
                    container=False,
                    elem_id="dev_tools_output"
                )

    # 앱 시작 시 초기 URL/인증 정보로 자동 연결 시도
    demo.load(
        fn=auto_connect_on_input,
        inputs=[es_url, es_user, es_pass, verify_ssl],
        outputs=[conn_status, login_notice, dev_tools_group, is_connected_state]
    )

    # URL, Username, Password, SSL 설정 변경 시 자동 연결 (입력 멈춤 후 0.6초 디바운스)
    for comp in [es_url, es_user, es_pass]:
        comp.change(
            fn=auto_connect_on_input,
            inputs=[es_url, es_user, es_pass, verify_ssl],
            outputs=[conn_status, login_notice, dev_tools_group, is_connected_state],
            trigger_mode="once",
            queue=False
        )
        comp.submit(
            fn=test_es_connection,
            inputs=[es_url, es_user, es_pass, verify_ssl],
            outputs=[conn_status, login_notice, dev_tools_group, is_connected_state]
        )

    verify_ssl.change(
        fn=auto_connect_on_input,
        inputs=[es_url, es_user, es_pass, verify_ssl],
        outputs=[conn_status, login_notice, dev_tools_group, is_connected_state]
    )

    # 수동 재연결 버튼 이벤트
    connect_btn.click(
        fn=test_es_connection,
        inputs=[es_url, es_user, es_pass, verify_ssl],
        outputs=[conn_status, login_notice, dev_tools_group, is_connected_state]
    )

    # 쿼리 실행 이벤트 (is_connected_state 검증 포함)
    run_btn.click(
        fn=execute_selected_query,
        inputs=[is_connected_state, es_url, es_user, es_pass, verify_ssl, query_editor, cursor_pos_state],
        outputs=[result_viewer],
        js=GET_CURSOR_JS
    )

if __name__ == "__main__":
    demo.launch()
