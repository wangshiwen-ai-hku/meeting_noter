import base64
import hashlib
import json
import struct
from urllib.parse import parse_qs, urlparse


GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def read_http_request(reader):
    raw = await reader.readuntil(b"\r\n\r\n")
    lines = raw.decode("utf-8", errors="replace").split("\r\n")
    method, target, _ = lines[0].split(" ", 2)
    parsed = urlparse(target)
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    content_length = int(headers.get("content-length", "0") or 0)
    body = await reader.readexactly(content_length) if content_length > 0 else b""
    return method, parsed.path, parse_qs(parsed.query), headers, body


async def write_http_response(writer, status, body, content_type="application/json; charset=utf-8"):
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False)
    if isinstance(body, str):
        body = body.encode("utf-8")
    headers = [
        f"HTTP/1.1 {status}",
        f"Content-Length: {len(body)}",
        f"Content-Type: {content_type}",
        "Access-Control-Allow-Origin: *",
        "Access-Control-Allow-Methods: GET, POST, OPTIONS",
        "Access-Control-Allow-Headers: Content-Type",
        "Connection: close",
        "",
        "",
    ]
    writer.write("\r\n".join(headers).encode("utf-8") + body)
    await writer.drain()


def websocket_accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode("utf-8")).digest()).decode("ascii")


async def write_websocket_handshake(writer, headers):
    accept = websocket_accept_key(headers.get("sec-websocket-key", ""))
    response = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    )
    writer.write(response.encode("utf-8"))
    await writer.drain()


async def send_ws_message(writer, data, opcode=0x1):
    if isinstance(data, str):
        payload = data.encode("utf-8")
    else:
        payload = data

    first_byte = 0x80 | opcode
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", first_byte, length)
    elif length < 65536:
        header = struct.pack("!BBH", first_byte, 126, length)
    else:
        header = struct.pack("!BBQ", first_byte, 127, length)
    writer.write(header + payload)
    await writer.drain()


async def send_json(writer, payload):
    await send_ws_message(writer, json.dumps(payload, ensure_ascii=False), opcode=0x1)


async def read_exactly_or_none(reader, size):
    try:
        return await reader.readexactly(size)
    except Exception:
        return None


async def read_ws_frame(reader):
    header = await read_exactly_or_none(reader, 2)
    if not header:
        return None, None

    first_byte, second_byte = header
    opcode = first_byte & 0x0F
    masked = bool(second_byte & 0x80)
    length = second_byte & 0x7F
    if length == 126:
        ext = await read_exactly_or_none(reader, 2)
        if not ext:
            return None, None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = await read_exactly_or_none(reader, 8)
        if not ext:
            return None, None
        length = struct.unpack("!Q", ext)[0]

    mask = await read_exactly_or_none(reader, 4) if masked else b""
    payload = await read_exactly_or_none(reader, length) if length else b""
    if payload is None:
        return None, None
    if masked:
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    return opcode, payload
