"""Checks for cancellation and audible confirmation at the voice boundary."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent.brain import Brain
from browser import actions
from voice.interrupts import Playback


def brain_with(client=None):
    brain = Brain(client, object(), "claude-haiku-5-5", lambda _: None, voice=True)
    brain.playback_ack = True
    return brain


class InterruptTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_model_generation_is_cancelled(self):
        started = asyncio.Event()

        async def generate(**_):
            started.set()
            await asyncio.Future()

        brain = brain_with(SimpleNamespace(messages=SimpleNamespace(create=generate)))
        turn = asyncio.create_task(brain.turn("What's the source for?"))
        await asyncio.wait_for(started.wait(), 1)
        brain.interrupt()
        self.assertEqual(await asyncio.wait_for(turn, 1), "")
        self.assertEqual(brain.history[-1]["role"], "user")
        self.assertIsNone(brain.generation)

    async def test_started_browser_action_finishes(self):
        started, finish = asyncio.Event(), asyncio.Event()
        brain = brain_with()
        brain.state.step = "collecting"
        recorded = []
        brain.on_action = lambda name, _, result: recorded.append((name, result.ok))

        async def update(*_):
            started.set()
            await finish.wait()
            return actions.ActionResult(True, "Checked", {"last_name": "Miller"})

        async def tool_turn(*_):
            await brain._run_tool("set_field", {"field": "last_name", "value": "Miller"}, [])
            self.fail("The interrupted turn should stop before another action.")

        with patch.object(actions, "set_field", update), patch.object(brain, "_ask_claude", tool_turn):
            turn = asyncio.create_task(brain.turn("Use Miller."))
            await asyncio.wait_for(started.wait(), 1)
            brain.interrupt()
            self.assertFalse(turn.done())
            finish.set()
            self.assertEqual(await asyncio.wait_for(turn, 1), "")
        self.assertEqual(brain.state.fields["last_name"].value, "Miller")
        self.assertEqual(recorded, [("set_field", True)])

    async def test_interrupted_review_requires_an_audible_fresh_review(self):
        brain = brain_with()
        brain.state.step = "confirming"
        brain.state.review = {
            "first_name": "Eva", "last_name": "Miller",
            "company": "", "email": "", "phone": "", "source": "", "status": "New",
        }
        playback = Playback(brain, lambda _: None)
        push = AsyncMock()
        await playback.speak(push, "First name Eva. Last name Miller. Save this lead?", review=True)
        playback.heard(1, 0)
        playback.cut()
        playback.heard(2, 0)
        playback.heard(3, 0)
        self.assertEqual(brain.state.last_spoken, "First name Eva.")
        self.assertFalse(brain.review_heard)
        with patch.object(actions, "save", new_callable=AsyncMock) as save:
            self.assertIn("Save this lead?", await brain.turn("Yes."))
            save.assert_not_awaited()
