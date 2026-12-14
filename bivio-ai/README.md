# bivio-ai

Python service for Bivio's AI features. Part 1 is the **hybrid candidate-matching engine**: it ranks the talent pool for every open job and explains each score. It also includes the shared AI gateway the later features will use. Part 2 is **résumé parsing → profile autofill**; see [Résumé parsing](#résumé-parsing-part-2).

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

Node/Prisma owns the schema and migrations (`bivio-backend/prisma/migrations/*_ai_matching_engine`). This service uses plain SQL and writes only to `match_scores`, `ai_embeddings`, `ai_jobs`, `ai_usage` and the parse columns of `resumes`.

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
python -m app.cli parse-resume <id>     # parse one résumé now
python -m app.cli parse-resumes [--all] # parse résumés never parsed (or all of them)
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

## Résumé parsing (Part 2)

Parsing uses no LLM. It runs on PyMuPDF and rules, so it is free, deterministic and fast (about 1 s per résumé, plus process start-up).

```
candidate uploads PDF ─► Node checks %PDF- magic + 5 MB, stores it, emits ResumeUploaded
                         ─► ai_jobs PARSE_RESUME ─► worker:
   1. read the file: RESUME_UPLOAD_DIR only (basename, no path traversal) or
      RESUME_URL_PREFIXES allowlist (no redirects, size cap); anything else is refused
   2. extract in a child process with a timeout (a hostile PDF can't hang the worker):
      line boxes, two-column gutter detection, table rows kept as cells
   3. sections from a heading dictionary; rules for dates, work, education
      (including GPA/year tables), certifications, languages, links, headline
   4. skills: only catalogue skills (+ aliases such as k8s, Postgres); short
      ambiguous words like "Go" count only inside the skills section
   5. resumes.parsed_text (the matcher reads it) + parsed_data (a draft) → SCORE_CANDIDATE
candidate reviews the draft ─► POST /candidates/me/resumes/:id/apply
   only ticked items are added; duplicates of what's already in the profile are skipped
```

Nothing is written to the profile without the candidate's review. Status is shown per résumé: `PENDING → PARSING → DONE | NO_TEXT` (scanned PDF; there's no OCR) `| FAILED`.

Settings: `RESUME_UPLOAD_DIR` (for local dev: `../bivio-backend/uploads`), `RESUME_URL_PREFIXES`, `RESUME_MAX_BYTES`, `RESUME_PARSE_TIMEOUT_SECONDS`.

### Evaluation

```bash
python -m evals.resume.run_resume_eval --gate   # 6 fictional résumés × 6 layouts; exits 1 below the minimums
```

Layouts: classic, two-column sidebar, pipe-separated, dates on their own line, an academic table, and "Label:" headings. Current result: every field is 1.00 and years-of-experience error is 0.0. The documents are synthetic, so this is a regression gate, not a quality claim. Before trusting accuracy numbers, add real, anonymised résumés (with consent) to `golden_resumes.json`.

Known limits: no OCR for scanned PDFs; DOCX isn't accepted; skills outside the catalogue are shown to the candidate but can't be saved; PyMuPDF is AGPL-licensed. Check that licence fits how Bivio is distributed, or swap the extractor for pdfplumber/pypdfium2 behind `extract.py`.
