import errno
import fcntl
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from multiprocessing.managers import BaseManager
from typing import Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="Standalone Python RabbitMQ Server (Single Broker Process)")

BROKER_SOCK_HOST = "127.0.0.1"
BROKER_SOCK_PORT = int(os.getenv("RMQ_BROKER_PORT", "18765"))
BROKER_AUTHKEY = b"python-rmq-shared-broker-key"
BROKER_LOCK_FILE = os.getenv("RMQ_BROKER_LOCK", "./python_rmq_broker.lock")


# ==========================================
# 1. 단일 프로세스 인메모리 브로커 엔진 (스레드 안전)
# ==========================================
class InMemoryRabbitMQCore:
    """
    단일 브로커 데몬 프로세스 내부에서만 실행되는 순수 인메모리 브로커.
    Uvicorn/Gunicorn 워커 4개가 동시에 접근해도 동일한 단일 인스턴스를 공유합니다.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self.exchanges: Dict[str, str] = {
            "": "direct",
            "amq.direct": "direct",
            "amq.topic": "topic",
            "amq.fanout": "fanout",
        }
        self.queues: Dict[str, List[Dict]] = {}
        self.queue_meta: Dict[str, Dict] = {}
        self.bindings: List[Dict] = []
        self.stats: Dict[str, int] = {"published": 0, "consumed": 0}

        # 초기 샘플 큐 생성
        self.declare_queue("order.queue")
        self.declare_queue("payment.queue")

    def declare_exchange(self, name: str, ex_type: str = "direct"):
        if ex_type not in ("direct", "topic", "fanout"):
            raise ValueError("지원하지 않는 Exchange 타입입니다 (direct, topic, fanout).")
        with self._lock:
            self.exchanges[name] = ex_type

    def delete_exchange(self, name: str):
        if name in ("", "amq.direct", "amq.topic", "amq.fanout"):
            raise ValueError("기본 Exchange는 삭제할 수 없습니다.")
        with self._lock:
            self.exchanges.pop(name, None)
            self.bindings = [b for b in self.bindings if b["exchange"] != name]

    def declare_queue(self, name: str, durable: bool = True):
        with self._lock:
            if name not in self.queues:
                self.queues[name] = []
                self.queue_meta[name] = {
                    "durable": durable,
                    "state": "running",
                    "consumers": 0,
                }
                self.bindings.append({"exchange": "", "queue": name, "routing_key": name})

    def delete_queue(self, name: str):
        with self._lock:
            if name not in self.queues:
                raise KeyError("존재하지 않는 큐입니다.")
            del self.queues[name]
            del self.queue_meta[name]
            self.bindings = [b for b in self.bindings if b["queue"] != name]

    def purge_queue(self, name: str):
        with self._lock:
            if name not in self.queues:
                raise KeyError("존재하지 않는 큐입니다.")
            self.queues[name].clear()

    def bind_queue(self, exchange: str, queue: str, routing_key: str):
        with self._lock:
            if exchange not in self.exchanges:
                raise KeyError("존재하지 않는 Exchange입니다.")
            if queue not in self.queues:
                raise KeyError("존재하지 않는 큐입니다.")
            binding = {"exchange": exchange, "queue": queue, "routing_key": routing_key}
            if binding not in self.bindings:
                self.bindings.append(binding)

    def _match_topic(self, pattern: str, routing_key: str) -> bool:
        p_parts = pattern.split(".")
        r_parts = routing_key.split(".")

        def match(pi: int, ri: int) -> bool:
            if pi == len(p_parts) and ri == len(r_parts):
                return True
            if pi == len(p_parts):
                return False
            if p_parts[pi] == "#":
                return match(pi + 1, ri) or (ri < len(r_parts) and match(pi, ri + 1))
            if ri < len(r_parts) and (p_parts[pi] == "*" or p_parts[pi] == r_parts[ri]):
                return match(pi + 1, ri + 1)
            return False

        return match(0, 0)

    def publish(self, exchange: str, routing_key: str, payload: str) -> int:
        with self._lock:
            if exchange not in self.exchanges:
                raise KeyError(f"Exchange '{exchange}'가 존재하지 않습니다.")

            ex_type = self.exchanges[exchange]
            target_queues = set()

            for b in self.bindings:
                if b["exchange"] != exchange:
                    continue
                if ex_type == "fanout":
                    target_queues.add(b["queue"])
                elif ex_type == "direct" and b["routing_key"] == routing_key:
                    target_queues.add(b["queue"])
                elif ex_type == "topic" and self._match_topic(b["routing_key"], routing_key):
                    target_queues.add(b["queue"])

            msg = {
                "id": str(uuid.uuid4())[:8],
                "exchange": exchange,
                "routing_key": routing_key,
                "payload": payload,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            }
            for q_name in target_queues:
                self.queues[q_name].append(msg)

            self.stats["published"] += 1
            return len(target_queues)

    def get_messages(self, queue: str, count: int = 5, requeue: bool = True) -> List[Dict]:
        with self._lock:
            if queue not in self.queues:
                raise KeyError("존재하지 않는 큐입니다.")
            q_list = self.queues[queue]
            items = list(q_list[:count])
            if not requeue and items:
                del q_list[:len(items)]
                self.stats["consumed"] += len(items)
            return items

    def get_overview(self) -> Dict:
        with self._lock:
            total_ready = sum(len(q) for q in self.queues.values())
            return {
                "object_totals": {
                    "queues": len(self.queues),
                    "exchanges": len(self.exchanges),
                    "bindings": len(self.bindings),
                },
                "queue_totals": {
                    "messages": total_ready,
                    "messages_ready": total_ready,
                    "messages_unacknowledged": 0,
                },
                "message_stats": dict(self.stats),
            }

    def list_exchanges(self) -> List[Dict]:
        with self._lock:
            return [
                {"name": k or "(AMQP default)", "raw_name": k, "type": v}
                for k, v in self.exchanges.items()
            ]

    def list_bindings(self) -> List[Dict]:
        with self._lock:
            return [
                {
                    "exchange": b["exchange"] or "(AMQP default)",
                    "queue": b["queue"],
                    "routing_key": b["routing_key"],
                }
                for b in self.bindings
            ]

    def list_queues(self) -> List[Dict]:
        with self._lock:
            result = []
            for name, q_list in self.queues.items():
                meta = self.queue_meta[name]
                q_len = len(q_list)
                result.append({
                    "name": name,
                    "state": meta["state"],
                    "durable": meta["durable"],
                    "messages_ready": q_len,
                    "messages_unacknowledged": 0,
                    "messages": q_len,
                    "consumers": meta["consumers"],
                })
            return result


# ==========================================
# 2. OS 파일 락 기반 단일 브로커 데몬 기동 (Address already in use 원천 차단)
# ==========================================
class BrokerManager(BaseManager):
    pass


_singleton_core = None


def _provide_broker():
    global _singleton_core
    if _singleton_core is None:
        _singleton_core = InMemoryRabbitMQCore()
    return _singleton_core


BrokerManager.register("get_broker", callable=_provide_broker)


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex((host, port)) == 0


def _serve_broker_daemon():
    """
    독립 서브프로세스(--broker-daemon)로 실행되어 단일 인메모리 브로커 서버를 운영합니다.
    """
    try:
        server_mgr = BrokerManager(address=(BROKER_SOCK_HOST, BROKER_SOCK_PORT), authkey=BROKER_AUTHKEY)
        server = server_mgr.get_server()
        server.serve_forever()
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            sys.exit(0)
        raise


class LazySharedBrokerProxy:
    """
    OS 레벨 파일 락(fcntl.flock)을 사용하여 4개 워커 중 정확히 단 1개만
    브로커 데몬 프로세스를 띄우도록 직렬화합니다.
    나머지 3개 워커는 bind()를 아예 시도하지 않으므로 Errno 48이 발생하지 않습니다.
    """

    def __init__(self):
        self._local = threading.local()
        self._thread_lock = threading.Lock()

    def _connect_client(self):
        mgr = BrokerManager(address=(BROKER_SOCK_HOST, BROKER_SOCK_PORT), authkey=BROKER_AUTHKEY)
        mgr.connect()
        return mgr.get_broker()

    def _ensure_broker_started_with_flock(self):
        # 락 파일 없이 이미 포트가 열려 있으면 즉시 통과
        if _is_port_open(BROKER_SOCK_HOST, BROKER_SOCK_PORT):
            return

        os.makedirs(os.path.dirname(BROKER_LOCK_FILE) or "/tmp", exist_ok=True)
        with open(BROKER_LOCK_FILE, "w") as lock_fp:
            # 프로세스 간 배타적 잠금 획득 (4개 워커가 순차 진입)
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            try:
                # 락 획득 후 다시 확인: 앞선 워커가 이미 띄웠으면 기동 생략
                if _is_port_open(BROKER_SOCK_HOST, BROKER_SOCK_PORT):
                    return

                # multiprocessing.Process 대신 깨끗한 독립 Python 프로세스로 데몬 기동
                subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__), "--broker-daemon"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

                # 포트가 열릴 때까지 락을 유지한 채 대기
                for _ in range(100):
                    if _is_port_open(BROKER_SOCK_HOST, BROKER_SOCK_PORT):
                        return
                    time.sleep(0.05)
            finally:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)

    def _get_client(self):
        client = getattr(self._local, "broker", None)
        if client is not None:
            return client

        with self._thread_lock:
            client = getattr(self._local, "broker", None)
            if client is not None:
                return client

            self._ensure_broker_started_with_flock()

            for _ in range(40):
                try:
                    client = self._connect_client()
                    self._local.broker = client
                    return client
                except Exception:
                    time.sleep(0.05)

            raise RuntimeError(f"공유 브로커 서버({BROKER_SOCK_HOST}:{BROKER_SOCK_PORT}) 연결에 실패했습니다.")

    def __getattr__(self, name):
        def method(*args, **kwargs):
            try:
                return getattr(self._get_client(), name)(*args, **kwargs)
            except (EOFError, BrokenPipeError, ConnectionResetError):
                self._local.broker = None
                return getattr(self._get_client(), name)(*args, **kwargs)
        return method


broker = LazySharedBrokerProxy()


# ==========================================
# 3. FastAPI 엔드포인트
# ==========================================
class ExchangeCreateReq(BaseModel):
    name: str
    type: str = "direct"


class QueueCreateReq(BaseModel):
    name: str
    durable: bool = True


class BindingCreateReq(BaseModel):
    exchange: str
    queue: str
    routing_key: str = ""


class PublishReq(BaseModel):
    exchange: str = ""
    routing_key: str
    payload: str


@app.get("/api/overview")
def get_overview():
    data = broker.get_overview()
    data["cluster_name"] = f"python-ram-rmq (Worker PID:{os.getpid()} -> Broker:{BROKER_SOCK_PORT})"
    data["version"] = "Python-RMQ-Server 3.4 (Flock Single-Daemon)"
    return data


@app.get("/api/exchanges")
def list_exchanges():
    return broker.list_exchanges()


@app.post("/api/exchanges")
def create_exchange(req: ExchangeCreateReq):
    try:
        broker.declare_exchange(req.name, req.type)
        return {"status": "created", "exchange": req.name}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/bindings")
def list_bindings():
    return broker.list_bindings()


@app.post("/api/bindings")
def create_binding(req: BindingCreateReq):
    try:
        broker.bind_queue(req.exchange, req.queue, req.routing_key)
        return {"status": "bound"}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/api/queues")
def list_queues():
    return broker.list_queues()


@app.post("/api/queues")
def create_queue(req: QueueCreateReq):
    broker.declare_queue(req.name, req.durable)
    return {"status": "created", "queue": req.name}


@app.delete("/api/queues/{queue_name}/purge")
def purge_queue(queue_name: str):
    try:
        broker.purge_queue(queue_name)
        return {"status": "purged"}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.delete("/api/queues/{queue_name}")
def delete_queue(queue_name: str):
    try:
        broker.delete_queue(queue_name)
        return {"status": "deleted"}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/publish")
def publish_message(req: PublishReq):
    try:
        routed_count = broker.publish(req.exchange, req.routing_key, req.payload)
        return {"status": "published", "routed_queues": routed_count}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/queues/{queue_name}/get")
def get_messages(queue_name: str, count: int = 5, requeue: bool = True):
    try:
        return broker.get_messages(queue_name, count=count, requeue=requeue)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


# ==========================================
# 4. 내장 웹 대시보드 UI (5초 자동 갱신)
# ==========================================
HTML_DASHBOARD = """<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>Standalone Python RabbitMQ Server (Shared Memory)</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #f4f6f8; color: #222; }
    header { background: #ff6600; color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
    header h1 { margin: 0; font-size: 18px; }
    .header-right { display: flex; align-items: center; gap: 14px; font-size: 13px; }
    .refresh-badge { background: rgba(0, 0, 0, 0.25); padding: 4px 10px; border-radius: 12px; display: flex; align-items: center; gap: 6px; }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: #4ade80; display: inline-block; }
    .dot.paused { background: #facc15; }
    .container { max-width: 1200px; margin: 20px auto; padding: 0 20px; }
    .cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 20px; }
    .card { background: #fff; padding: 16px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
    .card h3 { margin: 0 0 8px; font-size: 13px; color: #666; }
    .card .val { font-size: 24px; font-weight: bold; }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 20px; }
    .panel { background: #fff; padding: 18px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); margin-bottom: 20px; }
    .panel-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid #eee; }
    th { background: #fafafa; color: #555; }
    .badge { padding: 2px 8px; border-radius: 12px; font-size: 12px; background: #e6f4ea; color: #137333; }
    button { cursor: pointer; border: none; border-radius: 4px; padding: 6px 10px; font-size: 12px; }
    .btn-primary { background: #ff6600; color: #fff; }
    .btn-secondary { background: #e0e0e0; color: #333; }
    .btn-danger { background: #d93025; color: #fff; }
    .form-row { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
    input, select { padding: 7px; border: 1px solid #ccc; border-radius: 4px; font-size: 13px; }
    pre { background: #1e1e1e; color: #d4d4d4; padding: 12px; border-radius: 6px; overflow-x: auto; font-size: 13px; }
  </style>
</head>
<body>
  <header>
    <h1>Standalone Python RabbitMQ Server (Single-Master RAM)</h1>
    <div class="header-right">
      <span id="cluster-info">서버 가동 중...</span>
      <div class="refresh-badge">
        <span class="dot" id="refresh-dot"></span>
        <span id="refresh-status">5초 후 자동 갱신</span>
        <button class="btn-secondary" style="padding: 2px 8px; font-size: 11px;" id="toggle-refresh-btn" onclick="toggleAutoRefresh()">일시정지</button>
      </div>
    </div>
  </header>

  <div class="container">
    <div class="cards">
      <div class="card"><h3>Queues</h3><div class="val" id="stat-queues">0</div></div>
      <div class="card"><h3>Exchanges</h3><div class="val" id="stat-exchanges">0</div></div>
      <div class="card"><h3>Ready Messages</h3><div class="val" id="stat-ready">0</div></div>
      <div class="card"><h3>Published / Consumed</h3><div class="val" id="stat-flow">0 / 0</div></div>
    </div>

    <div class="grid-2">
      <div class="panel">
        <div class="panel-header"><strong>1. Exchange 생성 &amp; Queue 바인딩</strong></div>
        <div class="form-row">
          <input type="text" id="ex-name" placeholder="Exchange 이름" />
          <select id="ex-type">
            <option value="direct">direct</option>
            <option value="topic">topic</option>
            <option value="fanout">fanout</option>
          </select>
          <button class="btn-primary" onclick="createExchange()">Exchange 생성</button>
        </div>
        <div class="form-row">
          <input type="text" id="bind-ex" placeholder="Exchange (예: amq.topic)" />
          <input type="text" id="bind-q" placeholder="Queue 이름" />
          <input type="text" id="bind-key" placeholder="Routing Key (예: order.*)" />
          <button class="btn-secondary" onclick="createBinding()">바인딩 연결</button>
        </div>
      </div>

      <div class="panel">
        <div class="panel-header"><strong>2. Queue 생성 &amp; 메시지 발행 (Publish)</strong></div>
        <div class="form-row">
          <input type="text" id="new-q" placeholder="새 Queue 이름" />
          <button class="btn-primary" onclick="createQueue()">Queue 생성</button>
        </div>
        <div class="form-row">
          <input type="text" id="pub-ex" placeholder="Exchange (기본값: 빈칸)" />
          <input type="text" id="pub-key" placeholder="Routing Key (큐 이름)" />
          <input type="text" id="pub-body" placeholder='Payload (예: {"id":1})' style="flex:1;" />
          <button class="btn-primary" onclick="publishMsg()">발행</button>
        </div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <strong>Queues <small style="color:#666; font-weight:normal;" id="last-updated"></small></strong>
        <button class="btn-secondary" onclick="manualRefresh()">즉시 새로고침</button>
      </div>
      <table>
        <thead>
          <tr><th>Name</th><th>State</th><th>Ready</th><th>Total</th><th>Actions</th></tr>
        </thead>
        <tbody id="queue-tbody"></tbody>
      </table>
    </div>

    <div class="grid-2">
      <div class="panel">
        <div class="panel-header"><strong>Exchanges</strong></div>
        <table>
          <thead><tr><th>Name</th><th>Type</th></tr></thead>
          <tbody id="ex-tbody"></tbody>
        </table>
      </div>
      <div class="panel">
        <div class="panel-header"><strong>Bindings</strong></div>
        <table>
          <thead><tr><th>Exchange</th><th>Queue</th><th>Routing Key</th></tr></thead>
          <tbody id="bind-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="panel" id="preview-panel" style="display:none;">
      <div class="panel-header">
        <strong id="preview-title">메시지 조회 결과</strong>
        <button class="btn-secondary" onclick="document.getElementById('preview-panel').style.display='none'">닫기</button>
      </div>
      <pre id="preview-content"></pre>
    </div>
  </div>

  <script>
    const REFRESH_INTERVAL_SEC = 5;
    let countdown = REFRESH_INTERVAL_SEC;
    let autoRefreshEnabled = true;
    let isFetching = false;

    async function fetchNoCache(url) {
      const res = await fetch(url, { cache: 'no-store' });
      return res.json();
    }

    async function refreshAll() {
      if (isFetching) return;
      isFetching = true;
      try {
        const [ov, qs, exs, bds] = await Promise.all([
          fetchNoCache('/api/overview'),
          fetchNoCache('/api/queues'),
          fetchNoCache('/api/exchanges'),
          fetchNoCache('/api/bindings'),
        ]);

        document.getElementById('cluster-info').innerText = `${ov.cluster_name} | ${ov.version}`;
        document.getElementById('stat-queues').innerText = ov.object_totals.queues;
        document.getElementById('stat-exchanges').innerText = ov.object_totals.exchanges;
        document.getElementById('stat-ready').innerText = ov.queue_totals.messages_ready;
        document.getElementById('stat-flow').innerText = `${ov.message_stats.published} / ${ov.message_stats.consumed}`;

        document.getElementById('queue-tbody').innerHTML = qs.map(q => `
          <tr>
            <td><strong>${q.name}</strong></td>
            <td><span class="badge">${q.state}</span></td>
            <td>${q.messages_ready}</td>
            <td>${q.messages}</td>
            <td>
              <button class="btn-secondary" onclick="getMsgs('${q.name}', true)">미리보기 (Requeue)</button>
              <button class="btn-primary" onclick="getMsgs('${q.name}', false)">소비 (Ack)</button>
              <button class="btn-secondary" onclick="purgeQ('${q.name}')">비우기</button>
              <button class="btn-danger" onclick="deleteQ('${q.name}')">삭제</button>
            </td>
          </tr>
        `).join('');

        document.getElementById('ex-tbody').innerHTML = exs.map(e => `
          <tr><td>${e.name}</td><td>${e.type}</td></tr>
        `).join('');

        document.getElementById('bind-tbody').innerHTML = bds.map(b => `
          <tr><td>${b.exchange}</td><td>${b.queue}</td><td><code>${b.routing_key}</code></td></tr>
        `).join('');

        const now = new Date().toLocaleTimeString('ko-KR');
        document.getElementById('last-updated').innerText = `(최근 갱신: ${now})`;
      } catch (err) {
        console.error('갱신 오류:', err);
      } finally {
        isFetching = false;
      }
    }

    function manualRefresh() {
      countdown = REFRESH_INTERVAL_SEC;
      updateCountdownUI();
      refreshAll();
    }

    function toggleAutoRefresh() {
      autoRefreshEnabled = !autoRefreshEnabled;
      const btn = document.getElementById('toggle-refresh-btn');
      const dot = document.getElementById('refresh-dot');
      if (autoRefreshEnabled) {
        btn.innerText = '일시정지';
        dot.classList.remove('paused');
        countdown = REFRESH_INTERVAL_SEC;
      } else {
        btn.innerText = '재개';
        dot.classList.add('paused');
      }
      updateCountdownUI();
    }

    function updateCountdownUI() {
      const statusEl = document.getElementById('refresh-status');
      if (!autoRefreshEnabled) {
        statusEl.innerText = '자동 갱신 일시정지됨';
      } else {
        statusEl.innerText = `${countdown}초 후 자동 갱신`;
      }
    }

    setInterval(() => {
      if (!autoRefreshEnabled) return;
      countdown -= 1;
      if (countdown <= 0) {
        countdown = REFRESH_INTERVAL_SEC;
        refreshAll();
      }
      updateCountdownUI();
    }, 1000);

    async function createExchange() {
      const name = document.getElementById('ex-name').value.trim();
      const type = document.getElementById('ex-type').value;
      if (!name) return;
      await fetch('/api/exchanges', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ name, type })
      });
      document.getElementById('ex-name').value = '';
      manualRefresh();
    }

    async function createBinding() {
      const exchange = document.getElementById('bind-ex').value.trim();
      const queue = document.getElementById('bind-q').value.trim();
      const routing_key = document.getElementById('bind-key').value.trim();
      const res = await fetch('/api/bindings', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ exchange, queue, routing_key })
      });
      if (!res.ok) alert((await res.json()).detail);
      manualRefresh();
    }

    async function createQueue() {
      const name = document.getElementById('new-q').value.trim();
      if (!name) return;
      await fetch('/api/queues', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ name })
      });
      document.getElementById('new-q').value = '';
      manualRefresh();
    }

    async function publishMsg() {
      const exchange = document.getElementById('pub-ex').value.trim();
      const routing_key = document.getElementById('pub-key').value.trim();
      const payload = document.getElementById('pub-body').value;
      const res = await fetch('/api/publish', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ exchange, routing_key, payload })
      });
      if (!res.ok) return alert((await res.json()).detail);
      document.getElementById('pub-body').value = '';
      manualRefresh();
    }

    async function getMsgs(q, requeue) {
      const res = await fetch(`/api/queues/${q}/get?count=5&requeue=${requeue}`, { method: 'POST' });
      const data = await res.json();
      document.getElementById('preview-panel').style.display = 'block';
      document.getElementById('preview-title').innerText = `[${q}] ${requeue ? '메시지 미리보기 (큐 유지)' : '메시지 소비 완료 (큐에서 제거)'}`;
      document.getElementById('preview-content').innerText = JSON.stringify(data, null, 2);
      manualRefresh();
    }

    async function purgeQ(q) {
      await fetch(`/api/queues/${q}/purge`, { method: 'DELETE' });
      manualRefresh();
    }

    async function deleteQ(q) {
      await fetch(`/api/queues/${q}`, { method: 'DELETE' });
      manualRefresh();
    }

    manualRefresh();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def serve_ui():
    return HTML_DASHBOARD


if __name__ == "__main__":
    if "--broker-daemon" in sys.argv:
        _serve_broker_daemon()
    else:
        import uvicorn
        uvicorn.run("main-v10:app", host="0.0.0.0", port=8000, workers=4)
