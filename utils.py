import struct
import json
import socket
from typing import Tuple, List, Dict

def send_json(sock: socket.socket, obj: dict) -> None:
    """Sends a JSON object through the socket, preceded by a size header."""
    data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    header = struct.pack("!I", len(data))
    sock.sendall(header + data)

def pump_recv(sock: socket.socket, buffer: bytearray) -> Tuple[List[dict], bytearray]:
    """Receives complete JSON messages from the socket in a non-blocking way."""
    msgs = []
    try:
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("Connection closed")
            buffer += chunk
            while True:
                if len(buffer) < 4:
                    break
                (n,) = struct.unpack("!I", buffer[:4])
                if len(buffer) < 4 + n:
                    break
                payload = bytes(buffer[4:4+n])
                del buffer[:4+n]
                msgs.append(json.loads(payload.decode("utf-8")))
            if len(chunk) < 4096:
                break
    except BlockingIOError:
        pass
    return msgs, buffer

def recv_frames(buffer: bytearray) -> List[dict]:
    """Splits a previously read bytearray into multiple complete JSON messages."""
    out = []
    while True:
        if len(buffer) < 4:
            break
        (n,) = struct.unpack("!I", buffer[:4])
        if len(buffer) < 4 + n:
            break
        payload = bytes(buffer[4:4+n])
        del buffer[:4+n]
        out.append(json.loads(payload.decode("utf-8")))
    return out

def clamp(v: float, lo: float, hi: float) -> float:
    """Restricts the value to be within the specified range."""
    return max(lo, min(hi, v))