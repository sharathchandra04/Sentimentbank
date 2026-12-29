"""Offline tests for prompts.py and conversation.py. The LLM send function
is faked and records every prompt, so the reminder schedule can be checked
exactly. Run with:  python -m unittest test_prompts_conversation -v
"""

import unittest

import conversation as conversation_module
import prompts


class MasterPromptTests(unittest.TestCase):
    def test_master_prompt_states_the_goal(self):
        text = prompts.build_master_prompt()
        self.assertIn("YOUR GOAL", text)
        self.assertIn("Sentimentbank", text)
        self.assertIn("stand-up", text)

    def test_master_prompt_carries_all_three_given_examples(self):
        text = prompts.build_master_prompt()
        self.assertIn("malabaddhakam expressions", text)
        self.assertIn("katha addam tirigindi", text)
        self.assertIn("antharinchi potunna kala", text)

    def test_master_prompt_has_the_rules(self):
        text = prompts.build_master_prompt()
        self.assertIn("ONE WHOLE UNIT", text)          # never split a phrase
        self.assertIn("exactly ONE sentence", text)    # never split a comment
        self.assertIn("NEVER INVENT", text)            # plain comments -> empty list
        self.assertIn("mock potential", text)          # sincere phrases can qualify
        for tag in prompts.COMEDY_TAGS:
            self.assertIn(tag, text)

    def test_max_phrases_is_configurable_in_the_prompt(self):
        self.assertIn("up to 5", prompts.build_master_prompt(5))
        self.assertIn("up to 3", prompts.build_master_prompt(3))
        self.assertIn("up to 3", prompts.build_query_prompt("some comment", 3))


class FakeSend:
    """Records every prompt it is asked to send and replies with a marker."""

    def __init__(self):
        self.sent = []

    def __call__(self, prompt_text):
        self.sent.append(prompt_text)
        return f"reply-{len(self.sent)}"


class PacingTests(unittest.TestCase):
    """429 handling: wait and retry the same query; delay between calls."""

    def make(self, send, **kwargs):
        kwargs.setdefault("sleep", lambda seconds: self.sleeps.append(seconds))
        self.sleeps = []
        conv = conversation_module.LLMConversation(send=send, **kwargs)
        conv.start()
        return conv

    def test_rate_limit_is_retried_with_growing_waits(self):
        attempts = []
        def flaky(prompt_text):
            attempts.append(prompt_text)
            if len(attempts) < 3:
                raise RuntimeError("LLM request failed: HTTP 429 from groq")
            return "the reply"
        conv = self.make(flaky, delay_seconds=0, rate_limit_backoff_seconds=20)
        self.assertEqual(conv.extract("a comment"), "the reply")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.sleeps, [20, 40])

    def test_rate_limit_gives_up_after_retries(self):
        def always_limited(prompt_text):
            raise RuntimeError("LLM request failed: HTTP 429 from groq")
        conv = self.make(always_limited, delay_seconds=0, rate_limit_retries=2,
                         rate_limit_backoff_seconds=5)
        with self.assertRaisesRegex(RuntimeError, "429"):
            conv.extract("a comment")
        self.assertEqual(self.sleeps, [5, 10])

    def test_other_errors_are_not_retried(self):
        calls = []
        def broken(prompt_text):
            calls.append(prompt_text)
            raise RuntimeError("LLM request failed: HTTP 403 from groq")
        conv = self.make(broken, delay_seconds=0)
        with self.assertRaisesRegex(RuntimeError, "403"):
            conv.extract("a comment")
        self.assertEqual(len(calls), 1)

    def test_delay_applies_between_calls_not_before_the_first(self):
        conv = self.make(FakeSend(), delay_seconds=3)
        conv.extract("one")
        conv.extract("two")
        conv.extract("three")
        self.assertEqual(self.sleeps, [3, 3])


class ReminderScheduleTests(unittest.TestCase):
    def make_conversation(self, **kwargs):
        fake = FakeSend()
        conv = conversation_module.LLMConversation(send=fake, **kwargs)
        conv.start()
        return conv, fake

    def test_first_query_carries_the_master_prompt(self):
        conv, fake = self.make_conversation()
        conv.extract("first comment")
        self.assertIn("YOUR GOAL", fake.sent[0])
        self.assertIn("malabaddhakam expressions", fake.sent[0])
        self.assertEqual(conv.reminders_sent, 1)

    def test_queries_2_to_10_are_short(self):
        conv, fake = self.make_conversation()
        for index in range(10):
            conv.extract(f"comment {index + 1}")
        for prompt_text in fake.sent[1:10]:
            self.assertNotIn("YOUR GOAL", prompt_text)
        self.assertEqual(conv.queries_sent, 10)
        self.assertEqual(conv.reminders_sent, 1)

    def test_every_10_queries_the_goal_is_reminded(self):
        conv, fake = self.make_conversation()
        for index in range(25):
            conv.extract(f"comment {index + 1}")
        reminder_positions = [
            number for number, prompt_text in enumerate(fake.sent, start=1)
            if "YOUR GOAL" in prompt_text
        ]
        self.assertEqual(reminder_positions, [1, 11, 21])
        self.assertEqual(conv.reminders_sent, 3)
        self.assertEqual(conv.queries_sent, 25)

    def test_reminder_queries_carry_the_examples_again(self):
        conv, fake = self.make_conversation()
        for index in range(11):
            conv.extract(f"comment {index + 1}")
        self.assertIn("antharinchi potunna kala", fake.sent[10])

    def test_start_resets_the_schedule(self):
        conv, fake = self.make_conversation()
        for index in range(5):
            conv.extract(f"comment {index + 1}")
        conv.start()
        self.assertEqual(conv.queries_sent, 0)
        conv.extract("after restart")
        self.assertIn("YOUR GOAL", fake.sent[-1])

    def test_reminder_interval_is_configurable(self):
        conv, fake = self.make_conversation(remind_every=3)
        for index in range(7):
            conv.extract(f"comment {index + 1}")
        reminder_positions = [
            number for number, prompt_text in enumerate(fake.sent, start=1)
            if "YOUR GOAL" in prompt_text
        ]
        self.assertEqual(reminder_positions, [1, 4, 7])

    def test_extract_many_applies_the_rule_across_the_batch(self):
        conv, fake = self.make_conversation()
        replies = conv.extract_many([f"comment {i}" for i in range(12)])
        self.assertEqual(len(replies), 12)
        self.assertIn("YOUR GOAL", fake.sent[10])  # query 11 in the batch


if __name__ == "__main__":
    unittest.main()
