import unittest

from voice.pipeline import spoken_reply


class SpokenReplyTests(unittest.TestCase):
    def test_workflow_emphasis_and_bullets_are_plain_speech(self):
        self.assertEqual(
            spoken_reply("1. **Start:** Tell me the name.\n2. **Details:** Give me the fields.\n* *Status* is optional."),
            "1. Start: Tell me the name. 2. Details: Give me the fields. Status is optional.",
        )

    def test_literal_symbols_and_review_confirmation_survive(self):
        self.assertEqual(
            spoken_reply("Company: A*STAR\n- Phone: (blank)\nSave this lead?"),
            "Company: A*STAR. The other fields are blank. Save this lead?",
        )
