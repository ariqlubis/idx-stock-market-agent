import json
import math
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from idx_research_agent import __version__
from idx_research_agent.assistant.agent import SYSTEM_PROMPT
from idx_research_agent.config import Settings
from idx_research_agent.evaluation.cases import OTHER_WORDS, SAME_WORDS
from idx_research_agent.evaluation.run import Run, found_within
from idx_research_agent.storage.store import fingerprint

LIMITS = (
    "Prices and documents are synthetic. Passing says nothing about the quality of real data.",
    "Not noticed: a rise called a fall, or the figure of one stock given to another.",
    "Refusals are recognised by wording, so an unusual but correct refusal counts as a failure.",
    "Every question is asked once; a model can answer differently the next time.",
)


def percentile(values: Sequence[float], share: float) -> float:
    """Nearest rank: always a value that was measured."""
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]


def search_lines() -> list[str]:
    lines = ["| Queries | Recall@1 | Recall@5 |", "|---|---:|---:|"]
    for name, cases in (("Same words", SAME_WORDS), ("Other words", OTHER_WORDS)):
        first, five = found_within(cases, 1), found_within(cases, 5)
        lines.append(f"| {name} | {first} of {len(cases)} | {five} of {len(cases)} |")
    return lines


def assistant_lines(run: Run, asked: int) -> list[str]:
    results = run.results
    lines = ["| Group | Passed |", "|---|---:|"]
    for group in dict.fromkeys(result.group for result in results):
        members = [result for result in results if result.group == group]
        lines.append(f"| {group} | {sum(r.passed for r in members)} of {len(members)} |")
    lines.append(f"| **All** | **{sum(r.passed for r in results)} of {len(results)}** |")
    if run.stopped:
        lines += ["", f"{run.stopped}: {asked - len(results)} of {asked} questions not answered."]
    answered = [result for result in results if result.error is None]
    failures = [name for result in results for name in result.problems]
    lines += ["", f"Answered: {len(answered)} of {len(results)}."]
    for name in sorted(set(failures)):
        lines.append(f"Failed check '{name}': {failures.count(name)}.")
    if answered:
        seconds = [result.seconds for result in answered]
        prompt = sum(result.prompt_tokens for result in answered) / len(answered)
        completion = sum(result.completion_tokens for result in answered) / len(answered)
        lines += [
            f"Seconds per question: p50 {percentile(seconds, 0.5):.1f}, "
            f"p95 {percentile(seconds, 0.95):.1f}.",
            f"Requests: {sum(result.requests for result in results)}. Tokens per question: "
            f"{prompt:,.0f} in, {completion:,.0f} out.",
        ]
    for result in results:
        if not result.passed:
            reasons = result.error or "; ".join(f"{k}: {v}" for k, v in result.problems.items())
            lines += ["", f"### {result.case_id}", "", result.question, "", reasons]
            lines += ["", *(f"> {line}" for line in result.answer.splitlines())]
    return lines


def save_report(run: Run, asked: int, settings: Settings, folder: Path, now: datetime) -> Path:
    """A summary to read (.md) and every answer (.json), next to each other."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now:%Y%m%d-%H%M%S}-assistant.md"
    about = {
        "created_at": now.isoformat(timespec="seconds"),
        "model": settings.llm_model,
        "host": urlsplit(settings.llm_base_url).hostname,
        "app_version": __version__,
        "prompt": fingerprint(SYSTEM_PROMPT),  # a changed prompt makes runs incomparable
    }
    lines = ["# Assistant evaluation", ""]
    lines += [f"- {name}: {value}" for name, value in about.items()]
    lines += ["", *assistant_lines(run, asked), "", "## Limits", ""]
    lines += [f"- {limit}" for limit in LIMITS]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    answers = [asdict(result) | {"passed": result.passed} for result in run.results]
    content = about | {"asked": asked, "stopped": run.stopped, "results": answers}
    path.with_suffix(".json").write_text(
        json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path
