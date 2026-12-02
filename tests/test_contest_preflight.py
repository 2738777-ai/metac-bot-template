import io
import runpy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MAIN = Path(__file__).parents[1] / "main.py"


def question(post_id, question_id, history=None):
    raw = {} if history is None else {"my_forecasts": {"history": history}}
    return SimpleNamespace(
        id_of_post=post_id,
        id_of_question=question_id,
        already_forecasted=False,
        api_json={"question": raw},
    )


class ContestPreflightTests(unittest.TestCase):
    def run_cli(self, options, questions):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch("sys.argv", [str(MAIN), *options]),
            patch("forecasting_tools.MetaculusClient") as client,
            patch("bot_helpers.check_environment") as check_environment,
            patch.object(__import__("xiaowang_lens"), "enabled", return_value=False),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            client.return_value.CURRENT_AI_COMPETITION_ID = "seasonal-fixture"
            client.return_value.CURRENT_MINIBENCH_ID = "minibench"
            client.return_value.get_all_open_questions_from_tournament.return_value = questions
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(MAIN), run_name="__main__")
            if result.exception.code == 0:
                check_environment.assert_called_once_with(strict=True, require_llm=False)
            return (
                result.exception.code,
                output.getvalue(),
                errors.getvalue(),
                client.return_value,
            )

    def test_lists_only_confirmed_unanswered_market_pulse_children(self):
        code, output, _, client = self.run_cli(
            ["--pilot-project", "market-pulse", "--list-open"],
            [question(70, 701, []), question(70, 702, [0.4]), question(71, 711)],
        )
        self.assertEqual(code, 0)
        self.assertIn("post=70 question=701", output)
        self.assertNotIn("question=702", output)
        self.assertNotIn("question=711", output)
        self.assertIn("No model calls or submissions.", output)
        client.get_all_open_questions_from_tournament.assert_called_once_with("market-pulse-26q4")

    def test_requires_child_id_when_a_post_contains_multiple_questions(self):
        options = ["--pilot-project", "market-pulse", "--pilot-post-id", "70"]
        questions = [question(70, 701, []), question(70, 702, [])]
        code, _, errors, _ = self.run_cli(options, questions)
        self.assertEqual(code, 2)
        self.assertIn("specify --pilot-question-id", errors)
        selected = [*options, "--pilot-question-id", "702"]
        code, output, _, _ = self.run_cli(selected, questions)
        self.assertEqual(code, 0)
        self.assertIn("post 70, question 702", output)

    def test_keeps_existing_minibench_single_post_path(self):
        code, output, _, client = self.run_cli(
            ["--pilot-project", "minibench", "--pilot-post-id", "71"],
            [question(71, 711, [])],
        )
        self.assertEqual(code, 0)
        self.assertIn("Matched one unanswered question in minibench", output)
        client.get_all_open_questions_from_tournament.assert_called_once_with("minibench")
