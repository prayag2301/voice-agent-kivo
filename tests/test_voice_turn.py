"""Turn completion when recognizer replies arrive late or out of step with pauses."""

import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
from pipecat.processors.frame_processor import FrameDirection

from voice.pipeline import STT_GRACE_SECONDS, VoiceTurn

DOWN = FrameDirection.DOWNSTREAM


def final(text, *, finalized=False, from_finalize=False):
    return TranscriptionFrame(text, "user", "now", finalized=finalized,
                              result=SimpleNamespace(from_finalize=from_finalize))


class VoiceTurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        brain = SimpleNamespace(playback_ack=False, interrupted=False, state=SimpleNamespace(step="idle"))
        self.turn = VoiceTurn(brain)
        self.turn.push_frame = AsyncMock()
        self.turn.interrupt_output = AsyncMock()

    async def feed(self, *frames):
        for frame in frames:
            await self.turn.process_frame(frame, DOWN)

    def accepted(self):
        items = []
        while not self.turn.inbox.empty():
            items.append(self.turn.inbox.get_nowait()[0])
        return items

    async def test_late_reply_to_an_early_pause_waits_for_the_rest(self):
        # Observed live: the reply finalizing the first pause arrived after the second pause ended,
        # and the second reply came back without Pipecat's finalized flag.
        await self.feed(
            VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.16),
            VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.16),
            final("Create a lead for Marlowe Quisberg.", finalized=True, from_finalize=True),
        )
        self.assertEqual(self.accepted(), [])
        await self.feed(final("Leave the other fields blank and review it.", from_finalize=True))
        self.assertEqual(self.accepted(),
                         ["Create a lead for Marlowe Quisberg. Leave the other fields blank and review it."])
        self.assertEqual((self.turn.open_segments, self.turn.transcript_parts), (0, []))

    async def test_reply_during_continued_speech_is_held(self):
        await self.feed(VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.16),
                        VADUserStartedSpeakingFrame(), final("Yes.", finalized=True, from_finalize=True))
        self.assertEqual(self.accepted(), [])
        await self.feed(VADUserStoppedSpeakingFrame(stop_secs=0.16), final("Save it.", from_finalize=True))
        self.assertEqual(self.accepted(), ["Yes. Save it."])

    async def test_missing_confirmation_falls_back_after_grace(self):
        await self.feed(VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.16),
                        final("Company Paper Kite."))
        self.turn.flush_stale(time.time())
        self.assertEqual(self.accepted(), [])
        self.turn.flush_stale(time.time() + STT_GRACE_SECONDS)
        self.assertEqual(self.accepted(), ["Company Paper Kite."])

    async def test_tail_arriving_after_the_turn_closed_is_not_stranded(self):
        await self.feed(VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.5),
                        final("Leave the other fields blank", finalized=True, from_finalize=True))
        self.assertEqual(self.accepted(), ["Leave the other fields blank"])
        await self.feed(final("and review it."))  # transcribed after a relay stall, no VAD segment
        self.turn.flush_stale(time.time() + STT_GRACE_SECONDS)
        self.assertEqual(self.accepted(), ["and review it."])
        await self.feed(VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.5),
                        final("Yes.", finalized=True, from_finalize=True))
        self.assertEqual(self.accepted(), ["Yes."])

    async def test_flux_turn_ends_once_despite_pauses(self):
        self.turn.stt_turns = True
        await self.feed(VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.5),
                        VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=0.5))
        self.turn.flush_stale(time.time() + STT_GRACE_SECONDS)
        self.assertEqual(self.accepted(), [])  # a pause is not the end of a Flux turn
        await self.feed(final("Create a lead for Harriet Pennington. Leave the rest blank.", finalized=True))
        self.assertEqual(self.accepted(), ["Create a lead for Harriet Pennington. Leave the rest blank."])

    async def test_only_the_first_step_of_a_turn_is_spoken(self):
        spoken = []
        self.turn.speak = AsyncMock(side_effect=lambda text, **_: spoken.append(text))
        self.turn.new_reply()
        for step in ["Opening a new lead form.", "Filling that in.", "Filling that in."]:
            await self.turn.narrate(step)
        self.turn.new_reply()
        await self.turn.narrate("Saving and checking the record.")
        self.assertEqual(spoken, ["Opening a new lead form.", "Saving and checking the record."])


if __name__ == "__main__":
    unittest.main()
