"""Local WebRTC voice entry point for the EspoCRM lead agent."""

import argparse
import asyncio
import os
import re
import ssl
from contextlib import asynccontextmanager
from time import time

import aiohttp
import certifi
import truststore
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    InterimTranscriptionFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TranscriptionFinalizedFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import SmallWebRTCRunnerArguments
from pipecat.services.deepgram.flux.stt import DeepgramFluxSTTService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramHttpTTSService
from pipecat.services.moonshine.stt import MoonshineSTTService
from pipecat.services.piper.tts import PiperTTSService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from agent.cli import ROOT, open_agent

from .interrupts import Playback

# Pauses shorter than this stay inside one turn. Barge-in uses speech start, so this adds no interrupt delay.
VAD_STOP_SECONDS = 0.5
# ponytail: fixed grace for a lost finalize reply; tune if the STT provider is slower than this.
STT_GRACE_SECONDS = 3.0
MODEL_LOAD = asyncio.Lock()
# Words recognition should expect: the lead form's own vocabulary and dropdown choices.
KEYTERMS = ["lead", "Account Name", "Existing Customer", "Public Relations", "Web Site",
            "Campaign", "Partner", "In Process", "Recycled", "Assigned"]
STT_MODELS = {"nova-3", "flux"}


@asynccontextmanager
async def speech_services(stt_model=None):
    key = os.getenv("DEEPGRAM_API_KEY", "").strip()
    provider = os.getenv("VOICE_SPEECH_PROVIDER", "").strip().lower() or ("deepgram" if key else "local")
    if provider == "deepgram":
        if not key:
            raise RuntimeError("Set DEEPGRAM_API_KEY to use Deepgram speech.")
        tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=tls),
            timeout=aiohttp.ClientTimeout(total=25),
        ) as http:
            model = stt_model or os.getenv("DEEPGRAM_STT_MODEL", "nova-3")
            if model.startswith("flux"):
                # Flux decides when the user has finished from words and tone, not silence alone.
                stt = DeepgramFluxSTTService(
                    api_key=key,
                    settings=DeepgramFluxSTTService.Settings(
                        model="flux-general-en", keyterm=KEYTERMS,
                        eot_threshold=float(os.getenv("FLUX_EOT_THRESHOLD", "0.6")),
                        eot_timeout_ms=int(os.getenv("FLUX_EOT_TIMEOUT_MS", "3000")),
                    ),
                )
            else:
                stt = DeepgramSTTService(
                    api_key=key,
                    settings=DeepgramSTTService.Settings(
                        model=model, keyterm=KEYTERMS,
                        endpointing=False, interim_results=True, smart_format=True,
                    ),
                )
            tts = DeepgramHttpTTSService(
                api_key=key, aiohttp_session=http,
                settings=DeepgramHttpTTSService.Settings(
                    voice=os.getenv("DEEPGRAM_TTS_VOICE", "aura-2-thalia-en"),
                ),
            )
            logger.info("Using Deepgram {} recognition and Aura synthesis", model)
            yield stt, tts
        return
    if provider != "local":
        raise RuntimeError("VOICE_SPEECH_PROVIDER must be deepgram or local.")
    os.environ.setdefault("MOONSHINE_VOICE_CACHE", str(ROOT / ".voice-cache" / "moonshine"))
    async with MODEL_LOAD:
        stt = await asyncio.to_thread(
            MoonshineSTTService,
            settings=MoonshineSTTService.Settings(model=os.getenv("MOONSHINE_MODEL", "small-streaming")),
        )
        tts = await asyncio.to_thread(
            PiperTTSService,
            settings=PiperTTSService.Settings(voice=os.getenv("PIPER_VOICE", "en_US-lessac-medium")),
            download_dir=ROOT / ".voice-cache" / "piper",
        )
    yield stt, tts


def spoken_reply(reply: str) -> str:
    """Keep the URL in the text log and speak the review as short phrases."""
    reply = reply.split(" Open it in EspoCRM:", 1)[0]
    # Strip paired emphasis and star bullets while preserving literal asterisks.
    reply = re.sub(r"(?m)^[ \t]*\*[ \t]+", "", reply)
    reply = re.sub(r"(?<!\*)(\*{1,3})(?![\s*])([^*\n]+?)(?<!\s)\1(?!\*)", r"\2", reply)
    if reply.startswith("Lead created and verified."):
        return "Lead created and verified. The saved record is open in EspoCRM."
    if "\nSave this lead?" in reply and "(blank)" in reply:
        reply = "\n".join(line for line in reply.splitlines() if not line.endswith(": (blank)"))
        reply = reply.replace("Save this lead?", "The other fields are blank. Save this lead?")
    lines = (line.removeprefix("- ").strip() for line in reply.splitlines())
    return " ".join(line.removesuffix(":") + "." if line[-1] not in ".?!" else line for line in lines if line)


class VoiceTurn(FrameProcessor):
    """Turn a completed utterance into one call to the shared agent."""

    def __init__(self, brain, emit=None, *, stt_turns=False):
        super().__init__()
        # True when the recognizer itself decides where a turn ends (Flux).
        self.stt_turns = stt_turns
        self.step_spoken = False
        self.brain = brain
        self.emit = emit or (lambda _: None)
        self.playback = Playback(brain, self.emit) if emit else None
        self.brain.playback_ack = bool(self.playback)
        self.speech_end: float | None = None
        self.transcript_parts: list[str] = []
        # Each pause ends a VAD segment and asks the recognizer to finalize it. A slow reply to an
        # early pause can arrive after a later one, so the turn ends only when every segment is final.
        self.open_segments = 0
        self.last_stt = 0.0
        self.first_audio_since: float | None = None
        self.inbox = asyncio.Queue()
        self.active = False
        self.bot_speaking = False
        self.user_speaking = False
        self.last_activity = time()
        self.prompted = False

    async def speak(self, text: str, *, review=False) -> None:
        text = spoken_reply(text)
        if not text or self.brain.interrupted:
            return
        if self.playback:
            await self.playback.speak(self.push_frame, text, review=review)
        else:
            await self.push_frame(TTSSpeakFrame(text))

    async def narrate(self, text: str) -> None:
        """Speak one short step per turn; the activity panel shows the rest."""
        if not self.step_spoken:
            self.step_spoken = True
            await self.speak(text)

    def new_reply(self):
        self.step_spoken = False
        if self.playback:
            self.playback.reply += 1

    async def interrupt_output(self):
        if not (self.active or self.bot_speaking or (self.playback and self.playback.pending)):
            return
        self.brain.interrupt()
        if self.playback:
            if any(is_review for _, is_review in self.playback.pending.values()):
                self.brain.review_heard = False
            self.playback.cut()
            await self.push_frame(OutputTransportMessageUrgentFrame({
                "type": "playback-cut", "epoch": self.playback.epoch,
            }))
        await self.push_frame(InterruptionFrame())

    def accept(self, text, end=None):
        self.emit({"type": "user", "text": text})
        self.inbox.put_nowait((text, end))

    async def submit_text(self, text):
        await self.interrupt_output()
        self.accept(text)

    async def run_turns(self):
        while True:
            try:
                text, end = await asyncio.wait_for(self.inbox.get(), timeout=1)
            except TimeoutError:
                self.flush_stale(time())
                if not self.inbox.empty():
                    continue  # words just arrived; answer them instead of prompting
                if (not self.prompted and not self.user_speaking and not self.bot_speaking
                    and not self.open_segments and not self.transcript_parts
                    and not (self.playback and self.playback.pending)
                    and self.brain.state.step not in {"done", "failed"} and time() - self.last_activity >= 10):
                    self.prompted = True
                    self.new_reply()
                    await self.speak(await self.brain.turn(""))
                continue
            self.first_audio_since = end
            self.active = True
            self.new_reply()
            try:
                reply = await self.brain.turn(text)
                if reply and not self.brain.interrupted:
                    if self.brain.state.record_url and self.brain.state.step == "done":
                        self.emit({"type": "record", "url": self.brain.state.record_url})
                    await self.speak(reply, review=self.brain.state.step == "confirming")
            finally:
                self.active = False
                self.last_activity = time()

    def finish_utterance(self, force=False):
        if (self.user_speaking and not self.stt_turns) or (self.speech_end is None and not force):
            return
        text = " ".join(self.transcript_parts)
        self.transcript_parts.clear()
        self.open_segments = 0
        if text:
            self.accept(text, self.speech_end)
        else:
            self.emit({"type": "user_preview", "text": ""})
        self.speech_end = None

    def flush_stale(self, now):
        """Accept words the recognizer never confirmed, or that arrived after the turn closed.

        Over a TCP relay, audio can stall and then arrive in a burst: VAD ends the turn early and
        the tail is transcribed with no open segment. Without this it would wait for the next utterance.
        """
        if ((self.open_segments or self.transcript_parts) and not self.user_speaking
                and now - self.last_stt >= STT_GRACE_SECONDS):
            self.finish_utterance(force=True)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame):
            self.bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.bot_speaking = False
            self.last_activity = time()
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, VADUserStartedSpeakingFrame):
                self.user_speaking = True
                self.prompted = False
                await self.interrupt_output()
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self.user_speaking = False
                self.speech_end = frame.timestamp - frame.stop_secs
                self.last_activity = self.last_stt = time()
                if not self.stt_turns:
                    self.open_segments += 1
            elif isinstance(frame, InterimTranscriptionFrame):
                self.last_stt = time()
                text = " ".join((*self.transcript_parts, frame.text.strip()))
                self.emit({"type": "user_preview", "text": text})
                return
            elif isinstance(frame, (TranscriptionFrame, TranscriptionFinalizedFrame)):
                self.last_stt = time()
                if isinstance(frame, TranscriptionFrame) and frame.text.strip():
                    self.transcript_parts.append(frame.text.strip())
                if self.stt_turns:
                    if isinstance(frame, TranscriptionFrame) and frame.finalized:
                        self.finish_utterance(force=True)
                    return
                if (isinstance(frame, TranscriptionFinalizedFrame) or frame.finalized
                        or getattr(getattr(frame, "result", None), "from_finalize", False)):
                    self.open_segments = max(0, self.open_segments - 1)
                    if not self.open_segments:
                        self.finish_utterance()
                return
        await self.push_frame(frame, direction)


class VoiceTiming(FrameProcessor):
    """Record approximate end-of-speech to first synthesized audio on the server."""

    def __init__(self, turn: VoiceTurn):
        super().__init__()
        self.turn = turn
        self.resumed_epoch = -1

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSAudioRawFrame) and self.turn.playback:
            epoch = self.turn.playback.epoch
            if self.resumed_epoch != epoch and not self.turn.brain.interrupted:
                self.resumed_epoch = epoch
                await self.push_frame(OutputTransportMessageUrgentFrame({"type": "playback-audio", "epoch": epoch}))
        if isinstance(frame, TTSAudioRawFrame) and self.turn.first_audio_since is not None:
            elapsed_ms = round((time() - self.turn.first_audio_since) * 1000)
            logger.info("Voice turn: {} ms from estimated speech end to first audio", elapsed_ms)
            self.turn.first_audio_since = None
        await self.push_frame(frame, direction)


async def run_connection(connection, *, chrome=False, headless=False, emit=None, live=None, stt_model=None):
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    async with open_agent(
        chrome=chrome, headless=headless, voice=True
    ) as brain, speech_services(stt_model) as (stt, tts):
        vad = VADProcessor(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(start_secs=0.096, stop_secs=VAD_STOP_SECONDS)),
        )
        turn = VoiceTurn(brain, emit, stt_turns=isinstance(stt, DeepgramFluxSTTService))
        brain.narrate = turn.narrate
        worker = PipelineWorker(
            Pipeline([transport.input(), vad, stt, turn, tts, VoiceTiming(turn), transport.output()]),
            params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=24000),
            processor_unusable_policy=ProcessorUnusablePolicy.END,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)

        @transport.event_handler("on_client_connected")
        async def greet(_, _client):
            # Wait for the start frame before injecting the greeting into VoiceTurn.
            await worker.queue_frames([TTSSpeakFrame("Tell me about the fictional lead you'd like to create.")])
            turn.last_activity = time()
            if emit:
                emit({"type": "ready"})

        @transport.event_handler("on_client_disconnected")
        async def disconnect(_, _client):
            await runner.cancel()

        turns = asyncio.create_task(turn.run_turns())
        cast = None
        try:
            if live:
                cast = await live.attach(brain, turn)
            await runner.run()
        finally:
            turns.cancel()
            await asyncio.gather(turns, return_exceptions=True)
            if cast:
                await cast.close()


async def bot(runner_args: SmallWebRTCRunnerArguments):
    await run_connection(
        runner_args.webrtc_connection, chrome=runner_args.cli_args.chrome,
        headless=runner_args.cli_args.headless_crm
    )


if __name__ == "__main__":
    from pipecat.runner.run import main

    # Piper downloads through urllib, which can need a CA bundle on macOS.
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", action="store_true", help="Use installed Google Chrome for EspoCRM.")
    parser.add_argument("--headless-crm", action="store_true", help="Hide the automated CRM window.")
    main(parser)
