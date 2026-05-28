import asyncio
import json
import sys
import uuid
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.asr_session import MeetingSession
from backend.env import load_dotenv
from backend.note_interaction import NoteInteractionAgent
from backend.protocol import (
    read_http_request,
    read_ws_frame,
    send_json,
    send_ws_message,
    write_http_response,
    write_websocket_handshake,
)


HOST = "127.0.0.1"
PORT = 8765
SESSIONS = {}
INTERACTION_AGENT = NoteInteractionAgent()


async def create_session():
    session_id = str(uuid.uuid4())
    SESSIONS[session_id] = {"created": True}
    return {"session_id": session_id, "ws_url": f"/ws?session_id={session_id}"}


def parse_json_body(body):
    if not body:
        return {}
    return json.loads(body.decode("utf-8"))


async def handle_ws(reader, writer, query):
    session_id = (query.get("session_id") or [""])[0]
    if not session_id or session_id not in SESSIONS:
        await send_json(writer, {"type": "error", "scope": "session", "message": "无效 session_id"})
        writer.close()
        await writer.wait_closed()
        return

    loop = asyncio.get_running_loop()
    write_lock = asyncio.Lock()

    async def emit(payload):
        async with write_lock:
            await send_json(writer, payload)

    session = MeetingSession(session_id, loop, emit)
    SESSIONS[session_id] = session

    try:
        while True:
            opcode, payload = await read_ws_frame(reader)
            if opcode is None or opcode == 0x8:
                break
            if opcode == 0x9:
                await send_ws_message(writer, payload, opcode=0xA)
                continue
            if opcode == 0x1:
                message = json.loads(payload.decode("utf-8"))
                msg_type = message.get("type")
                if msg_type == "start":
                    note_interval = int(message.get("note_interval", 20))
                    session.note_interval = max(8, min(120, note_interval))
                    await session.start()
                elif msg_type == "keepalive":
                    await emit({"type": "keepalive_ack", "timestamp": message.get("timestamp")})
                elif msg_type == "flush_note":
                    await session.flush_notes(reason="manual")
                elif msg_type == "stop":
                    break
            elif opcode == 0x2:
                await session.write_audio(payload)
    except Exception as exc:
        try:
            await emit({"type": "error", "scope": "server", "message": str(exc)})
        except Exception:
            pass
    finally:
        await session.stop()
        SESSIONS.pop(session_id, None)
        writer.close()
        await writer.wait_closed()


async def handle_client(reader, writer):
    try:
        method, path, query, headers, body = await read_http_request(reader)
    except Exception:
        writer.close()
        await writer.wait_closed()
        return

    if method == "OPTIONS":
        await write_http_response(writer, "204 No Content", b"")
    elif method == "POST" and path == "/api/sessions":
        await write_http_response(writer, "200 OK", await create_session())
    elif method == "POST" and path == "/api/ai/chat":
        payload = parse_json_body(body)
        await write_http_response(writer, "200 OK", await asyncio.to_thread(INTERACTION_AGENT.chat, payload))
    elif method == "POST" and path == "/api/ai/rewrite":
        payload = parse_json_body(body)
        await write_http_response(writer, "200 OK", await asyncio.to_thread(INTERACTION_AGENT.rewrite_block, payload))
    elif method == "GET" and path == "/api/health":
        await write_http_response(writer, "200 OK", {"ok": True})
    elif path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
        await write_websocket_handshake(writer, headers)
        await handle_ws(reader, writer, query)
        return
    else:
        await write_http_response(writer, "404 Not Found", {"error": "not_found"})

    writer.close()
    await writer.wait_closed()


async def main():
    load_dotenv()
    server = await asyncio.start_server(handle_client, HOST, PORT)
    print(f"Backend listening on http://{HOST}:{PORT}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
