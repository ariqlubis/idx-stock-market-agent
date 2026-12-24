# IDX Riset: Indonesian Stock Research Assistant

[![CI](https://github.com/ariqlubis/idx-stock-market-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ariqlubis/idx-stock-market-agent/actions/workflows/ci.yml)

English | [Bahasa Indonesia](README.id.md)

A research dashboard for the Indonesia Stock Exchange, with an AI assistant that answers questions from market data instead of from memory. **Code calculates every figure in the tool results. The model picks the tools and writes the explanation.**

For research only. It is not a broker and does not give investment advice.

**Stack:** Python 3.12, FastAPI, LLM tool calling through an OpenAI-compatible API, pandas, Firestore, Docker, GitHub Actions

## The problem

Ask a language model for a stock's RSI and it may give a confident number that is wrong or months old. Here, the assistant has to call a tool for each figure, and its answers are checked against data where the correct result is known.

## How it works

```mermaid
flowchart LR
    Y[Yahoo Finance] --> D[Price data +<br/>quality checks]
    D --> M[Metrics in code:<br/>returns, SMA, RSI, MACD]
    M --> W[Dashboard]
    M --> T[7 assistant tools]
    P[Company disclosures] --> T
    Q[Question] --> L[LLM]
    L <-- tool calls --> T
    L --> C[Answer checks:<br/>quotes, trade times]
    C --> A[Answer + sources<br/>+ warnings]
```

- **Tools:** live quote, price summary, daily prices, index overview, index screening, stock comparison, and search in company documents.
- **Checks in code after the answer:** a quoted passage must appear word for word in the document, and a live price must come with its trade time and delay. If not, the reader sees a warning.
- **Sources come from the tool results.** The model does not write them.
- **Follow-up questions** carry over earlier questions and stock codes, but not earlier answers, so old figures can't be copied forward.
- **The public version never calls a model.** It serves recorded answers with their date and model name, so it needs no API key and can't run up costs.

## Evaluation

The evaluation runs on **synthetic prices and documents**. The correct answer is computed by code, and a figure the model merely remembers is caught as wrong.

| What was measured (1 December 2026) | Result |
|---|---:|
| Assistant: questions passed, `gemini-3.5-flash-lite`, one run | 25 of 30 |
| Document search: right passage in top 5, same words as the document | 10 of 10 |
| Document search: right passage in top 5, different words | 2 of 10 |

The 30 questions cover tool choice, figures, rankings, refusals (advice, forecasts, missing data) and quotes. Two of the five failures turned out to be mistakes in the checker. The index tools changed after this run and have not been measured again.

The last row is the clearest weakness: search matches words, not meaning. Semantic search is the natural next step.

## Run it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv sync
cp .env.example .env
uv run idx-research-agent web        # http://localhost:8000
```

The assistant needs an API key from [OpenRouter](https://openrouter.ai) in `IDX_AGENT_LLM_API_KEY`. Without one, delete that line from `.env` and the dashboard runs without chat.

```bash
uv run idx-research-agent analyze BBCA
uv run idx-research-agent ask "How has BBCA moved over the last 3 months?"
uv run idx-research-agent eval search       # no API key needed
uv run idx-research-agent eval assistant    # uses API quota
```

To run the public version:

```bash
docker build -t idx-riset .
docker run --rm -p 8000:8000 idx-riset
```

Firestore setup, the Render deployment and performance measurements are in the [Indonesian README](README.id.md).

## Structure

Each layer uses only the ones before it: `data` → `analysis` → `assistant` → `web`.

```text
src/idx_research_agent/
  data/         prices, quotes and index members
  analysis/     metrics, data quality checks, glossary
  assistant/    agent loop, tools, document search, recorded answers
  web/          FastAPI app and pages
  storage/      daily ingest, Parquet cache, Firestore
  evaluation/   questions, synthetic market, runner, report
```

CI runs ruff and mypy, then builds the image and checks that it starts. A scheduled job saves prices to Firestore every weekday.

## Limits

- Prices come from an unofficial Yahoo Finance endpoint, about 10 minutes delayed. Wider use would need a licensed source.
- The model writes the sentences around the figures, and not every sentence is checked. A wrong number or a buy suggestion can still slip through.
- Financial statements are collected but not used by the assistant yet. There are no valuation ratios.
- Index member lists are copied by hand from news reports and expire in 2027.
- Exchange holidays are not modelled.

## License

The code is under the [MIT License](LICENSE). Market data belongs to its providers.
