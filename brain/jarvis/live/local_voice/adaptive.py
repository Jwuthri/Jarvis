"""Conservative English fast answers and model selection for the local speech pipeline."""

import re
from fractions import Fraction
from functools import lru_cache
from operator import add, mul, sub, truediv

from jarvis.live.local_voice.base import TalkError

UNITS = {
    ("day", "hour"): 24,
    ("hour", "minute"): 60,
    ("minute", "second"): 60,
    ("meter", "centimeter"): 100,
    ("kilogram", "gram"): 1000,
    ("kilometer", "meter"): 1000,
}
ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
NUMBERS = {n: i for i, n in enumerate(ONES)}
for i, word in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2):
    NUMBERS[word] = i * 10
    for j in range(1, 10):
        NUMBERS[word + " " + ONES[j]] = i * 10 + j
NUMBERS["one hundred"] = 100
OPERATIONS = {
    "plus": add,
    "+": add,
    "minus": sub,
    "-": sub,
    "times": mul,
    "multiplied by": mul,
    "x": mul,
    "×": mul,
    "*": mul,
    "divided by": truediv,
    "/": truediv,
    "÷": truediv,
    "percent of": lambda a, b: a * b / 100,
    "% of": lambda a, b: a * b / 100,
}


def number(text):
    if re.fullmatch(r"[0-9]{1,7}", text):
        return int(text)
    return NUMBERS[text.replace("-", " ")]


def fast_answer(text):
    """Only complete single-operation questions with exact integer answers."""
    text = text.lower().strip().rstrip("?.!").replace("’", "'")
    if len(text) > 120:
        return None
    try:
        question = re.fullmatch(r"(?:please )?(?:what is|what's|how much is|calculate) (.+)", text)
        if question:
            expr = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", question[1])
            if expr.startswith("half of "):
                value = Fraction(number(expr[8:]), 2)
            else:
                pair = re.fullmatch(
                    r"(.+?)\s*(plus|minus|times|multiplied by|divided by|percent of|% of|\bx\b|[+×*/÷-])\s*(.+)",
                    expr,
                )
                if not pair:
                    return None
                value = OPERATIONS[pair[2]](Fraction(number(pair[1])), Fraction(number(pair[3])))
            if value.denominator == 1:
                return str(value.numerator) + "."
        convert = re.fullmatch(r"convert (.+) (\w+?)s? (?:to|into) (\w+?)s?", text)
        count = re.fullmatch(r"how many (\w+?)s? (?:are )?in (.+) (\w+?)s?", text)
        if convert or count:
            amount, source, target = convert.groups() if convert else (count[2], count[3], count[1])
            result = number(amount) * UNITS[source, target]
            return f"{result} {target}{'s' if result != 1 else ''}."
    except (KeyError, ZeroDivisionError):
        pass
    return None


def local_only(text):
    return bool(
        re.match(
            r"^(?:jarvis[,! ]+)?(?:please )?(?:answer locally|keep (?:this|it) (?:private|local)|"
            r"(?:use |in )?private mode|offline only|do not use the cloud|don't use the cloud)\b",
            text.strip().replace("’", "'"),
            re.IGNORECASE,
        )
    )


def complex_request(text):
    return bool(
        re.search(
            r"\b(?:think carefully|reason step by step|use the stronger model|"
            r"analy[sz]e the trade[- ]?offs|compare .{1,80} and (?:explain|recommend|rank))\b",
            text,
            re.IGNORECASE,
        )
    )


@lru_cache(maxsize=1)
def private_model():
    from jarvis.providers.mlx_model import CHAT_MODEL, MlxTalkModel

    return MlxTalkModel(CHAT_MODEL)


class AdaptiveTalk:
    """Per connection. Never cross providers on an ordinary retry or replay tools after failure."""

    def __init__(self, primary):
        self.primary = primary
        self.private = False
        self.strong = None
        self.route = primary.model
        self.advanced = False

    def begin(self, text):
        self.private |= local_only(text)
        self.advanced = complex_request(text) and not self.private

    async def reply(self, messages, tools, on_text):
        if self.private:
            local = private_model()
            self.route = local.model
            await local.check()
            # Keep private inference tool-free, even if a model emits a tool-shaped answer.
            answer = await local.reply(messages, [], on_text)
            if answer.calls:
                raise TalkError("Private answers cannot use tools.")
            return answer
        eligible = self.primary.provider == "openai" and self.primary.model == "gpt-6-luna"
        if not eligible:
            self.route = self.primary.model
            return await self.primary.reply(messages, tools, on_text)
        if self.strong is None:
            from jarvis.providers.openai_talk import talk_model

            self.strong = talk_model("gpt-6.1-terra")
        first, second = (self.strong, self.primary) if self.advanced else (self.primary, self.strong)
        self.route = first.model
        emitted = False

        def stream(text):
            nonlocal emitted
            emitted |= bool(text)
            on_text(text)

        try:
            return await first.reply(messages, tools, stream)
        except TalkError as exc:
            if (
                emitted
                or exc.too_long
                or not any(
                    word in exc.reason.lower()
                    for word in ("broke off", "cannot read", "did not answer in time", "http 500", "http 503")
                )
            ):
                raise
        self.route = second.model
        return await second.reply(messages, tools, on_text)
