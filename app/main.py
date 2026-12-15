"""Serve the voice prototype, WebRTC signaling, and the live CRM view."""

import asyncio
import base64
import hmac
import secrets
import time
import json
import os
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

import certifi
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pipecat.transports.smallwebrtc.connection import IceServer
from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest, SmallWebRTCRequestHandler

from agent.cli import ROOT, open_agent
from browser.screencast import Screencast
from voice.pipeline import STT_MODELS, run_connection

load_dotenv(ROOT / ".env")
os.environ.setdefault("SSL_CERT_FILE", certifi.where())
WEB = ROOT / "web"
MAX_SESSIONS = max(1, int(os.getenv("MAX_SESSIONS", "3")))
ICE_SERVERS = [IceServer(**server) for server in json.loads(os.getenv("VOICE_ICE_SERVERS", "[]"))]
active = set()


@asynccontextmanager
async def lifespan(_app):
    yield
    await asyncio.gather(*(session.close() for session in list(active)), return_exceptions=True)


app = FastAPI(lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=WEB), name="assets")


@app.middleware("http")
async def revalidate_assets(request, call_next):
    # A cached client.js outlived a deploy and ignored ?stt=flux; revalidate via ETag on every load.
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/voice/network")
def voice_network():
    relay = os.getenv("VOICE_TURN_TLS_URL")
    secret = os.getenv("VOICE_TURN_SECRET")
    if relay and secret:
        # coturn REST authentication. Only the expiring credential reaches the browser.
        username = f"{int(time.time()) + 3600}:{secrets.token_hex(8)}"
        mac = hmac.digest(secret.encode(), username.encode(), "sha1")
        server = {"urls": relay, "username": username, "credential": base64.b64encode(mac).decode()}
        return JSONResponse({"iceServers": [server], "iceTransportPolicy": "relay"},
                            headers={"Cache-Control": "no-store"})
    urls = []
    for server in ICE_SERVERS:
        values = [server.urls] if isinstance(server.urls, str) else server.urls
        urls.extend(url for url in values if url.startswith("stun:"))
    return {"iceServers": [{"urls": urls}] if urls else []}


class LiveSession:
    def __init__(self, ws):
        self.ws = ws
        self.signaling = SmallWebRTCRequestHandler(ice_servers=ICE_SERVERS or None)
        self.events = asyncio.Queue()
        self.wake = asyncio.Event()
        self.latest_frame = None
        self.task = None
        self.playback = None
        self.voice_turn = None
        self.text_inbox = None
        self.text_busy = False
        self.closing = False
        self.stt_model = None

    def emit(self, event):
        self.events.put_nowait(event)
        self.wake.set()

    def publish(self, frame):
        self.latest_frame = frame
        self.wake.set()

    async def write(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            while not self.events.empty():
                await self.ws.send_json(self.events.get_nowait())
            if self.latest_frame:
                frame, self.latest_frame = self.latest_frame, None
                await self.ws.send_bytes(frame)

    async def attach(self, brain, turn):
        self.voice_turn = turn
        self.playback = turn.playback
        brain.on_action = self.action
        return await Screencast.start(brain.page, self.publish)

    def action(self, name, data, result):
        if name == "open_new_lead" and result.message == "The new lead form is already open.":
            return
        label = {
            "open_new_lead": "Opened new lead form",
            "set_field": f"Checked {str(data.get('field', '')).replace('_', ' ')}",
            "request_confirmation": "Checked draft for review",
            "save": "Saved and verified lead",
            "cancel": "Discarded draft",
        }.get(name)
        if label:
            text = label if result.ok else result.message.splitlines()[0]
            self.emit({"type": "step", "text": text, "ok": result.ok})

    async def agent(self, connection):
        try:
            await run_connection(
                connection, chrome=os.getenv("VOICE_CHROME") == "1", headless=True,
                emit=self.emit, live=self, stt_model=self.stt_model,
            )
        except Exception:
            logger.exception("Voice session failed")
            self.emit({"type": "error", "text": "The voice session couldn't start or was disconnected."})
        else:
            self.emit({"type": "ended"})

    async def start(self, connection):
        self.task = asyncio.create_task(self.agent(connection))

    async def text_agent(self):
        try:
            async with open_agent(
                chrome=os.getenv("VOICE_CHROME") == "1", headless=True,
                narrate=lambda text: self.emit({"type": "working", "text": text}),
            ) as brain:
                brain.on_action = self.action
                cast = await Screencast.start(brain.page, self.publish)
                try:
                    if not self.text_busy:
                        self.emit({"type": "ready", "mode": "text"})
                    idle = 0
                    while not self.closing and idle < 300:
                        try:
                            text = await asyncio.wait_for(self.text_inbox.get(), timeout=10)
                        except TimeoutError:
                            # Same rule as voice: one prompt after 10 s of silence, none after the lead is saved.
                            idle += 10
                            if brain.state.step not in {"done", "failed"} and (reply := await brain.turn("")):
                                self.emit({"type": "assistant", "text": reply})
                            continue
                        if text is None:
                            break
                        idle = 0
                        reply = await brain.turn(text)
                        self.emit({"type": "assistant", "text": reply})
                        self.text_busy = False
                        self.emit({"type": "ready", "mode": "text"})
                        if brain.state.record_url and brain.state.step == "done":
                            self.emit({"type": "record", "url": brain.state.record_url})
                finally:
                    await cast.close()
        except Exception:
            logger.exception("Text session failed")
            self.emit({"type": "error", "text": "The text session couldn't start or was disconnected."})
            return
        self.emit({"type": "ended"})

    async def read(self):
        while True:
            raw = await asyncio.wait_for(self.ws.receive_text(), timeout=30 if self.task is None else None)
            if len(raw) > 24_000:
                await self.ws.close(code=1009)
                return
            message = json.loads(raw)
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            if kind in {"start_text", "text"}:
                text = message.get("text")
                if text is not None and (not isinstance(text, str) or len(text) > 2000):
                    continue
                if kind == "start_text" and self.task is None:
                    self.text_inbox = asyncio.Queue(maxsize=1)
                    self.task = asyncio.create_task(self.text_agent())
                if not text or not text.strip():
                    continue
                text = text.strip()
                if self.text_inbox is not None and not self.text_busy:
                    self.text_busy = True
                    self.emit({"type": "user", "text": text})
                    self.text_inbox.put_nowait(text)
                elif self.voice_turn is not None:
                    await self.voice_turn.submit_text(text)
            elif kind == "offer" and self.task is None:
                # Optional per-session recognizer choice, e.g. /?stt=flux, to compare models by ear.
                if message.get("stt") in STT_MODELS:
                    self.stt_model = message["stt"]
                sdp = message.get("sdp")
                if not isinstance(sdp, str) or not sdp.startswith("v=0"):
                    await self.ws.close(code=1003)
                    return
                answer = await self.signaling.handle_web_request(
                    SmallWebRTCRequest(sdp=sdp, type="offer"), self.start
                )
                if not answer:
                    self.emit({"type": "error", "text": "Couldn't establish the audio connection."})
                    return
                self.emit({"type": "answer", "sdp": answer["sdp"]})
            elif kind == "heard" and self.playback:
                self.playback.heard(message.get("cue"), message.get("epoch"))

    async def close(self):
        self.closing = True
        if self.text_inbox is not None:
            with suppress(asyncio.QueueFull):
                self.text_inbox.put_nowait(None)
        await self.signaling.close()
        if self.task and not self.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=8)
            except TimeoutError:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)


@app.websocket("/session")
async def session(ws: WebSocket):
    origin = urlsplit(ws.headers.get("origin", ""))
    if origin.scheme not in {"http", "https"} or origin.netloc != ws.headers.get("host"):
        await ws.close(code=1008)
        return
    await ws.accept()
    if len(active) >= MAX_SESSIONS:
        await ws.send_json({"type": "error", "text": "The demo is busy. Try again in a minute."})
        await ws.close(code=1013)
        return

    live = LiveSession(ws)
    active.add(live)
    tasks = (asyncio.create_task(live.read()), asyncio.create_task(live.write()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            with suppress(WebSocketDisconnect, RuntimeError, ValueError, TimeoutError):
                task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await live.close()
        finally:
            active.discard(live)
