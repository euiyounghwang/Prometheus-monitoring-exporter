import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable, Dict, List, Optional


class RabbitMQConsumer:
    """Standalone Python RabbitMQ 서버에서 메시지를 폴링(Polling)하여 소비하는 워커"""

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        poll_interval: float = 1.0,
        consumer_id: Optional[str] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.poll_interval = poll_interval
        # 각 프로세스마다 고유한 Consumer ID를 생성해 여러 워커 실행 시 개별 식별되도록 보장
        self.consumer_id = consumer_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"

    def fetch_and_ack(self, queue_name: str, batch_size: int = 5) -> List[Dict]:
        encoded_queue = urllib.parse.quote(queue_name, safe="")
        url = (
            f"{self.base_url}/api/queues/{encoded_queue}/get"
            f"?count={batch_size}&requeue=false&consumer_id={urllib.parse.quote(self.consumer_id)}"
        )
        req = urllib.request.Request(
            url,
            data=b"",
            headers={"X-Consumer-ID": self.consumer_id},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(f"[경고] 큐 '{queue_name}'가 존재하지 않습니다. 대기 중...")
                return []
            raise

    def unregister(self, queue_name: str):
        encoded_queue = urllib.parse.quote(queue_name, safe="")
        encoded_cid = urllib.parse.quote(self.consumer_id, safe="")
        url = f"{self.base_url}/api/consumers/{encoded_queue}/{encoded_cid}"
        req = urllib.request.Request(url, method="DELETE")
        try:
            with urllib.request.urlopen(req, timeout=2):
                pass
        except Exception:
            pass

    def start_consuming(self, queue_name: str, callback: Callable[[Dict], None]):
        print(f"[*] '{queue_name}' 큐 구독 시작 [Consumer ID: {self.consumer_id}] (종료: Ctrl+C)")
        try:
            while True:
                messages = self.fetch_and_ack(queue_name, batch_size=5)
                if messages:
                    for msg in messages:
                        callback(msg)
                else:
                    time.sleep(self.poll_interval)
        except KeyboardInterrupt:
            print(f"\n[*] Consumer 워커({self.consumer_id})를 종료합니다.")
            self.unregister(queue_name)


def handle_message(msg: Dict):
    payload_raw = msg.get("payload", "")
    try:
        parsed = json.loads(payload_raw)
    except json.JSONDecodeError:
        parsed = payload_raw

    print(
        f"[수신/처리] ID={msg['id']} | RoutingKey={msg['routing_key']} "
        f"| Time={msg['timestamp']} | Data={parsed}"
    )


if __name__ == "__main__":
    consumer = RabbitMQConsumer(base_url="http://localhost:9000", poll_interval=1.0)
    consumer.start_consuming(queue_name="order.queue", callback=handle_message)
