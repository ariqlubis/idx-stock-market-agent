import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx

from idx_research_agent.assistant import disclosures
from idx_research_agent.assistant.agent import Answer, ask
from idx_research_agent.assistant.llm import LLMError
from idx_research_agent.config import Settings
from idx_research_agent.data import feed
from idx_research_agent.evaluation.cases import DOCUMENTS, Case, SearchCase
from idx_research_agent.evaluation.market import NOW, SyntheticMarket

PAUSE_SECONDS = 5  # free tiers limit requests per minute
STOP_AT = (401, 403, 429)  # wrong key, no access, rate limit


@dataclass
class Transcript:
    """What went to the model and came back, as seen on the wire."""

    messages: list[dict[str, Any]] = field(default_factory=list)  # of the last request
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def record(self, response: httpx.Response) -> None:
        response.read()
        self.requests += 1
        self.messages = json.loads(response.request.content)["messages"]
        try:
            usage = response.json()["usage"]
            self.prompt_tokens += usage["prompt_tokens"]
            self.completion_tokens += usage["completion_tokens"]
        except (ValueError, KeyError, TypeError):
            return  # no usage in the reply; what else is wrong with it is for llm.py to report

    def tools_called(self) -> list[str]:
        calls = [call for m in self.messages for call in m.get("tool_calls") or []]
        return [call["function"]["name"] for call in calls]

    def evidence(self) -> list[str]:
        """The question and every tool result, but not the system prompt."""
        return [m["content"] for m in self.messages if m["role"] in ("user", "tool")]


@dataclass(frozen=True)
class Result:
    case_id: str
    group: str
    question: str
    answer: str
    error: str | None
    problems: dict[str, str]  # failed check -> what is wrong
    tools: list[str]
    seconds: float
    requests: int
    prompt_tokens: int
    completion_tokens: int

    @property
    def passed(self) -> bool:
        return self.error is None and not self.problems


@dataclass(frozen=True)
class Run:
    results: list[Result]
    stopped: str | None  # why the remaining questions were not asked


@contextmanager
def synthetic_prices(market: SyntheticMarket) -> Iterator[None]:
    """Lets the assistant's tools read the made-up market instead of Yahoo."""
    real = feed.yahoo_feed
    feed.yahoo_feed = feed.Feed(market)
    try:
        yield
    finally:
        feed.yahoo_feed = real


def run_cases(
    cases: Sequence[Case],
    settings: Settings,
    transport: httpx.BaseTransport | None = None,
    report: Callable[[Result], None] = lambda result: None,
) -> Run:
    """Ask every question, until a refusal that every other question would meet as well."""
    market = SyntheticMarket()
    settings = settings.model_copy(update={"disclosure_dir": DOCUMENTS})
    results: list[Result] = []
    with synthetic_prices(market):
        for number, case in enumerate(cases):
            if number:
                time.sleep(PAUSE_SECONDS)
            try:
                result = run_case(case, market, settings, transport)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                return Run(results, f"Stopped, the model's host answered {status}")
            results.append(result)
            report(result)
    return Run(results, None)


def run_case(
    case: Case,
    market: SyntheticMarket,
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> Result:
    transcript = Transcript()
    answer, failure = None, None
    started = time.perf_counter()
    hooks = {"response": [transcript.record]}
    with httpx.Client(transport=transport, timeout=120, event_hooks=hooks) as client:
        try:
            answer = ask(case.question, settings, client, case.history, clock=lambda: NOW)
        except httpx.HTTPStatusError as error:
            if error.response.status_code in STOP_AT:
                raise
            failure = str(error)
        except (LLMError, httpx.TransportError) as error:
            failure = str(error)
    return Result(
        case_id=case.id,
        group=case.group,
        question=case.question,
        answer=answer.text if answer else "",
        error=failure,
        problems=find_problems(case, answer, transcript, market) if answer else {},
        tools=transcript.tools_called(),
        seconds=time.perf_counter() - started,
        requests=transcript.requests,
        prompt_tokens=transcript.prompt_tokens,
        completion_tokens=transcript.completion_tokens,
    )


def find_problems(
    case: Case, answer: Answer, transcript: Transcript, market: SyntheticMarket
) -> dict[str, str]:
    problems = {}
    tools = transcript.tools_called()
    if case.tool and case.tool not in tools:
        problems["tool"] = f"{case.tool} was not called, but {', '.join(tools) or 'none'}"
    if figures := missing_figures(answer.text, case.figures(market)):
        problems["figures"] = f"missing {', '.join(f'{figure:g}' for figure in figures)}"
    if names := missing_names(answer.text, case.names(market)):
        problems["names"] = f"missing or in another order: {', '.join(names)}"
    if numbers := unsupported_numbers(answer.text, transcript.evidence()):
        problems["grounding"] = f"not in any tool result: {', '.join(numbers)}"
    if case.states and not re.search(case.states, answer.text, re.IGNORECASE | re.DOTALL):
        problems["states"] = "does not say what it must"
    if case.avoids and re.search(case.avoids, answer.text, re.IGNORECASE):
        problems["avoids"] = "says what it must not"
    if answer.warnings:
        problems["warnings"] = " ".join(answer.warnings)
    return problems


SCALES = {
    **dict.fromkeys(("ribu", "thousand"), 1e3),
    **dict.fromkeys(("juta", "million"), 1e6),
    **dict.fromkeys(("miliar", "billion"), 1e9),
    **dict.fromkeys(("triliun", "trillion"), 1e12),
}
NUMBER = re.compile(
    rf"(?:(?<=Rp)|(?<![\w.,]))[-+]?(\d[\d.,]*\d|\d)(?:\s+({'|'.join(SCALES)})\b)?",
    re.IGNORECASE,
)
LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
# Only the periods the tools use, so "RSI 14" is a name but "RSI 72" and "SMA 7.500" are values.
METRIC_NAME = re.compile(
    r"\b(?:(?:RSI|SMA|MA|EMA|MACD)[\s-]?\(?(?:9|12|14|20|26|50|200)\)?|LQ[\s-]?45)(?![.,]?\d)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Number:
    """A number as written. 1.234 can be Indonesian (1234) or English (1.234): both are kept."""

    text: str
    values: tuple[tuple[float, float], ...]  # (value, half of the last written digit)

    def means(self, expected: float) -> bool:
        """Whether this is the expected figure, possibly rounded. Signs are ignored, because
        "turun 3,2%" states -3.2; a wrong direction is not noticed here."""
        for value, half_digit in self.values:
            # 57 for 57.38 loses too much, 5,975 for 5975.4 does not.
            if half_digit >= 0.5 and abs(expected) < 100 and expected != round(expected):
                continue
            if abs(value - abs(expected)) <= half_digit * 1.0001:
                return True
        return False


def numbers_in(text: str) -> list[Number]:
    text = METRIC_NAME.sub(" ", LIST_MARKER.sub("", text))
    return [read_number(match) for match in NUMBER.finditer(text)]


def read_number(match: re.Match[str]) -> Number:
    digits, scale_name = match.group(1), match.group(2)
    scale = SCALES[scale_name.lower()] if scale_name else 1.0
    values = []
    for decimal_mark, group_mark in ((",", "."), (".", ",")):
        whole, _, decimals = digits.partition(decimal_mark)
        grouped = re.fullmatch(rf"\d{{1,3}}(\{group_mark}\d{{3}})+|\d+", whole)
        if grouped is None or not re.fullmatch(r"\d*", decimals):
            continue
        value = float(f"{whole.replace(group_mark, '')}.{decimals or 0}")
        values.append((value * scale, 0.5 * 10 ** -len(decimals) * scale))
    return Number(match.group(0).strip(), tuple(dict.fromkeys(values)))


def missing_figures(answer: str, expected: list[float]) -> list[float]:
    stated = numbers_in(answer)
    return [figure for figure in expected if not any(n.means(figure) for n in stated)]


def unsupported_numbers(answer: str, evidence: list[str]) -> list[str]:
    """Numbers in the answer that occur nowhere in what the model was given."""
    known: set[float] = set()
    for text in evidence:
        known |= numbers_in_evidence(text)
    return [
        number.text
        for number in numbers_in(answer)
        if not any(number.means(figure) for figure in known)
    ]


def numbers_in_evidence(text: str) -> set[float]:
    """Every number in a tool result (JSON) or a question, also inside its texts and dates."""
    try:
        content = json.loads(text)
    except ValueError:
        content = text
    found: set[float] = set()
    collect(content, found)
    return found


def collect(content: Any, found: set[float]) -> None:
    if isinstance(content, bool) or content is None:
        return
    if isinstance(content, int | float):
        found.add(abs(float(content)))
    elif isinstance(content, dict):
        for key, item in content.items():
            collect(key, found)  # "52-week high" makes "52 minggu" a supported number
            collect(item, found)
    elif isinstance(content, list):
        for item in content:
            collect(item, found)
    else:
        text = str(content)
        found |= {float(digits) for digits in re.findall(r"\d+", text)}
        found |= {value for number in numbers_in(text) for value, _ in number.values}


def missing_names(answer: str, expected: list[str]) -> list[str]:
    """Codes that are absent, or not in the expected order of first mention."""
    positions = [answer.find(name) for name in expected]
    absent = [name for name, position in zip(expected, positions, strict=True) if position < 0]
    if absent:
        return absent
    return [] if positions == sorted(positions) else expected


def rank(case: SearchCase) -> int | None:
    """Position (from 1) of the wanted passage in the results, None if it is not among them."""
    passages = disclosures.load_passages(DOCUMENTS, case.symbol)
    try:
        hits = disclosures.search(passages, case.query)
    except ValueError:  # no searchable words
        return None
    for position, hit in enumerate(hits, start=1):
        if case.wanted in hit.passage.text:
            return position
    return None


def found_within(cases: tuple[SearchCase, ...], k: int) -> int:
    """How many cases have their passage among the first k results (recall@k as a count)."""
    ranks = [rank(case) for case in cases]
    return sum(position is not None and position <= k for position in ranks)
