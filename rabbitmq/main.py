import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="Standalone Python RabbitMQ Server (Multi-Worker Safe)")

DB_PATH = os.getenv("RMQ_DB_PATH", "./rabbitmq/rmq_broker.db")
CONSUMER_TTL_SEC = float(os.getenv("RMQ_CONSUMER_TTL", "5.0"))


# ==========================================
# 1. SQLite WAL 기반 멀티 워커 공유 RabbitMQ 브로커 엔진
# ==========================================
class SharedSQLiteRabbitMQ:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()

    @contextmanager
    def _tx(self):
        """멀티 프로세스(Gunicorn 워커 4개 등) 동시 접근 시 트랜잭션 격리를 보장합니다."""
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._tx() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS exchanges (
                    name TEXT PRIMARY KEY,
                    type TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS queues (
                    name TEXT PRIMARY KEY,
                    durable INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    consumers INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bindings (
                    exchange TEXT NOT NULL,
                    queue TEXT NOT NULL,
                    routing_key TEXT NOT NULL,
                    PRIMARY KEY (exchange, queue, routing_key)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL,
                    queue TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    routing_key TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    timestamp REAL NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_queue ON messages(queue, seq)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS consumer_heartbeats (
                    queue TEXT NOT NULL,
                    consumer_id TEXT NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (queue, consumer_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS stats (
                    key TEXT PRIMARY KEY,
                    val INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.execute("INSERT OR IGNORE INTO stats (key, val) VALUES ('published', 0), ('consumed', 0)")

            default_exchanges = [
                ("", "direct"),
                ("amq.direct", "direct"),
                ("amq.topic", "topic"),
                ("amq.fanout", "fanout"),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO exchanges (name, type) VALUES (?, ?)",
                default_exchanges,
            )

            # 초기 샘플 큐 생성
            for q_name in ("order.queue", "payment.queue"):
                conn.execute(
                    "INSERT OR IGNORE INTO queues (name, durable, state, consumers) VALUES (?, 1, 'running', 0)",
                    (q_name,),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO bindings (exchange, queue, routing_key) VALUES ('', ?, ?)",
                    (q_name, q_name),
                )

    def _cleanup_stale_consumers(self, conn, now: float):
        cutoff = now - CONSUMER_TTL_SEC
        conn.execute("DELETE FROM consumer_heartbeats WHERE last_seen < ?", (cutoff,))

    def record_consumer_activity(self, queue: str, consumer_id: str):
        now = time.time()
        with self._tx() as conn:
            self._cleanup_stale_consumers(conn, now)
            conn.execute(
                """
                INSERT INTO consumer_heartbeats (queue, consumer_id, last_seen)
                VALUES (?, ?, ?)
                ON CONFLICT(queue, consumer_id) DO UPDATE SET last_seen = excluded.last_seen
                """,
                (queue, consumer_id, now),
            )

    def remove_consumer(self, queue: str, consumer_id: str):
        with self._tx() as conn:
            conn.execute(
                "DELETE FROM consumer_heartbeats WHERE queue = ? AND consumer_id = ?",
                (queue, consumer_id),
            )

    def declare_exchange(self, name: str, ex_type: str = "direct"):
        if ex_type not in ("direct", "topic", "fanout"):
            raise ValueError("지원하지 않는 Exchange 타입입니다 (direct, topic, fanout).")
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO exchanges (name, type) VALUES (?, ?)",
                (name, ex_type),
            )

    def delete_exchange(self, name: str):
        if name in ("", "amq.direct", "amq.topic", "amq.fanout"):
            raise ValueError("기본 Exchange는 삭제할 수 없습니다.")
        with self._tx() as conn:
            conn.execute("DELETE FROM exchanges WHERE name = ?", (name,))
            conn.execute("DELETE FROM bindings WHERE exchange = ?", (name,))

    def declare_queue(self, name: str, durable: bool = True):
        with self._tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO queues (name, durable, state, consumers) VALUES (?, ?, 'running', 0)",
                (name, 1 if durable else 0),
            )
            conn.execute(
                "INSERT OR IGNORE INTO bindings (exchange, queue, routing_key) VALUES ('', ?, ?)",
                (name, name),
            )

    def delete_queue(self, name: str):
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM queues WHERE name = ?", (name,))
            if cur.rowcount == 0:
                raise KeyError("존재하지 않는 큐입니다.")
            conn.execute("DELETE FROM bindings WHERE queue = ?", (name,))
            conn.execute("DELETE FROM messages WHERE queue = ?", (name,))
            conn.execute("DELETE FROM consumer_heartbeats WHERE queue = ?", (name,))

    def purge_queue(self, name: str):
        with self._tx() as conn:
            row = conn.execute("SELECT 1 FROM queues WHERE name = ?", (name,)).fetchone()
            if not row:
                raise KeyError("존재하지 않는 큐입니다.")
            conn.execute("DELETE FROM messages WHERE queue = ?", (name,))

    def bind_queue(self, exchange: str, queue: str, routing_key: str):
        with self._tx() as conn:
            if not conn.execute("SELECT 1 FROM exchanges WHERE name = ?", (exchange,)).fetchone():
                raise KeyError("존재하지 않는 Exchange입니다.")
            if not conn.execute("SELECT 1 FROM queues WHERE name = ?", (queue,)).fetchone():
                raise KeyError("존재하지 않는 큐입니다.")
            conn.execute(
                "INSERT OR IGNORE INTO bindings (exchange, queue, routing_key) VALUES (?, ?, ?)",
                (exchange, queue, routing_key),
            )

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
        with self._tx() as conn:
            ex_row = conn.execute("SELECT type FROM exchanges WHERE name = ?", (exchange,)).fetchone()
            if not ex_row:
                raise KeyError(f"Exchange '{exchange}'가 존재하지 않습니다.")

            ex_type = ex_row["type"]
            b_rows = conn.execute(
                "SELECT queue, routing_key FROM bindings WHERE exchange = ?", (exchange,)
            ).fetchall()

            target_queues = set()
            for b in b_rows:
                if ex_type == "fanout":
                    target_queues.add(b["queue"])
                elif ex_type == "direct" and b["routing_key"] == routing_key:
                    target_queues.add(b["queue"])
                elif ex_type == "topic" and self._match_topic(b["routing_key"], routing_key):
                    target_queues.add(b["queue"])

            msg_id = str(uuid.uuid4())[:8]
            now = time.time()
            for q_name in target_queues:
                conn.execute(
                    """
                    INSERT INTO messages (id, queue, exchange, routing_key, payload, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (msg_id, q_name, exchange, routing_key, payload, now),
                )

            conn.execute("UPDATE stats SET val = val + 1 WHERE key = 'published'")
            return len(target_queues)

    def get_messages(
        self,
        queue: str,
        count: int = 5,
        requeue: bool = True,
        consumer_id: Optional[str] = None,
    ) -> List[Dict]:
        now = time.time()
        with self._tx() as conn:
            if not conn.execute("SELECT 1 FROM queues WHERE name = ?", (queue,)).fetchone():
                raise KeyError("존재하지 않는 큐입니다.")

            if consumer_id:
                self._cleanup_stale_consumers(conn, now)
                conn.execute(
                    """
                    INSERT INTO consumer_heartbeats (queue, consumer_id, last_seen)
                    VALUES (?, ?, ?)
                    ON CONFLICT(queue, consumer_id) DO UPDATE SET last_seen = excluded.last_seen
                    """,
                    (queue, consumer_id, now),
                )

            rows = conn.execute(
                """
                SELECT seq, id, exchange, routing_key, payload, timestamp
                FROM messages
                WHERE queue = ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (queue, count),
            ).fetchall()

            if not requeue and rows:
                seqs = [(r["seq"],) for r in rows]
                conn.executemany("DELETE FROM messages WHERE seq = ?", seqs)
                conn.execute(
                    "UPDATE stats SET val = val + ? WHERE key = 'consumed'",
                    (len(rows),),
                )

            return [
                {
                    "id": r["id"],
                    "exchange": r["exchange"],
                    "routing_key": r["routing_key"],
                    "payload": r["payload"],
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["timestamp"])),
                }
                for r in rows
            ]

    def get_overview(self) -> Dict:
        now = time.time()
        with self._tx() as conn:
            self._cleanup_stale_consumers(conn, now)
            q_cnt = conn.execute("SELECT COUNT(*) FROM queues").fetchone()[0]
            ex_cnt = conn.execute("SELECT COUNT(*) FROM exchanges").fetchone()[0]
            b_cnt = conn.execute("SELECT COUNT(*) FROM bindings").fetchone()[0]
            msg_cnt = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            cons_cnt = conn.execute("SELECT COUNT(*) FROM consumer_heartbeats").fetchone()[0]
            stat_rows = conn.execute("SELECT key, val FROM stats").fetchall()
            stats = {r["key"]: r["val"] for r in stat_rows}

            return {
                "cluster_name": f"python-shared-rmq (PID:{os.getpid()})",
                "version": "Python-RMQ-Server 2.1 (SQLite WAL)",
                "object_totals": {
                    "queues": q_cnt,
                    "exchanges": ex_cnt,
                    "bindings": b_cnt,
                    "consumers": cons_cnt,
                },
                "queue_totals": {
                    "messages": msg_cnt,
                    "messages_ready": msg_cnt,
                    "messages_unacknowledged": 0,
                },
                "message_stats": {
                    "published": stats.get("published", 0),
                    "consumed": stats.get("consumed", 0),
                },
            }

    def list_exchanges(self) -> List[Dict]:
        with self._tx() as conn:
            rows = conn.execute("SELECT name, type FROM exchanges").fetchall()
            return [{"name": r["name"] or "(AMQP default)", "raw_name": r["name"], "type": r["type"]} for r in rows]

    def list_bindings(self) -> List[Dict]:
        with self._tx() as conn:
            rows = conn.execute("SELECT exchange, queue, routing_key FROM bindings").fetchall()
            return [
                {"exchange": r["exchange"] or "(AMQP default)", "queue": r["queue"], "routing_key": r["routing_key"]}
                for r in rows
            ]

    def list_queues(self) -> List[Dict]:
        now = time.time()
        with self._tx() as conn:
            self._cleanup_stale_consumers(conn, now)
            rows = conn.execute("""
                SELECT
                    q.name,
                    q.state,
                    q.durable,
                    (SELECT COUNT(*) FROM messages m WHERE m.queue = q.name) AS msg_count,
                    (SELECT COUNT(*) FROM consumer_heartbeats c WHERE c.queue = q.name) AS consumer_count
                FROM queues q
            """).fetchall()
            return [
                {
                    "name": r["name"],
                    "state": r["state"],
                    "durable": bool(r["durable"]),
                    "messages_ready": r["msg_count"],
                    "messages_unacknowledged": 0,
                    "messages": r["msg_count"],
                    "consumers": r["consumer_count"],
                }
                for r in rows
            ]


broker = SharedSQLiteRabbitMQ()


# ==========================================
# 2. FastAPI 엔드포인트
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


class ConsumerHeartbeatReq(BaseModel):
    queue: str
    consumer_id: str


@app.get("/api/overview")
def get_overview():
    return broker.get_overview()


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
def get_messages(
    queue_name: str,
    request: Request,
    count: int = 5,
    requeue: bool = True,
    consumer_id: Optional[str] = None,
):
    """
    consumer-v2.py처럼 폴링하는 워커를 자동 감지해 Consumer 수를 집계합니다.
    - consumer_id 쿼리 파라미터나 X-Consumer-ID 헤더가 있으면 해당 ID로 추적
    - 없으면 requeue=False 호출 시 클라이언트 IP 기반으로 자동 추적 (대시보드 수동 클릭 제외)
    """
    cid = consumer_id or request.headers.get("X-Consumer-ID")
    if not cid and not requeue and request.headers.get("X-Dashboard-UI") != "1":
        client_host = request.client.host if request.client else "unknown"
        cid = f"worker-{client_host}"

    try:
        return broker.get_messages(queue_name, count=count, requeue=requeue, consumer_id=cid)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/consumers/heartbeat")
def consumer_heartbeat(req: ConsumerHeartbeatReq):
    broker.record_consumer_activity(req.queue, req.consumer_id)
    return {"status": "ok"}


@app.delete("/api/consumers/{queue_name}/{consumer_id}")
def unregister_consumer(queue_name: str, consumer_id: str):
    broker.remove_consumer(queue_name, consumer_id)
    return {"status": "unregistered"}


# ==========================================
# 3. 내장 웹 대시보드 UI (5초 자동 갱신 + Consumer 수 표시)
# ==========================================
HTML_DASHBOARD = """<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>Standalone Python RabbitMQ Server</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #f4f6f8; color: #222; }
    header { background: #ff6600; color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
    header h1 { margin: 0; font-size: 18px; }
    .header-right { display: flex; align-items: center; gap: 14px; font-size: 13px; }
    .refresh-badge { background: rgba(0, 0, 0, 0.25); padding: 4px 10px; border-radius: 12px; display: flex; align-items: center; gap: 6px; }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: #4ade80; display: inline-block; }
    .dot.paused { background: #facc15; }
    .container { max-width: 1200px; margin: 20px auto; padding: 0 20px; }
    .cards { display: grid; grid-template-columns: repeat(5, 1fr); gap: 16px; margin-bottom: 20px; }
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
    .badge-consumer { padding: 2px 8px; border-radius: 12px; font-size: 12px; background: #e8f0fe; color: #1967d2; font-weight: 600; }
    .badge-consumer.zero { background: #f1f3f4; color: #5f6368; font-weight: normal; }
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
    <h1>Standalone Python RabbitMQ Server (Multi-Worker)</h1>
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
      <div class="card"><h3>Active Consumers</h3><div class="val" id="stat-consumers">0</div></div>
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
          <tr><th>Name</th><th>State</th><th>Consumers</th><th>Ready</th><th>Total</th><th>Actions</th></tr>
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

    async function refreshAll() {
      try {
        const [ov, qs, exs, bds] = await Promise.all([
          fetch('/api/overview', { cache: 'no-store' }).then(r => r.json()),
          fetch('/api/queues', { cache: 'no-store' }).then(r => r.json()),
          fetch('/api/exchanges', { cache: 'no-store' }).then(r => r.json()),
          fetch('/api/bindings', { cache: 'no-store' }).then(r => r.json()),
        ]);

        document.getElementById('cluster-info').innerText = `${ov.cluster_name} | ${ov.version}`;
        document.getElementById('stat-queues').innerText = ov.object_totals.queues;
        document.getElementById('stat-exchanges').innerText = ov.object_totals.exchanges;
        document.getElementById('stat-consumers').innerText = ov.object_totals.consumers ?? 0;
        document.getElementById('stat-ready').innerText = ov.queue_totals.messages_ready;
        document.getElementById('stat-flow').innerText = `${ov.message_stats.published} / ${ov.message_stats.consumed}`;

        document.getElementById('queue-tbody').innerHTML = qs.map(q => `
          <tr>
            <td><strong>${q.name}</strong></td>
            <td><span class="badge">${q.state}</span></td>
            <td><span class="badge-consumer ${q.consumers === 0 ? 'zero' : ''}">${q.consumers}</span></td>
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
      const res = await fetch(`/api/queues/${q}/get?count=5&requeue=${requeue}`, {
        method: 'POST',
        headers: { 'X-Dashboard-UI': '1' }
      });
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
    import uvicorn
    uvicorn.run("main-v3-consumers:app", host="0.0.0.0", port=8000, reload=True)
