# 🔍 LLM-Powered Intelligent Query–Retrieval System

A FastAPI service built for **HackRx 2025**: it downloads a user-supplied document (PDF, DOCX, or email), chunks and embeds it with Gemini embeddings, stores a FAISS index + chunk metadata in PostgreSQL, and answers questions using Gemini with the most relevant chunks as context.

> **Phase 2 remediation status**
> - **179 tests pass** locally with PostgreSQL enabled (unit + API + real PostgreSQL/FAISS integration tests; external HTTP and Gemini calls are mocked or faked). Without `TEST_DATABASE_URL`, 173 pass and 6 PostgreSQL tests are skipped.
> - **Live Gemini calls, live internet downloads, and the historical Railway deployment were NOT re-verified** (no API key, no live DB, no redeploy in the remediation environment).
> - Security fixes replaced unsafe `pickle` BLOBs, hardened the SSRF-prone downloader, removed a 30-second blocking cooldown, and made auth/config handling safer. See [Security](#-security--privacy-notes).
> - **Action required by the owner:** earlier git history still contains committed credentials. See [Credential history](#-credential-history-owner-action-required).

---

## 🚀 Features (current implementation)

- Downloads **PDF / DOCX / EML** documents from a URL with SSRF protections, redirect validation, size limits, and extension/content-type checks.
- Parses documents (`pdfplumber`, `mammoth`, stdlib `email`) with SHA-256 content caching.
- Splits text into overlapping sentence chunks (pure Python, no network/NLTK downloads).
- Embeds chunks with Gemini (`models/embedding-001` by default) and builds a FAISS `IndexFlatL2`.
- Persists the FAISS index as **FAISS-native bytes** (`faiss.serialize_index`) and chunk metadata as **JSONB** in PostgreSQL (no `pickle`).
- Answers each question using the top chunks (optional CrossEncoder reranking; otherwise FAISS order) and Gemini (`gemini-2.5-flash` by default).
- Requires **Bearer token authentication** (`API_TOKEN` env var) with constant-time comparison.
- Per-token sliding-window rate limit returning **HTTP 429 + `Retry-After`** (no blocking sleeps).

---

## 📦 Tech Stack

| Component | Technology |
|---|---|
| API | FastAPI + Uvicorn |
| Embeddings / LLM | Google Gemini (`google-generativeai`): embedding model `models/embedding-001`, answer model `gemini-2.5-flash` |
| Vector store | FAISS (`faiss-cpu`) |
| Storage | PostgreSQL (`psycopg2-binary`) |
| Parsing | `pdfplumber` (PDF), `mammoth` (DOCX), stdlib `email` (EML) |
| Optional reranker | `sentence-transformers` CrossEncoder (not installed/verified in Phase 2) |

---

## 🗂️ Project Structure

```text
.
├── main.py                    # FastAPI app factory + startup DB init hook
├── api/routes.py              # POST /hackrx/run, request validation, rate limit
├── utils/
│   ├── auth.py                # Bearer auth (hmac.compare_digest)
│   ├── downloader.py          # SSRF-hardened download + size/content checks
│   ├── url_guard.py           # Pure URL/IP validation rules
│   ├── storage_codec.py       # FAISS byte serialization + JSON metadata codec
│   ├── db_utils.py            # PostgreSQL connection, schema, document CRUD
│   ├── file_store.py          # Save/load index + metadata
│   ├── parser.py              # PDF/DOCX/EML parsing + content-hash cache
│   ├── chunker.py             # Sentence chunking with overlap
│   ├── embedder.py            # Gemini embeddings (lazy SDK import)
│   ├── gemini_llm.py          # Gemini answer generation + JSON cleanup
│   ├── searcher.py            # FAISS search, sentinel-safe selection, reranking
│   ├── rate_limit.py          # Sliding-window limiter
│   └── utils.py               # SHA-256 file hash
├── tests/                     # pytest suite (179 tests)
├── requirements.txt           # Runtime + test pins (UTF-8)
├── requirements-dev.txt       # Test-only pins
├── pytest.ini
├── .env.example
├── Procfile
└── .github/workflows/ci.yml
```

---

## 🛠️ Setup

### 1. Clone and create a virtual environment

```bash
git clone https://github.com/Gautamo1/HackRx6.0.git
cd HackRx6.0
python -m venv venv
# Windows: venv\Scripts\activate
source venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

The core pins (FastAPI, Uvicorn, Pydantic, psycopg2-binary, NumPy, faiss-cpu, google-generativeai, requests, pdfplumber, mammoth, pytest, httpx) were installed and tested locally on Python 3.11 / Windows.

`requirements.txt` was previously an unpinned UTF-16LE package list; it is now UTF-8 with pinned direct dependencies. **CrossEncoder reranking is optional**: install `sentence-transformers` separately if you want it (pulls PyTorch; not verified in Phase 2). Without it, search returns FAISS-score order.

### 3. Configure environment variables

Copy `.env.example` to `.env` (gitignored) and fill in real values:

```ini
GEMINI_API_KEY=your_gemini_api_key
API_TOKEN=replace_with_a_long_random_token
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

- `API_TOKEN` is the raw token; clients send `Authorization: Bearer <API_TOKEN>` (do **not** prefix the env value with `Bearer`).
- `DATABASE_URL` takes precedence; otherwise `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` are used.
- Optional settings: `GEMINI_MODEL`, `GEMINI_EMBED_MODEL`, `RATE_LIMIT_MAX_REQUESTS` (default 10), `RATE_LIMIT_WINDOW_SECONDS` (default 60), `MAX_DOWNLOAD_BYTES` (default 25 MiB), `ALLOWED_DOWNLOAD_HOSTS` (comma-separated allowlist), `TMP_DIR`, `PARSER_CACHE_DIR`, `SKIP_DB_INIT=1` (skip startup schema creation for tests/schema-managed deployments).

### 4. Database

On normal startup the app creates the `documents` table if it does not exist (no longer at import time). Set `SKIP_DB_INIT=1` only when the table already exists or for unit tests.

---

## ▶️ Running Locally

```bash
uvicorn main:app --host 127.0.0.1 --port 8000
```

If the database is unreachable at startup, the app fails during startup with the connection error. `GET /` and `HEAD /` are unauthenticated status endpoints; everything under `/hackrx` requires the bearer token.

---

## 🔐 Authentication

All `/hackrx/*` endpoints require a Bearer token matching the server's `API_TOKEN`:

```http
Authorization: Bearer <your_token>
```

- Missing/wrong token → `401` with `WWW-Authenticate: Bearer`.
- Server `API_TOKEN` unset/blank → `503` (fail closed, never unauthenticated).
- Token comparison uses `hmac.compare_digest`.
- **The token is required** (the old README called it "optional" while the code required it at import time).

---

## 🔍 API: `POST /hackrx/run`

Request body:

```json
{
  "documents": "https://example.com/document.pdf",
  "questions": [
    "What is the grace period?",
    "What is the waiting period for PED?"
  ]
}
```

Validation: `documents` must be a non-blank URL ≤ 4096 chars; `questions` must contain 1–50 non-blank strings (entries are trimmed).

Response:

```json
{
  "answers": [
    "The grace period is 30 days.",
    "PED waiting period is 4 years."
  ]
}
```

### Status codes and errors

| Status | When |
|---|---|
| `200` | Answers returned |
| `401` | Missing/invalid bearer token |
| `422` | Invalid request body, blocked/unsafe document URL, download failure, unsupported/HTML/oversized document, empty extracted text, or a legacy pickle-encoded DB row (re-ingest required) |
| `429` | Per-token rate limit exceeded; response includes `Retry-After` seconds |
| `503` | `GEMINI_API_KEY` not configured, or `API_TOKEN` not configured on the server |

### Sample request

```bash
curl -X POST http://127.0.0.1:8000/hackrx/run \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "documents": "https://example.com/sample.pdf",
    "questions": [
      "Does this policy cover maternity?",
      "What is the waiting period for cataract?"
    ]
  }'
```

---

## 🧪 Testing

```bash
pip install -r requirements.txt
python -m pytest
```

Local result (Python 3.11, Windows): **179 passed in ~4 s** with `TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/hackrx_test` pointing at a local PostgreSQL 18 test database (`SKIP_DB_INIT=1` for the scratch schema). Without `TEST_DATABASE_URL`: **173 passed, 6 skipped**. The DB integration tests enforce that the target database name contains a test marker (for example `hackrx_test`) before running.

| Area | Test file(s) | What is covered |
|---|---|---|
| URL validation | `tests/test_url_guard.py` | Public-IP checks (private/loopback/link-local/metadata/CGNAT/IPv4-mapped), scheme/credential/control-char rejection, per-hop resolution, allowlist exact+subdomain |
| Downloader | `tests/test_downloader.py` | Redirect validation on every hop, private redirect blocked, redirect cap, size cap via Content-Length and streaming, HTML rejection, magic-byte validation of PDF/DOCX/EML content (spoofed suffix/Content-Type and fake zips rejected), random temp names, error wrapping (HTTP layer faked, no network) |
| Storage codec | `tests/test_storage_codec.py` | FAISS serialize/deserialize roundtrip, legacy pickle protocols 0–5 mapped to re-ingest ValueError without unpickling, invalid payload handling, JSON metadata roundtrip |
| PostgreSQL + FAISS | `tests/test_db_storage.py` | Real DB roundtrips through `insert_document`, `get_document_by_hash`, `save/load_faiss_index...`, upsert, legacy pickle row rejected without unpickling, guard requires a test-marked disposable DB name (skipped if `TEST_DATABASE_URL` unset) |
| Test DB guard | `tests/test_db_guard.py` | Accepts postgres URLs whose database name has a test marker (`test`/`_test`/`-test`), rejects unmarked/prod-looking names and non-Postgres URLs |
| Auth | `tests/test_auth.py` | 503 when unconfigured, 401 missing/wrong token/scheme, constant-time compare call, env read at request time, normalized bearer fingerprint equivalence for rate-limit keys |
| Rate limit | `tests/test_rate_limit.py` | Sliding window, retry-after math, key isolation, stale bucket sweep, env parsing/fallbacks |
| API routes | `tests/test_routes.py` | Cache-miss index build+save, cache-hit path, error mapping (download/config/legacy/corrupt), 429 with `Retry-After` and no blocking sleep, normalized bearer token limits across header casing/whitespace variants, request validation, app import does not touch DB |
| Search | `tests/test_searcher.py` | FAISS `-1` sentinel/out-of-range indices skipped (regression for negative indexing bug), real FAISS search with `top_k > ntotal`, rerank order/fallback |
| Utilities | `tests/test_utils.py` | Chunker overlap/validation, EML parsing+cache, SHA-256 hash, Gemini JSON cleanup/prompt/answer with fake SDK, embeddings with fake SDK, no hardcoded user paths/pickle in source |

**Not verified in Phase 2:** real Gemini API calls (embedding + answer quality), live Serper/internet downloads, PDF/DOCX parsing on real documents (libraries installed; EML tested), CrossEncoder reranking, Railway deployment, CI run on GitHub (workflow added, not executed on GitHub since nothing was pushed).

CI (`.github/workflows/ci.yml`) runs on Python 3.11 with a PostgreSQL 16 service, installs `requirements.txt`, byte-compiles, and runs pytest.

---

## 🔐 Security & Privacy Notes

### Fixed in Phase 2 / Phase 3 follow-up

1. **Unsafe `pickle` deserialization removed.** Indexes are stored with `faiss.serialize_index` and loaded with `faiss.deserialize_index`; chunk metadata is JSON. Legacy pickle protocols 2–5 are rejected before deserialization by their header, protocols 0–1 fail FAISS parsing, and all malformed/non-FAISS payloads map to a clean `ValueError` ("re-ingest") instead of a 500.
2. **SSRF-hardened downloader.** `utils/downloader.py` + `utils/url_guard.py` enforce:
   - `http`/`https` only, no embedded credentials, no control characters, max URL length 4096;
   - hostname must resolve (every A/AAAA answer) to a globally routable unicast IP; loopback, RFC1918, link-local/metadata `169.254.169.254`, CGNAT, multicast, reserved, unspecified and IPv4-mapped private addresses are blocked;
   - validation is repeated on **every redirect hop** with redirects handled manually (`MAX_REDIRECTS = 5`);
   - optional `ALLOWED_DOWNLOAD_HOSTS` allowlist (exact or subdomain);
   - `MAX_DOWNLOAD_BYTES` cap enforced both from `Content-Length` and while streaming (default 25 MiB);
   - random server-side temp filename (never derived from the URL path), HTML error page rejection, magic-byte content validation (PDF `%PDF-` header, a real DOCX zip containing `word/document.xml`, or RFC 822-style EML headers; URL suffix and `Content-Type` are never trusted alone), and partial files removed on failure;
   - error messages to clients do not include signed URL query strings or internal exception details.
   - **Residual risk:** DNS is resolved immediately before each request, so a hostile resolver could rebind between validation and connect. Use `ALLOWED_DOWNLOAD_HOSTS` and egress filtering where that matters.
3. **No import-time side effects or secrets.** Removing the hardcoded developer-machine `.env` path; env vars are read from the process/.env only. `init_db()` runs in the FastAPI lifespan (not at import). The app imports without `GEMINI_API_KEY`; missing keys produce `503`/configuration errors at use time.
4. **Blocking cooldown removed.** The global 30-second cooldown that slept inside requests (and padded short requests to 30 seconds) is replaced with a per-token in-process sliding-window limiter returning `429` + `Retry-After`. Buckets key on a SHA-256 fingerprint of normalized bearer credentials, so scheme casing/whitespace variants cannot bypass the limit. It is process-local (not shared across multiple workers/instances); use a shared store/reverse-proxy limit for multi-instance deployments.
5. **Constant-time bearer comparison** via `hmac.compare_digest`; missing server token returns `503`.
6. **FAISS sentinel bug fixed.** Search now requires `0 <= idx < len(chunks)`, so FAISS's `-1` result can no longer select the last chunk via Python negative indexing.
7. **Runtime artifacts untracked.** `tmp/policy.pdf` and `cache/*.txt` (downloaded file and parser cache) were removed from git tracking and are gitignored.

### 📌 Credential history (owner action required)

- Commit `3268af5` ("Remove hardcoded credentials") removed secrets from the current tree, but the earlier commit `44a9cc0` and its ancestors still contain them in git history (a Bearer token in old test code and a default database password in old `db_utils.py` code). This document does **not** reproduce those values.
- **Treat those historical credentials as compromised:** rotate/revoke the token and any database password that was ever committed. Never reuse them.
- Before making the repository public (or pushing this branch), purge them from history with `git filter-repo` (or BFG) and force-push only after coordinating with collaborators/forks, or publish a fresh clean repository. Rewriting history cannot revoke already-leaked secrets — rotation is mandatory.
- Also note: the old README's sample `curl` contained a literal-looking token placeholder; it was removed from the current README.

### Other privacy notes

- Document URLs, document text/chunks, and questions are sent to Google Gemini (embeddings + answers) when configured. Do not process confidential documents without approval.
- Retrieved document text is inserted into the LLM prompt; prompt-injection from untrusted documents is not mitigated.
- The database stores document chunks and source URLs in plaintext; protect DB access and backups accordingly.
- No CORS middleware, no upload endpoint, no user accounts, no per-document ACLs. Deploy behind an API gateway/TLS terminator with network restrictions on PostgreSQL.

---

## ⚠️ Limitations

- **In-process rate limiter:** resets on restart and does not coordinate across workers/instances.
- **Document cache keyed by SHA-256 of content:** a document is downloaded before its hash is computed; the same content at a different URL reuses the stored index/source URL (original `source_url` is kept on cache hit).
- **No OCR:** scanned/image-only PDFs yield no text → `422`.
- **No structured citations** in answers: the response is `{"answers": [...]}` per the HackRx format; evidence chunks are not returned to the client.
- **Reranking caps returned context at 3 chunks**; only the first 2 chunks are placed in the prompt (existing behavior).
- **Old pickle-encoded rows** in an existing production database are intentionally unreadable; drop/re-ingest those documents.
- **Deployment:** the original README claimed a Railway deployment; that deployment was not re-verified and is not maintained by this branch. `Procfile` remains as a starting point.
- **ML/API quality** (Gemini model behavior, embedding quality, PDF/DOCX extraction on real files) was not evaluated in Phase 2.
- No license file is present (owner decision).

---

## 🙋 About

- **Name:** Gautam
- **Email:** kumargautam802108@gmail.com
- **GitHub:** [github.com/Gautamo1](https://github.com/Gautamo1)
