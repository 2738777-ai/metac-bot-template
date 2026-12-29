import os
import unittest
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

from main import FallTemplateBot2026


class ResearchDateTests(unittest.TestCase):
    def test_researcher_knows_what_day_it_is(self):
        question = SimpleNamespace(question_text="q", resolution_criteria="r", fine_print="f")
        prompt = FallTemplateBot2026._get_research_prompt(question, "openrouter/google/gemini-3.5-flash-lite")
        self.assertIn(f"Today is {datetime.now():%Y-%m-%d}.", prompt)


if __name__ == "__main__":
    unittest.main()
