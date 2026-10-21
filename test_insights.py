import json
import unittest

from insights import InvalidEventError, LLMError, generate_team_insight

EVENTS = [
    {"type": "pr_opened", "id": "pr-1", "timestamp": "2026-01-01T09:00:00Z"},
    {"type": "pr_merged", "id": "pr-1", "timestamp": "2026-01-02T09:00:00Z"},
    {"type": "deployment", "timestamp": "2026-01-03T12:00:00Z"},
    {"type": "incident", "timestamp": "2026-01-04T12:00:00Z"},
]
GOOD_REPLY = json.dumps({
    "summary": "The team merged one pull request with an average cycle time of 24 hours.",
    "recommendations": ["Continue monitoring pull request cycle time."],
})


class FakeLLM:
    """Returns the scripted replies in order. An exception in the list gets raised instead."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, prompt, timeout_seconds):
        self.prompts.append(prompt)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class TestGenerateTeamInsight(unittest.TestCase):
    def test_spec_example(self):
        llm = FakeLLM(GOOD_REPLY)
        result = generate_team_insight("platform", EVENTS, llm)
        self.assertEqual(result["team_id"], "platform")
        self.assertEqual(result["metrics"], {
            "merged_prs": 1,
            "average_pr_cycle_time_hours": 24.0,
            "deployments": 1,
            "incidents": 1,
        })
        self.assertEqual(result["insight"], json.loads(GOOD_REPLY))
        # prompt must only carry aggregates
        self.assertNotIn("pr-1", llm.prompts[0])
        self.assertNotIn("2026-01", llm.prompts[0])

    def test_unmatched_prs_are_ignored_for_cycle_time(self):
        events = EVENTS + [
            {"type": "pr_opened", "id": "pr-2", "timestamp": "2026-01-05T00:00:00Z"},  # never merged
            {"type": "pr_merged", "id": "pr-9", "timestamp": "2026-01-05T00:00:00Z"},  # opened before window
            {"type": "pr_merged", "id": "pr-3", "timestamp": "2026-01-01T12:00:00Z"},  # out of order
            {"type": "pr_opened", "id": "pr-3", "timestamp": "2026-01-01T00:00:00Z"},
        ]
        metrics = generate_team_insight("platform", events, FakeLLM(GOOD_REPLY))["metrics"]
        self.assertEqual(metrics["merged_prs"], 3)
        self.assertEqual(metrics["average_pr_cycle_time_hours"], 18.0)  # (24 + 12) / 2

    def test_malformed_events_raise(self):
        bad = [
            [{"type": "commit", "timestamp": "2026-01-01T00:00:00Z"}],
            [{"type": "incident", "timestamp": "2026-01-01T00:00:00+00:00"}],  # not Z
            [{"type": "incident", "timestamp": "nope"}],
            [{"type": "pr_opened", "timestamp": "2026-01-01T00:00:00Z"}],  # no id
            [{"type": [], "timestamp": "2026-01-01T00:00:00Z"}],  # type must be a string
            ["not a dict"],
        ]
        for events in bad:
            with self.subTest(events=events):
                with self.assertRaises(InvalidEventError):
                    generate_team_insight("platform", events, FakeLLM())

    def test_retries_once_on_transient_error(self):
        llm = FakeLLM(TimeoutError(), GOOD_REPLY)
        generate_team_insight("platform", EVENTS, llm)
        self.assertEqual(len(llm.prompts), 2)

        llm = FakeLLM(TimeoutError(), ConnectionError(), GOOD_REPLY)
        with self.assertRaises(LLMError):
            generate_team_insight("platform", EVENTS, llm)
        self.assertEqual(len(llm.prompts), 2)  # gave up, never reached the third reply

    def test_bad_llm_response_rejected(self):
        for reply in ["not json", "[]", '{"summary": "ok"}', '{"summary": "ok", "recommendations": [1]}', None]:
            with self.subTest(reply=reply):
                llm = FakeLLM(reply)
                with self.assertRaises(LLMError):
                    generate_team_insight("platform", EVENTS, llm)
                self.assertEqual(len(llm.prompts), 1)  # no retry on bad output


if __name__ == "__main__":
    unittest.main()
