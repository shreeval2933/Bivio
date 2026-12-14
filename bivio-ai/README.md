# bivio-ai

Python service for Bivio's AI features. Part 1 is the **hybrid candidate-matching engine**: it ranks the talent pool for every open job and explains each score. It also includes the shared AI gateway the later features will use.

```
bivio-backend (Node)                              bivio-ai (Python, this service)
  JobPublished / job edited ──┐                    worker: claims ai_jobs rows (SKIP LOCKED)
  candidate profile edited ───┼─► ai_jobs row ───►   1. build text (no name/contact/college)
  POST /match-scores/compute ─┘   (debounced)         2. embed, only if the text changed (pgvector)
                                                      3. hard filters (mandatory skills, job type...)
  GET /jobs/:id/candidates ◄── match_scores ◄────     4. factor scores × recruiter weights
  GET /jobs/:id/my-match                              5. optional LLM re-rank of the top N (±10 cap)
                                                      6. atomic swap of the job's current scores
```

Node/Prisma owns the schema and migrations (`bivio-backend/prisma/migrations/*_ai_matching_engine`). This service uses plain SQL and writes only to `match_scores`, `ai_embeddings`, `ai_jobs` and `ai_usage`.

## Setup

```bash
cd bivio-ai
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env          # then set DATABASE_URL (same as bivio-backend) and AI_INTERNAL_KEY
```

The first run downloads the embedding model (BAAI/bge-small-en-v1.5, about 70 MB, runs locally on CPU).

## Run

```bash
uvicorn app.main:app --port 8000        # API + queue worker (WORKER_ENABLED=true)
python -m app.cli score-all             # score every OPEN job now
python -m app.cli preview <job_id>      # dry run: ranking + explanations, nothing written
python -m app.cli rollback hybrid-v1    # make an older model_version current again
```

Internal endpoints need the `X-Internal-Key` header: `POST /internal/match/jobs/{id}`, `POST /internal/match/candidates/{id}`, `GET /internal/match/jobs/{id}/preview`. `GET /health` is open.

### Turning on the LLM re-ranker (optional; free with Gemini or Groq)

Pick a provider in `.env`:

| `LLM_PROVIDER` | Key | Default model |
|---|---|---|
| `gemini` | `LLM_API_KEY` from Google AI Studio (free tier) | `gemini-2.5-flash` |
| `groq` | `LLM_API_KEY` from console.groq.com (free tier) | `llama-3.3-70b-versatile` |
| `xai` | `LLM_API_KEY` from console.x.ai | `grok-3-mini` |
| `anthropic` | `ant auth login` or `ANTHROPIC_API_KEY` | `claude-opus-5-5` |
| `openai_compatible` | `LLM_API_KEY` + `LLM_BASE_URL` + `LLM_MODEL` | — |

Gemini, Groq and xAI go through one OpenAI-compatible adapter (`app/ai/providers.py`); set `LLM_MODEL` to override the default. Free tiers allow few requests per minute, so keep `LLM_MAX_CONCURRENCY` at 1–2 and `RERANK_TOP_N` around 10. Personal details are redacted before any call, but free tiers may use prompts to improve the provider's models. Only the top `RERANK_TOP_N` candidates per job are sent. Results are cached, and every call is logged with tokens and estimated cost in `ai_usage`. Admins can switch the feature off with no deploy by adding the platform setting `AI_MATCH_EXPLAIN_ENABLED = false`. With `LLM_PROVIDER=none`, every candidate still gets a rule-based explanation.

## Scoring

| Stage | What | Why |
|---|---|---|
| Hard filters | open to this job type, all mandatory skills (listed **or** shown in work history), not far below minimum experience | the recruiter's must-haves are never overridden by a model |
| Factors (0–100) | full-time: skill, experience, education, domain (embeddings), practical fit · freelance: skill, portfolio, rate fit, track record (Bayesian, so newcomers aren't scored 0), availability | each factor is explainable and unit-tested |
| Weighted total | the recruiter's `ai_weightages`, normalised to 100 | recruiter control, deterministic |
| LLM re-rank | top N only, structured JSON, adjustment capped at ±10, PII redacted, applicant text treated as data | nuance and readable reasons, with bounded cost and influence |

Skills a candidate lists but never shows in their work history get less credit. This came from the eval: it caught a keyword-stuffed profile ranking too high.

## Evaluation

```bash
python -m pytest                             # unit tests
python -m evals.run_golden --min-ndcg 0.95   # hand-labelled golden set; exits 1 below threshold (CI gate)
python -m evals.replay                       # real recruiter decisions vs. each model_version
```

Golden set results (15 candidates × 3 jobs, including two adversarial cases):

| Variant | NDCG@10 |
|---|---|
| hybrid (bge-small embeddings) | 0.993 |
| hybrid without semantic factor | 0.981 |
| skills-only (keyword matcher) | 0.944 |

The golden set is small and synthetic, so treat it as a regression gate, not a quality claim. Grow it with real, anonymised, recruiter-labelled pairs. `evals.replay` uses real hires, offers, interviews, rejections and proposal outcomes as labels. Its known bias: recruiters only judged candidates they were shown.
