"""Offline checks for the Save gate, duplicate warnings and the silence prompt."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent.brain import YES, Brain
from browser import actions

REVIEW = {"first_name": "Ava", "last_name": "Ellis", "company": "", "email": "",
          "phone": "", "source": "", "status": "New"}


def confirming_brain():
    brain = Brain(None, SimpleNamespace(url="https://crm.example/#Lead/create"), "model", lambda _: None)
    brain.state.step, brain.state.review = "confirming", dict(REVIEW)
    return brain


class GateTests(unittest.IsolatedAsyncioTestCase):
    def test_only_a_clear_yes_confirms(self):
        for text in ["Yes.", "yes", "Yeah, save it.", "Yes please.", "Yep!", "Okay, go ahead.",
                     "That's right.", "Please save it.", "Yes, yes.", "Correct, save the lead.", "Yes, create it anyway."]:
            self.assertTrue(YES.fullmatch(text), text)
        for text in ["No.", "Yes, but change the email.", "Please.", "Save it with Partner as source.",
                     "What does source mean?", "Yes the last name is Meyer.", ""]:
            self.assertFalse(YES.fullmatch(text), text)

    async def test_duplicate_warning_needs_its_own_yes(self):
        brain = confirming_brain()
        duplicate = actions.ActionResult(False, "EspoCRM found a lead that might already exist: Ava Ellis.",
                                         REVIEW, duplicate=True)
        saved = actions.ActionResult(True, "Lead created and verified.", REVIEW, "https://crm.example/#Lead/view/1")
        with patch.object(actions, "save", AsyncMock(side_effect=[duplicate, saved])) as save:
            reply = await brain.turn("Yes.")
            self.assertIn("might already exist", reply)
            self.assertIn("create it anyway", reply)
            self.assertEqual((brain.state.step, brain.state.review), ("confirming", REVIEW))
            self.assertFalse(save.await_args.kwargs["allow_duplicate"])

            reply = await brain.turn("Yes, save it.")
            self.assertTrue(save.await_args.kwargs["allow_duplicate"])
        self.assertEqual(brain.state.step, "done")
        self.assertIn("#Lead/view/1", reply)

    async def test_anything_but_yes_drops_the_duplicate_approval(self):
        brain = confirming_brain()
        brain.state.duplicate = "EspoCRM found a lead that might already exist."
        brain._ask_claude = AsyncMock(return_value="What should I change?")
        await brain.turn("Hmm, not sure.")
        self.assertIsNone(brain.state.duplicate)
        self.assertIsNone(brain.state.review)
        self.assertEqual(brain.state.step, "collecting")

    async def test_a_complete_draft_is_reviewed_without_asking(self):
        draft = {**REVIEW, "company": "Paper Kite", "email": "ava@example.com",
                 "phone": "+12025550147", "source": "Partner"}
        tool_calls = [SimpleNamespace(type="tool_use", id=f"t{index}", name="set_field",
                                      input={"field": key, "value": value},
                                      model_dump=lambda **_: {})
                      for index, (key, value) in enumerate(draft.items()) if key != "status"]
        text = SimpleNamespace(type="text", text="All set. Would you like me to review it?", model_dump=lambda **_: {})
        create = AsyncMock(side_effect=[SimpleNamespace(content=tool_calls), SimpleNamespace(content=[text])])
        brain = Brain(SimpleNamespace(messages=SimpleNamespace(create=create)),
                      SimpleNamespace(url="https://crm.example/#Lead/create"), "model", lambda _: None)
        brain.state.step = "collecting"

        async def fill(_page, key, value):
            return actions.ActionResult(True, "Updated.", {key: value})

        with patch.object(actions, "set_field", fill), patch.object(actions, "read_form", AsyncMock(return_value=draft)):
            reply = await brain.turn("Ava Ellis, Paper Kite, ava@example.com, +12025550147, source Partner.")
        self.assertTrue(reply.endswith("Save this lead?"), reply)
        self.assertEqual((brain.state.step, brain.state.review), ("confirming", draft))

    async def test_silence_prompts_once_and_fits_the_step(self):
        brain = confirming_brain()
        self.assertEqual(await brain.turn(""), "")  # the review already asked; don't ask again
        brain = Brain(None, SimpleNamespace(url=""), "model", lambda _: None)
        brain.state.step = "collecting"
        self.assertIn("still here", await brain.turn(""))
        self.assertEqual(await brain.turn(""), "")

    async def test_spoken_dropdown_variants_match(self):
        self.assertEqual(actions.loose("website"), actions.loose("Web Site"))
        self.assertEqual(actions.loose("E-mail"), actions.loose("Email"))
        self.assertNotEqual(actions.loose("in progress"), actions.loose("In Process"))

    def test_text_fields_reject_values_crm_would_store_blindly(self):
        email, _ = actions.TEXT_CHECKS["email"]
        phone, _ = actions.TEXT_CHECKS["phone"]
        self.assertTrue(email.fullmatch("ava.ellis@example.com"))
        self.assertFalse(email.fullmatch("ava at example dot com"))
        for number in ["+12025550146", "(202) 555-0147", "+49 30 1234567"]:
            self.assertTrue(phone.fullmatch(number), number)
        for number in ["two oh two", "555-12"]:
            self.assertFalse(phone.fullmatch(number), number)


if __name__ == "__main__":
    unittest.main()
