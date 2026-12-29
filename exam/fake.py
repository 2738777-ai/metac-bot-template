"""假的模型：離線、固定種子。會故意混進幾張壞票，讓整條流程真的被考到。"""
import json, random


def good(arm, rng):
    if arm == "A":
        return dict(note="假回應", basis="judgment", branches=[dict(label="base", w=1, p=round(rng.uniform(.05, .95), 2))])
    return dict(note="假回應", basis="judgment",
                branches=[dict(label="low", w=.33, p=round(rng.uniform(.05, .4), 2)), dict(label="mid", w=.33, p=.5), dict(label="high", w=.33, p=round(rng.uniform(.6, .95), 2))],
                reverse=dict(assumption="假設甲", change="改成乙", branch="low", alt_p=.97))


def reply(answer, *, cost=.0013, finish="stop", model="openai/gpt-6-luna-20260922", provider="OpenAI", **more):
    text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    return 200, dict(dict(id="假", model=model, provider=provider, choices=[dict(finish_reason=finish, message=dict(content=text))], usage=dict(cost=cost, is_byok=False)), **more)


class Fake:
    def __init__(self, special=None):
        self.n, self.rng, self.special, self.seen = 0, random.Random(5), special or {}, []
        self.billed, self.others = 0, {}  # 真正被扣的錢；別人（正式小王）同時用掉的錢

    def meter(self):
        from decimal import Decimal as D
        return D(str(round(self.billed, 9))) + D(str(self.others.get(self.n, 0)))

    def __call__(self, body):
        self.n += 1
        self.seen.append(body)
        x = self.answer(body)
        if isinstance(x, tuple) and len(x) == 3:  # (狀態碼或例外, 物件, 偷偷扣的錢)
            self.billed += x[2]
            x = x[0] if isinstance(x[0], Exception) else x[:2]
        elif not isinstance(x, Exception):
            try:
                c = x[1]["usage"]["cost"]
                self.billed += c if type(c) in (int, float) and c > 0 else 0
            except (KeyError, TypeError):
                pass
        if isinstance(x, Exception):
            raise x
        return x

    def answer(self, body):
        if self.n in self.special:
            return self.special[self.n]
        arm = "B" if "Stress-test" in body["messages"][0]["content"] else "A"
        if not self.special and self.n in (7, 90, 171, 300):
            return reply("不是 JSON", cost=.0025, finish="length" if self.n == 7 else "stop")
        return reply(good(arm, self.rng))
