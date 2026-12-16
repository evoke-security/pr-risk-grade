import json
import unittest

import support
from pr_risk_grade import providers
from pr_risk_grade.providers import SCHEMA, Anthropic, OpenAI, ProviderError, Refused, TooLong


class Recorder:
    """A fake HTTP POST answering with the queued (status, body) pairs."""

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def __call__(self, url, headers, payload):
        self.sent.append((url, headers, payload))
        return self.replies.pop(0)


def anthropic(*replies):
    rec = Recorder(*replies)
    return Anthropic("model-a", "key-a", "https://api.anthropic.com", post=rec, sleep=lambda s: None), rec


def openai(*replies):
    rec = Recorder(*replies)
    return OpenAI("model-o", "key-o", "https://api.openai.com/v1/", post=rec, sleep=lambda s: None), rec


GRADES = support.model_grades(levels={"security": "high"})


class AnthropicTest(unittest.TestCase):
    def test_grades_come_back_through_a_forced_tool_call(self):
        body = {"stop_reason": "tool_use", "content": [{"type": "text", "text": "ok"},
                                                       {"type": "tool_use", "name": "submit_grades", "input": GRADES}]}
        p, rec = anthropic((200, json.dumps(body)))
        self.assertEqual(p.grade("SYSTEM", "USER"), GRADES)
        url, headers, payload = rec.sent[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "key-a")
        self.assertEqual(payload["system"], "SYSTEM")
        self.assertEqual(payload["tool_choice"], {"type": "tool", "name": "submit_grades"})
        self.assertEqual(payload["tools"][0]["input_schema"], SCHEMA)
        self.assertNotIn("temperature", payload)

    def test_a_refusal_and_an_overlong_prompt_are_told_apart(self):
        p, _ = anthropic((200, json.dumps({"stop_reason": "refusal", "content": []})))
        with self.assertRaises(Refused):
            p.grade("s", "u")
        p, _ = anthropic((400, '{"type":"error","error":{"type":"invalid_request_error","message":"prompt is too long: 250000 tokens > 200000 maximum"}}'))
        with self.assertRaises(TooLong):
            p.grade("s", "u")

    def test_a_model_that_rejects_a_forced_tool_call_is_asked_for_it_instead(self):
        body = {"stop_reason": "tool_use", "content": [{"type": "thinking", "thinking": "..."},
                                                       {"type": "tool_use", "name": "submit_grades", "input": GRADES}]}
        rejected = '{"type":"error","error":{"type":"invalid_request_error","message":"tool_choice: type \\"tool\\" and \\"any\\" are not supported for this model."}}'
        p, rec = anthropic((400, rejected), (200, json.dumps(body)), (200, json.dumps(body)))
        self.assertEqual(p.grade("SYSTEM", "USER"), GRADES)
        retry = rec.sent[1][2]
        self.assertEqual(retry["tool_choice"], {"type": "auto"})
        self.assertIn("submit_grades", retry["system"])
        # The provider remembers, so the next PR doesn't pay for the rejection again.
        p.grade("SYSTEM", "USER")
        self.assertEqual(len(rec.sent), 3)
        self.assertEqual(rec.sent[2][2]["tool_choice"], {"type": "auto"})

    def test_overload_is_retried(self):
        body = {"stop_reason": "tool_use", "content": [{"type": "tool_use", "name": "submit_grades", "input": GRADES}]}
        p, rec = anthropic((529, "overloaded"), (200, json.dumps(body)))
        self.assertEqual(p.grade("s", "u"), GRADES)
        self.assertEqual(len(rec.sent), 2)


class OpenAITest(unittest.TestCase):
    def reply(self, content=None, refusal=None, finish="stop"):
        return 200, json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}]})

    def test_grades_come_back_as_strict_json_schema_output(self):
        p, rec = openai(self.reply(json.dumps(GRADES)))
        self.assertEqual(p.grade("SYSTEM", "USER"), GRADES)
        url, headers, payload = rec.sent[0]
        self.assertEqual(url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer key-o")
        self.assertEqual(payload["messages"][0], {"role": "system", "content": "SYSTEM"})
        fmt = payload["response_format"]
        self.assertEqual((fmt["type"], fmt["json_schema"]["strict"], fmt["json_schema"]["schema"]), ("json_schema", True, SCHEMA))

    def test_refusals_truncation_and_context_errors(self):
        p, _ = openai(self.reply(refusal="I can't help with that."))
        with self.assertRaises(Refused):
            p.grade("s", "u")
        p, _ = openai(self.reply('{"dimensions": {', finish="length"))
        with self.assertRaises(ProviderError):
            p.grade("s", "u")
        p, _ = openai((400, '{"error": {"code": "context_length_exceeded", "message": "maximum context length"}}'))
        with self.assertRaises(TooLong):
            p.grade("s", "u")

    def test_persistent_server_errors_fail_after_three_tries(self):
        p, rec = openai((500, "boom"), (502, "boom"), (503, "boom"))
        with self.assertRaises(ProviderError) as e:
            p.grade("s", "u")
        self.assertNotIsInstance(e.exception, TooLong)
        self.assertEqual(len(rec.sent), 3)


class SchemaTest(unittest.TestCase):
    def test_the_schema_meets_strict_structured_output_rules(self):
        # OpenAI's strict mode rejects any object that allows extra keys or leaves a key optional.
        def walk(node):
            if node.get("type") == "object":
                self.assertIs(node["additionalProperties"], False)
                self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                for child in node["properties"].values():
                    walk(child)
        walk(SCHEMA)


class FromEnvTest(unittest.TestCase):
    def test_the_provider_follows_the_key_that_is_set(self):
        first, second = providers.from_env({"OPENAI_API_KEY": "k", "RISK_GRADE_MODEL": "m"})
        self.assertEqual((first.label, second), ("openai:m", None))
        first, _ = providers.from_env({"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k2", "RISK_GRADE_MODEL": "m"})
        self.assertEqual(first.name, "anthropic")

    def test_a_second_look_defaults_to_the_first_provider_and_can_use_another(self):
        env = {"ANTHROPIC_API_KEY": "k", "RISK_GRADE_MODEL": "small", "RISK_GRADE_ESCALATE_MODEL": "large"}
        first, second = providers.from_env(env)
        self.assertEqual((first.label, second.label), ("anthropic:small", "anthropic:large"))
        env |= {"RISK_GRADE_ESCALATE_PROVIDER": "openai", "OPENAI_API_KEY": "k2", "OPENAI_BASE_URL": "http://localhost:8000/v1"}
        _, second = providers.from_env(env)
        self.assertEqual((second.label, second.base_url), ("openai:large", "http://localhost:8000/v1"))

    def test_missing_settings_say_what_is_missing(self):
        for env, msg in [({}, "ANTHROPIC_API_KEY or OPENAI_API_KEY"),
                         ({"OPENAI_API_KEY": "k"}, "RISK_GRADE_MODEL"),
                         ({"RISK_GRADE_PROVIDER": "anthropic", "RISK_GRADE_MODEL": "m", "OPENAI_API_KEY": "k"}, "ANTHROPIC_API_KEY"),
                         ({"RISK_GRADE_PROVIDER": "gemini", "RISK_GRADE_MODEL": "m"}, "unknown provider"),
                         ({"OPENAI_API_KEY": "k", "RISK_GRADE_MODEL": "m", "RISK_GRADE_TEMPERATURE": "hot"}, "RISK_GRADE_TEMPERATURE")]:
            with self.subTest(env=env), self.assertRaisesRegex(ProviderError, msg):
                providers.from_env(env)

    def test_temperature_is_sent_only_when_set(self):
        first, _ = providers.from_env({"OPENAI_API_KEY": "k", "RISK_GRADE_MODEL": "m", "RISK_GRADE_TEMPERATURE": "0"})
        rec = Recorder((200, json.dumps({"choices": [{"message": {"content": json.dumps(GRADES)}}]})))
        first.post = rec
        first.grade("s", "u")
        self.assertEqual(rec.sent[0][2]["temperature"], 0.0)


if __name__ == "__main__":
    unittest.main()
