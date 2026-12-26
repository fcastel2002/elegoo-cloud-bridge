"""Just enough of an MQTT 3.1.1 broker for Elegoo's own printer page.

In LAN mode that page talks to a broker on the printer. Here it talks to this one, and each request goes to
`printer.handle(method, params)`.
"""

import itertools
import json
import logging
import struct
import threading

log = logging.getLogger("elegoo_cloud_bridge")

CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PINGREQ, PINGRESP, DISCONNECT = (
    1, 2, 3, 4, 8, 9, 10, 11, 12, 13, 14)


def packet(kind: int, body: bytes, flags: int = 0) -> bytes:
    length, size = b"", len(body)
    while True:
        size, digit = divmod(size, 128)
        length += bytes([digit | (0x80 if size else 0)])
        if not size:
            return bytes([kind << 4 | flags]) + length + body


def text(value: str) -> bytes:
    data = value.encode("utf-8")
    return struct.pack("!H", len(data)) + data


def split_packets(buffer: bytearray):
    """Take every complete packet off the front of `buffer`, as (kind, flags, body)."""
    while len(buffer) >= 2:
        size = shift = 0
        position = 1
        while True:
            if position >= len(buffer):
                return
            digit = buffer[position]
            position += 1
            size |= (digit & 0x7F) << shift
            shift += 7
            if not digit & 0x80:
                break
            if shift > 21:
                raise ValueError("invalid MQTT length")
        if len(buffer) < position + size:
            return
        first, body = buffer[0], bytes(buffer[position:position + size])
        del buffer[:position + size]
        yield first >> 4, first & 0x0F, body


class Broker:
    def __init__(self, printer, workers):
        self._printer = printer
        self._workers = workers
        self._lock = threading.Lock()
        self._sessions = {}  # WebSocket -> topics the page subscribed to
        self._status_ids = itertools.count(1)

    @property
    def has_viewers(self) -> bool:
        return bool(self._sessions)

    def serve_page(self, ws) -> None:
        buffer = bytearray()
        try:
            while (data := ws.receive()) is not None:
                buffer += data if isinstance(data, bytes) else data.encode()
                for kind, flags, body in split_packets(buffer):
                    if kind == DISCONNECT:
                        return
                    self._packet(ws, kind, flags, body)
        finally:
            with self._lock:
                self._sessions.pop(ws, None)

    def _packet(self, ws, kind: int, flags: int, body: bytes) -> None:
        if kind == CONNECT:
            with self._lock:
                self._sessions[ws] = set()
            ws.send(packet(CONNACK, b"\x00\x00"))
        elif kind == PINGREQ:
            ws.send(packet(PINGRESP, b""))
        elif kind == SUBSCRIBE:
            position, granted = 2, b""
            while position < len(body):
                [size] = struct.unpack_from("!H", body, position)
                topic = body[position + 2:position + 2 + size].decode("utf-8")
                position += 3 + size
                granted += b"\x00"
                with self._lock:
                    self._sessions.setdefault(ws, set()).add(topic)
            ws.send(packet(SUBACK, body[:2] + granted))
        elif kind == UNSUBSCRIBE:
            ws.send(packet(UNSUBACK, body[:2]))
        elif kind == PUBLISH:
            [size] = struct.unpack_from("!H", body)
            topic, position = body[2:2 + size].decode("utf-8"), 2 + size
            if flags & 0x06:
                ws.send(packet(PUBACK, body[position:position + 2]))
                position += 2
            self._published(ws, topic, json.loads(body[position:]))

    def _published(self, ws, topic: str, message: dict) -> None:
        base, _, action = topic.rpartition("/")
        if action == "api_register":
            client = message.get("client_id")
            self._publish(ws, f"{base}/{message.get('request_id')}/register_response",
                          {"client_id": client, "error": "ok"})
        elif action == "api_request":
            answer_to = base + "/api_response"
            if message.get("type") == "PING":
                self._publish(ws, answer_to, {"type": "PONG"})
            else:
                self._workers.submit(self._request, ws, answer_to, message)

    def _request(self, ws, topic: str, message: dict) -> None:
        method = message.get("method")
        try:
            result = self._printer.handle(method, message.get("params") or {})
        except Exception:
            log.exception("method %s failed", method)
            result = {"error_code": 9999}
        self._publish(ws, topic, {"id": message.get("id"), "method": method, "result": result})

    @staticmethod
    def _publish(ws, topic: str, message: dict) -> None:
        ws.send(packet(PUBLISH, text(topic) + json.dumps(message).encode()))

    def push_status(self, result: dict, method: int = 6000) -> None:
        with self._lock:
            message = {"id": next(self._status_ids), "method": method, "result": result}
            for ws, topics in self._sessions.items():
                for topic in topics:
                    if topic.endswith("/api_status"):
                        self._publish(ws, topic, message)

    def drop_pages(self) -> None:
        """Make the open pages reconnect, which is how they load everything again."""
        with self._lock:
            pages = list(self._sessions)
        for ws in pages:
            ws.close()
