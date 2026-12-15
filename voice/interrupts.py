"""Track completed speech segments and discard cues from interrupted audio."""

import re

from pipecat.frames.frames import OutputTransportMessageFrame, TTSSpeakFrame


class Playback:
    def __init__(self, brain, emit):
        self.brain = brain
        self.emit = emit
        self.epoch = 0
        self.serial = 0
        self.pending = {}
        self.reply = 0  # one id per agent turn, so the page shows one bubble per reply

    async def speak(self, push, text, *, review=False):
        segments = re.split(r"(?<=[.?!])\s+(?=[A-Z])", text)
        for index, segment in enumerate(segments):
            if self.brain.interrupted:
                return
            self.serial += 1
            cue = self.serial
            self.pending[cue] = (segment, review and index == len(segments) - 1)
            self.emit({"type": "assistant_queued", "text": segment, "cue": cue, "epoch": self.epoch,
                       "reply": self.reply})
            await push(TTSSpeakFrame(segment))
            # Pipecat queues this message behind the segment's audio at the transport.
            await push(OutputTransportMessageFrame({"type": "playback-played", "cue": cue, "epoch": self.epoch}))

    def heard(self, cue, epoch):
        if type(cue) is not int or epoch != self.epoch:
            return
        item = self.pending.pop(cue, None)
        if item:
            text, review_end = item
            self.brain.heard(text)
            self.emit({"type": "assistant", "text": text, "cue": cue})
            if review_end and self.brain.state.step == "confirming":
                self.brain.review_heard = True

    def cut(self):
        self.pending.clear()
        self.epoch += 1
        self.emit({"type": "interrupted", "epoch": self.epoch})
