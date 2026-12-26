"""The server side of RFC 6455, as far as pages on this computer need it."""

import base64
import hashlib
import struct
import threading

MAX_MESSAGE = 16 * 1024 * 1024
TEXT, BINARY, CLOSE, PING, PONG = 0x1, 0x2, 0x8, 0x9, 0xA


def accept_key(key: str) -> str:
    digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
    return base64.b64encode(digest).decode()


class WebSocket:
    def __init__(self, reader, connection):
        self._reader = reader
        self._connection = connection
        self._sending = threading.Lock()

    def _read(self, size: int) -> bytes:
        data = self._reader.read(size)
        if len(data) < size:
            raise ConnectionError("closed")
        return data

    def receive(self) -> str | bytes | None:
        """The next message, or None once the page is gone."""
        parts, kind = [], None
        try:
            while True:
                first, second = self._read(2)
                opcode, length = first & 0x0F, second & 0x7F
                if length == 126:
                    [length] = struct.unpack("!H", self._read(2))
                elif length == 127:
                    [length] = struct.unpack("!Q", self._read(8))
                if not second & 0x80 or length + sum(map(len, parts)) > MAX_MESSAGE:
                    return None
                mask = self._read(4)
                data = self._read(length)
                if length:
                    key = (mask * (length // 4 + 1))[:length]
                    data = (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(length, "big")
                if opcode == CLOSE:
                    self._frame(CLOSE, data[:2])
                    return None
                if opcode == PING:
                    self._frame(PONG, data)
                    continue
                if opcode == PONG:
                    continue
                if opcode:
                    kind = opcode
                parts.append(data)
                if first & 0x80:
                    message = b"".join(parts)
                    return message.decode("utf-8") if kind == TEXT else message
        except (OSError, ValueError):
            return None

    def _frame(self, opcode: int, data: bytes) -> None:
        size = len(data)
        if size < 126:
            header = struct.pack("!BB", 0x80 | opcode, size)
        elif size < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 126, size)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 127, size)
        try:
            with self._sending:
                self._connection.sendall(header + data)
        except OSError:
            pass  # receive() reports the lost connection to the thread that owns it.

    def send(self, message: str | bytes) -> None:
        if isinstance(message, str):
            self._frame(TEXT, message.encode("utf-8"))
        else:
            self._frame(BINARY, message)

    def close(self) -> None:
        self._frame(CLOSE, b"\x03\xe8")
        try:
            self._connection.shutdown(2)
        except OSError:
            pass
