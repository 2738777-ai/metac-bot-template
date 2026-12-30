import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENROUTER_API_KEY", "test")
os.environ.setdefault("METACULUS_TOKEN", "test")

import requests
from litellm import Choices, Message, ModelResponse, Usage
from forecasting_tools import MetaculusClient

import xiaowang_budget
import xiaowang_model
import xiaowang_trial
from main import FallTemplateBot2026


def default_llm(value):
    env = {k: v for k, v in os.environ.items() if k not in ("XIAOWANG_MODEL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")}
    if value is not None:
        env["XIAOWANG_MODEL"] = value
    with patch.dict(os.environ, env, clear=True):
        return FallTemplateBot2026._llm_config_defaults()["default"]


class ModelSwitchTests(unittest.TestCase):
    def test_unset_or_empty_keeps_the_factory_model_untouched(self):
        for value in (None, "", "  "):
            llm = default_llm(value)
            self.assertEqual(llm.model, "openrouter/openai/gpt-4o")
            self.assertEqual(type(llm).__name__, "_PacedOpenRouterReasoner")
            self.assertEqual(llm.litellm_kwargs["temperature"], 0.3)
            self.assertNotIn("extra_body", llm.litellm_kwargs)
            self.assertNotIn("max_tokens", llm.litellm_kwargs)

    def test_switch_uses_official_high_effort_settings_and_asks_votes_together(self):
        llm = default_llm("gpt-5.1-high")
        self.assertEqual(type(llm).__name__, "CompleteAnswerLlm")
        self.assertEqual(llm.model, "openrouter/openai/gpt-5.1")
        self.assertEqual(llm.litellm_kwargs["extra_body"], {"reasoning": {"effort": "high"}})
        self.assertEqual(llm.litellm_kwargs["timeout"], 900)
        self.assertIsNone(llm.litellm_kwargs["temperature"])

    def test_glm_presets_follow_official_settings(self):
        for name in ("glm-5.3-flash",):
            llm = default_llm(name)
            self.assertEqual(type(llm).__name__, "CompleteAnswerLlm")
            self.assertEqual(llm.model, f"openrouter/z-ai/{name}")
            self.assertEqual(llm.litellm_kwargs["temperature"], 0.3)
            self.assertEqual(llm.litellm_kwargs["max_tokens"], 24000)
            self.assertEqual(llm.litellm_kwargs["extra_body"]["provider"]["order"], ["z-ai/fp8"])

    def test_votes_stay_at_five_unless_a_known_model_is_switched_on(self):
        for value, expected in (("", 5), ("打錯", 5), ("gpt-5.1-high", 1), ("glm-5.3-flash", 1)):
            with patch.dict(os.environ, {"XIAOWANG_MODEL": value}):
                self.assertEqual(xiaowang_model.votes(), expected)

    def _ask(self, message):
        llm = default_llm("gpt-5.1-high")
        llm.allowed_tries = 1
        old = xiaowang_budget.gate()
        self.addCleanup(xiaowang_budget.use, old)
        xiaowang_budget.use(xiaowang_budget.Gate(read_bill=lambda: dict(usage_daily=0, limit=5, limit_remaining=5, limit_reset="daily")))
        response = ModelResponse(choices=[Choices(message=message, finish_reason="length")], usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        with patch("forecasting_tools.ai_models.general_llm.acompletion", return_value=response):
            return asyncio.run(llm.invoke("題目"))

    def test_half_finished_thinking_is_never_used_as_an_answer(self):
        with self.assertRaises(Exception):
            self._ask(Message(content=None, reasoning_content="Probability: 99% 還沒想完"))
        self.assertEqual(self._ask(Message(content="Probability: 60%")), "Probability: 60%")

    def test_a_typo_falls_back_with_a_warning_instead_of_stopping(self):
        with self.assertLogs("xiaowang_model", "WARNING"):
            self.assertEqual(default_llm("gpt-5.1-hihg").model, "openrouter/openai/gpt-4o")


class TrialTests(unittest.TestCase):
    def test_every_submission_path_is_blocked(self):
        names = [n for n in dir(MetaculusClient) if n.startswith(("post_", "_post_"))]
        saved = {n: MetaculusClient.__dict__[n] for n in names}
        original = requests.sessions.Session.request
        try:
            blocked = xiaowang_trial.forbid_submissions()
            for name in ("post_binary_question_prediction", "post_numeric_question_prediction", "post_multiple_choice_question_prediction", "post_question_comment", "_post_question_prediction"):
                self.assertIn(name, blocked)
            for name in blocked:
                with self.assertRaisesRegex(RuntimeError, "禁止交卷"):
                    getattr(MetaculusClient(token="x"), name)()
            self.assertEqual(set(names) - set(blocked), {"_post_json_to_questions_while_handling_groups"})
            for send in (requests.post, requests.put, requests.patch, requests.delete):
                with self.assertRaisesRegex(RuntimeError, "禁止交卷"):
                    send("https://www.metaculus.com/api/questions/forecast/", json=[])
        finally:
            requests.sessions.Session.request = original
            for name, value in saved.items():
                setattr(MetaculusClient, name, value)

    def test_stops_before_the_budget_is_used_up(self):
        old, asked = xiaowang_budget.gate(), []
        self.addCleanup(xiaowang_budget.use, old)

        class Bot:
            async def forecast_question(self, question, return_exceptions):
                try:
                    async with xiaowang_budget.gate().question(0.8):
                        asked.append(question.id_of_post)
                        xiaowang_budget.gate().hold(0.8)
                        raise RuntimeError("x")
                except Exception as error:
                    return error

        bill = dict(usage_daily=0.0, limit=5, limit_remaining=5.0, limit_reset="daily")
        questions = [SimpleNamespace(id_of_post=i, question_text="q", api_json={}) for i in range(5)]
        rows = asyncio.run(xiaowang_trial.trial(Bot(), questions, 2.0, read_bill=lambda: bill, pause=0))
        self.assertEqual(asked, [0, 1])
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
