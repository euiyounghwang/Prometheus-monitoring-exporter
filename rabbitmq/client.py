import json
import time
import urllib.error
import urllib.request
from typing import Dict, Optional, Union


class RabbitMQClient:
    """Standalone Python RabbitMQ 서버와 통신하는 Producer(발행자) 클라이언트"""

    def __init__(self, base_url: str = "http://localhost:8000"):
        self.base_url = base_url.rstrip("/")

    def _request(self, method: str, path: str, body: Optional[Dict] = None):
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_msg = e.read().decode("utf-8")
            raise RuntimeError(f"HTTP {e.code} 오류: {err_msg}") from e

    def declare_exchange(self, name: str, ex_type: str = "direct"):
        return self._request("POST", "/api/exchanges", {"name": name, "type": ex_type})

    def declare_queue(self, name: str, durable: bool = True):
        return self._request("POST", "/api/queues", {"name": name, "durable": durable})

    def bind_queue(self, exchange: str, queue: str, routing_key: str = ""):
        return self._request(
            "POST",
            "/api/bindings",
            {"exchange": exchange, "queue": queue, "routing_key": routing_key},
        )

    def publish(self, routing_key: str, payload: Union[str, Dict], exchange: str = ""):
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False)
        return self._request(
            "POST",
            "/api/publish",
            {"exchange": exchange, "routing_key": routing_key, "payload": payload},
        )


if __name__ == "__main__":
    client = RabbitMQClient("http://localhost:9000")

    # 1. 큐 및 Exchange 설정 예시
    client.declare_queue("order.queue")
    client.declare_exchange("orders.topic", "topic")
    client.bind_queue("orders.topic", "order.queue", "order.*")

    print("=== 메시지 발행 시작 ===")
    for i in range(1, 6):
        message = {"order_id": 1000 + i, "item": f"상품-{i}", "status": "CREATED"}
        res = client.publish(
            exchange="orders.topic",
            routing_key="order.created",
            payload=message,
        )
        print(f"[발행 완료] {message} -> 라우팅된 큐 수: {res['routed_queues']}")
        time.sleep(0.5)
