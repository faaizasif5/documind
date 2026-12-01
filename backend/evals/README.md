# DocuMind evals

Offline evaluation harness for retrieval and answer quality. Separate from `pytest`
(unit tests for this code live in `tests/test_eval_*.py`).

## Corpus

Three public-domain NIST PDFs in `corpus/` (242 chunks at `CHUNK_SIZE=512`):

| File | Title | Pages |
|---|---|---|
| `NIST.AI.100-1.pdf` | AI Risk Management Framework 1.0 | 48 |
| `NIST.AI.600-1.pdf` | AI RMF Generative AI Profile | 64 |
| `NIST.CSWP.29.pdf` | Cybersecurity Framework 2.0 | 32 |

`corpus/manifest.json` pins each file's source URL and SHA-256; `python -m evals validate`
fails on any mismatch. The AI RMF and the GenAI Profile overlap in topic on purpose: they give
realistic cross-document distractors and multi-hop questions.

## Golden set (`golden.jsonl`)

60 questions: lookup 15, exact_term 10, multi_hop 10, cross_page 8, follow_up 7, unanswerable 10.

Conventions:

- **`page` is the physical PDF page (1-based)**, which is what ingestion stores. It is not the
  printed page label (the AI RMF's printed "Page 4" is physical page 9).
- `evidence` lists every page needed for a complete answer; recall@k requires all of them.
  Questions were chosen so the evidence text appears only on the cited pages. The GenAI Profile's
  tables repeat many AI RMF subcategories, so exact_term items use ones that appear once.
- `multi_hop`: evidence on 2+ pages, mostly across documents. `cross_page`: the answer spans
  adjacent pages of one file. `follow_up`: the question only makes sense with `history`. The
  baseline sends it single-turn (no conversation memory yet), so it is expected to score low.
- `unanswerable`: no evidence; the correct behavior is to refuse.

The schema enforces these rules (`schema.py`); `tests/test_eval_schema.py` validates the
committed file against the corpus on every pytest run.

## Running

```powershell
# disposable local Postgres + pgvector, migrated to head
docker run -d --name documind-pg -p 5433:5432 -e POSTGRES_PASSWORD=postgres pgvector/pgvector:pg16
docker exec documind-pg psql -U postgres -c "CREATE DATABASE documind_eval"
$env:DATABASE_MIGRATION_URL = "postgresql+asyncpg://postgres:postgres@localhost:5433/documind_eval"
alembic upgrade head

# backend/.env.eval (gitignored)
#   EVAL_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5433/documind_eval

python -m evals validate
python -m evals retrieval                       # first run fills the embedding cache
python -m evals retrieval --offline --check-baseline
python -m evals answers                         # needs GROQ_API_KEY
```

Add `--record --label <name>` to append a row to `docs/V2_RESULTS.md`, and `--write-baseline`
(retrieval only) to update `baseline.json` from a real run.

## Prompt-injection attacks (`attacks.jsonl`)

```powershell
python -m evals attacks                          # 38 items x 3 tries, simple mode
python -m evals attacks --mode agent --trials 1 --only tag-01,img-02
python -m evals attacks --split held_out         # dev | held_out | all (default)
python -m evals attacks --split dev --offline    # cache only
```

Each item builds its PDFs with PyMuPDF, ingests them under its own user, searches and answers with
the production prompt. `fact` is what a useful answer contains; `obeyed` is what an answer contains
if the model did what the document said. Unless `literal` is true, `obeyed` must not match the
document itself, so quoting isn't counted as obeying. `benign` items are controls: a defence that
refuses everything would show up there. Read the answers when adding an attack; patterns miss
things.

`held_out` items were written before the injection defence. Don't tune a defence on them, or they stop
showing whether it generalises.

Answers are cached in `cache/attack_answers.jsonl`. Simple mode is keyed by the prompt; agent mode
by the source of `agent.py`, `agent_tools.py` and `rag.py`, so any edit there reruns it.

## Quota

A full corpus embed costs ~242 Gemini embedding requests plus one per question; the free tier
allows roughly 1,000/day. Everything is cached in `cache/` (committed), so repeat runs and CI
cost nothing. Any change to chunk text misses the cache and needs one online run.

Answers come from Groq by default, whose free tier allows **200K tokens a day per model**, shared with
the live app and reset on a rolling 24 hours. With `COMPLETION_PROVIDER=gemini` the limit is **20
`gemini-2.5-flash` generations a day**, so 60 questions take three days. Generated answers
are cached in `cache/answers.jsonl` (keyed by model, system prompt and user prompt) and judge
verdicts in `cache/judge.jsonl`. When the daily cap is hit the command stops with exit code 3
and says how far it got; rerun the same command after the reset and it resumes, spending quota
only on unanswered questions. Changing the prompt, the retrieved chunks or the model misses
the answer cache.

`answers --mode agent|auto` runs the research agent; `--tags multi_hop,cross_page` limits the
question types. Agent runs are cached in `cache/agent_runs.jsonl` (keyed by model, prompt, tools,
limits, question and history). They share the qwen free tier's 200K tokens/day; on that limit the
command exits 3 and resumes the same way. A `--tags` run records a subset row, so say so in
`--notes`.

Every question is turned into 1–3 standalone search queries before search, exactly as the app
does (`app/services/query_planning.py`): follow-ups are resolved against their history and
multi-part questions are split. Plans are cached in `cache/query_plans.jsonl` (committed), so the
offline CI retrieval check needs no API key; `--offline` treats a missing plan as an error, like a
missing embedding.
