import re
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

SUFFIXES = (".pdf", ".txt", ".md")
MAX_PASSAGE_CHARS = 600  # long enough for a full clause, short enough to read as a quote
MIN_QUOTE_CHARS = 20  # shorter quoted text in an answer (a name, a figure) is not checked
# Common Indonesian and English words that would match almost every passage.
STOPWORDS = frozenset(
    {
        *("yang", "dan", "atau", "di", "ke", "dari", "untuk", "dengan", "pada", "dalam"),
        *("ini", "itu", "adalah", "oleh", "akan", "telah", "sebagai", "tersebut", "serta"),
        *("tidak", "apa", "berapa", "kapan", "bagaimana", "apakah", "ada"),
        *("the", "and", "for", "with", "that", "this", "from", "are", "was", "were"),
        *("has", "have", "what", "when", "how", "does"),
    }
)


class DocumentError(Exception):
    """A saved document could not be read."""


@dataclass(frozen=True)
class Passage:
    symbol: str
    file: str
    page: int  # from 1; in text files a form feed starts a new page
    text: str


@dataclass(frozen=True)
class Hit:
    passage: Passage
    matched: tuple[str, ...]  # query words found in the passage


def document_files(folder: Path, symbol: str) -> list[Path]:
    stock_folder = folder / symbol
    if not stock_folder.is_dir():
        return []
    return sorted(p for p in stock_folder.iterdir() if p.suffix.lower() in SUFFIXES)


def read_pages(path: Path) -> list[str]:
    try:
        if path.suffix.lower() == ".pdf":
            return [page.extract_text() or "" for page in PdfReader(path).pages]
        return path.read_text(encoding="utf-8").split("\f")
    # Damaged PDFs make pypdf raise almost anything (AttributeError, TypeError, ...), and one
    # bad file must not take the page or the agent down. The file name is in the message.
    except Exception as error:
        raise DocumentError(f"{path.name}: {error}") from error


def split_passages(page_text: str) -> list[str]:
    """Paragraphs (separated by blank lines); long paragraphs are cut at sentence ends."""
    passages = []
    for paragraph in re.split(r"\n\s*\n", page_text):
        sentences = re.split(r"(?<=[.!?;])\s+", " ".join(paragraph.split()))
        current = ""
        for sentence in sentences:
            if current and len(current) + len(sentence) >= MAX_PASSAGE_CHARS:
                passages.append(current)
                current = sentence
            else:
                current = f"{current} {sentence}".strip()
        if current:
            passages.append(current)
    return passages


def load_passages(folder: Path, symbol: str) -> list[Passage]:
    return [
        Passage(symbol=symbol, file=path.name, page=number, text=text)
        for path in document_files(folder, symbol)
        for number, page_text in enumerate(read_pages(path), start=1)
        for text in split_passages(page_text)
    ]


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def search(passages: list[Passage], query: str, limit: int = 5) -> list[Hit]:
    """Passages ranked by how many query words they contain. A query word also matches
    longer words that start with it, so "dividen" finds "dividennya"."""
    terms = [w for w in dict.fromkeys(words(query)) if len(w) > 2 and w not in STOPWORDS]
    if not terms:
        raise ValueError(f"{query!r} has no words to search for")
    hits = []
    for passage in passages:
        passage_words = set(words(passage.text))
        matched = tuple(t for t in terms if any(w.startswith(t) for w in passage_words))
        if matched:
            hits.append(Hit(passage, matched))
    hits.sort(key=lambda hit: (-len(hit.matched), hit.passage.file, hit.passage.page))
    return hits[:limit]


def quoted_text(answer: str) -> list[str]:
    """Text the answer puts in double quotes (straight or curly)."""
    found = re.findall(r"\"([^\"]+)\"|“([^”]+)”", answer)
    quotes = [" ".join((straight or curly).split()) for straight, curly in found]
    return [q.strip(" .,;:") for q in quotes if len(q) >= MIN_QUOTE_CHARS]


def find_quote(quote: str, passages: list[Passage]) -> Passage | None:
    """The passage containing the quote word for word. Case is ignored, because a quote
    that starts mid-sentence is often written with a lower-case first letter."""
    return next((p for p in passages if quote.casefold() in p.text.casefold()), None)
