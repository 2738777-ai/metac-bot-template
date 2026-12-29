"""假的模型：離線、固定種子。會故意混進幾張壞票，讓整條流程真的被考到。
special[第幾次發送] = 回應，或 例外，或 (回應或例外, 偷偷扣的錢)。billed 是「真正被扣的錢」，執行器看不到。
"""
import json, random


def good(arm, rng):
    if arm == "A":
        return dict(note="假回應", basis="judgment", branches=[dict(label="base", w=1, p=round(rng.uniform(.05, .95), 2))])
    return dict(note="假回應", basis="judgment",
                branches=[dict(label="low", w=.33, p=round(rng.uniform(.05, .4), 2)), dict(label="mid", w=.33, p=.5), dict(label="high", w=.33, p=round(rng.uniform(.6, .95), 2))],
                reverse=dict(assumption="假設甲", change="改成乙", branch="low", alt_p=.97))


def reply(answer, *, cost=.0013, finish="stop", model="openai/gpt-6-luna-20260922", provider="OpenAI", **more):
    text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    return 200, dict(dict(model=model, provider=provider, choices=[dict(finish_reason=finish, message=dict(content=text))], usage=dict(cost=cost, is_byok=False)), **more), None


class Fake:
    def __init__(self, special=None):
        self.n, self.rng, self.special, self.seen, self.billed = 0, random.Random(5), special or {}, [], 0

    def __call__(self, body):
        self.n += 1
        self.seen.append(body)
        x, secret = self.special.get(self.n), None
        if x is None:
            arm = "B" if "Stress-test" in body["messages"][0]["content"] else "A"
            broken = not self.special and self.n in (7, 90, 171, 300)
            x = reply("不是 JSON", cost=.0025, finish="length" if self.n == 7 else "stop") if broken else reply(good(arm, self.rng))
        elif isinstance(x, tuple) and len(x) == 2:
            x, secret = x
        if isinstance(x, Exception):
            self.billed += secret or 0
            raise x
        status, answer, wait = x
        if status == 200 and isinstance(answer, dict):
            answer = dict({"id": f"假-{self.n}"}, **answer)  # 每張收據編號不同
        if secret is None:
            c = ((answer or {}).get("usage") or {}).get("cost")
            secret = c if type(c) in (int, float) and c > 0 else 0
        self.billed += secret
        return status, answer, wait
