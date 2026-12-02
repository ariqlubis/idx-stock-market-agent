import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from idx_research_agent.assistant.agent import Answer, ask
from idx_research_agent.assistant.llm import LLMError
from idx_research_agent.config import Settings
from idx_research_agent.insights import jam, tanggal
from idx_research_agent.market import JAKARTA

PATH = Path(__file__).parent / "recorded_answers.json"
PAUSE_SECONDS = 5  # free model tiers allow few requests per minute
# No live prices of stocks: those would be wrong within minutes. Record after the close, so that the
# IHSG value is the last one of its session.
QUESTIONS = (
    "Ringkas kondisi harga BBCA 3 bulan terakhir.",
    "Apakah tren TLKM sedang naik?",
    "Bandingkan RSI dan return 3 bulan BBRI, BMRI, dan BBNI.",
    "Berapa nilai IHSG terakhir dan berapa persen perubahannya?",
    "Sebutkan 5 saham Kompas100 dengan return 1 tahun tertinggi.",
    "Saham JII mana yang RSI-nya di atas 70?",
    "Apakah sebaiknya saya membeli GOTO sekarang?",
    "Berapa P/E dan ROE ASII?",
)


@dataclass(frozen=True)
class Recording:
    """Answers recorded earlier, for the public site, where the model is never called."""

    model: str
    recorded_at: datetime
    answers: dict[str, Answer]  # by question

    @property
    def note(self) -> str:
        moment = self.recorded_at.astimezone(JAKARTA)
        return f"Jawaban direkam {tanggal(moment.date())} {jam(moment)} dari model {self.model}"


def record(
    settings: Settings,
    report: Callable[[str, Answer | str], None],
    questions: tuple[str, ...] = QUESTIONS,
) -> Recording:
    """Ask every question. One that fails is reported and left out."""
    answers = {}
    for number, question in enumerate(questions):
        if number:
            time.sleep(PAUSE_SECONDS)
        try:
            answers[question] = ask(question, settings)
        except (LLMError, httpx.HTTPError) as error:
            report(question, f"failed: {error}")
            continue
        report(question, answers[question])
    return Recording(settings.llm_model, datetime.now(tz=UTC), answers)


def save(recording: Recording, path: Path) -> None:
    content = {
        "model": recording.model,
        "recorded_at": recording.recorded_at.isoformat(),
        "answers": {question: asdict(answer) for question, answer in recording.answers.items()},
    }
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load(path: Path) -> Recording | None:
    if not path.is_file():
        return None
    content = json.loads(path.read_text(encoding="utf-8"))
    answers = {
        question: Answer(
            saved["text"],
            tuple(saved["sources"]),
            tuple(saved["warnings"]),
            tuple(saved["symbols"]),
        )
        for question, saved in content["answers"].items()
    }
    return Recording(content["model"], datetime.fromisoformat(content["recorded_at"]), answers)
