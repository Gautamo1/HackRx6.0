# HackRx6.0 - LLM-Powered Document Q&A API

A FastAPI service built for **HackRx 2025** that ingests a document from a public URL, retrieves the passages relevant to a set of questions, and asks Gemini to answer from those passages. It accepts **PDF, DOCX and EML** files, builds a FAISS index over Gemini embeddings, and caches the serialized index and chunk metadata in PostgreSQL.

> **Verification snapshot**
> - **179 tests pass** locally on Python 3.11.9 with PostgreSQL 18: API, unit, and real PostgreSQL/FAISS integration tests. External HTTP and Gemini calls are mocked. Without `TEST_DATABASE_URL`, **173 pass and 6 PostgreSQL tests are skipped**.
> - The GitHub Actions workflow passed on `main` with a PostgreSQL 16 service container.
> - Live Gemini calls, real remote document downloads, PDF/DOCX extraction on real-world files, the optional CrossEncoder reranker, and a public deployment were **not** re-verified for this snapshot. See [Limitations](#limitations).

## How it works

```text
Client
  |  POST /hackrx/run  (Bearer token, document URL, 1-50 questions)
  v
FastAPI  -->  authentication  -->  per-token rate limit
  |
  v
URL guard + downloader  -->  temporary file  -->  SHA-256 content hash
  |
  v
PostgreSQL lookup by hash
  |-- cache hit: load FAISS index + chunk metadata
  |-- cache miss: parse PDF/DOCX/EML -> sentence chunks -> Gemini embeddings
  |               -> FAISS IndexFlatL2 -> save index bytes + JSONB metadata
  v
For each question (concurrently)
  question -> Gemini query embedding -> FAISS top-5 search
           -> optional CrossEncoder rerank (top 3)
           -> first 2 chunks inserted into the prompt -> Gemini answer
  v
{"answers": ["..."]}
```

- **Indexing** happens once per distinct file content. The cache key is the SHA-256 hash of the downloaded bytes, not the URL.
- **Retrieval** is exact L2 nearest-neighbour search in a FAISS `IndexFlatL2`. Invalid FAISS indices are discarded before chunks are selected.
- **Generation** uses Gemini with the two highest-ranked chunks as context. The prompt asks for a short answer (at most 20 words) using only that context.

## Features

- Downloads **PDF / DOCX / EML** documents from a URL with SSRF protections, per-hop redirect validation, size limits, and content-based type checks.
- Extracts text with `pdfplumber` (PDF), `mammoth` (DOCX), and the standard library `email` package (EML), with a parsed-text cache keyed by SHA-256.
- Splits text into sentence-aware chunks of roughly 250 words with a one-sentence overlap.
- Embeds chunks concurrently with Gemini (`models/embedding-001` by default) and builds a FAISS `IndexFlatL2`.
- Persists indexes as FAISS-native bytes and chunk metadata as JSONB in PostgreSQL; `pickle` is never used for stored data.
- Answers 1-50 questions per request with Gemini (`gemini-2.5-flash` by default).
- Requires a Bearer token and applies a per-token sliding-window rate limit returning HTTP 429 with `Retry-After`.

## Tech stack

| Component | Technology |
|---|---|
| API | FastAPI, Uvicorn, Pydantic |
| Embeddings and LLM | `google-generativeai`: `models/embedding-001`, `gemini-2.5-flash` (both configurable) |
| Vector search | FAISS (`faiss-cpu`), `IndexFlatL2` |
| Persistence | PostgreSQL via `psycopg2-binary` (index `BYTEA`, metadata `JSONB`) |
| Parsing | `pdfplumber`, `mammoth`, standard-library `email` |
| Optional reranker | `sentence-transformers` CrossEncoder (`cross-encoder/ms-marco-MiniLM-L-6-v2`), not installed by default |
| Tests and CI | pytest, httpx, GitHub Actions with PostgreSQL 16 |

## Project structure

```text
.
|-- main.py                    # App factory, lifespan DB init, GET/HEAD /, local entry point
|-- api/routes.py              # POST /hackrx/run, request schema, cache/index/answer flow
|-- utils/
|   |-- auth.py                # Bearer verification + normalized token fingerprint
|   |-- rate_limit.py          # In-process sliding-window limiter
|   |-- downloader.py          # Safe download, redirects, size limit, magic-byte checks
|   |-- url_guard.py           # URL and public-IP validation rules
|   |-- parser.py              # PDF/DOCX/EML extraction + parsed-text cache
|   |-- chunker.py             # Sentence-aware overlapping chunking
|   |-- embedder.py            # Gemini embeddings (concurrent)
|   |-- searcher.py            # FAISS search, result selection, optional reranking
|   |-- gemini_llm.py          # Prompt construction + Gemini answer generation
|   |-- storage_codec.py       # FAISS byte serialization + JSON metadata codec
|   |-- db_utils.py            # Connection, schema creation, document lookup
|   |-- file_store.py          # Upsert and load index + metadata
|   `-- utils.py               # SHA-256 file hash
|-- tests/                     # pytest suite (10 files)
|-- .env.example               # Configuration template (no real values)
|-- .github/workflows/ci.yml   # Compile check + pytest with PostgreSQL 16
|-- requirements.txt           # Pinned runtime and test dependencies
|-- requirements-dev.txt       # Test-only pins (also present in requirements.txt)
|-- Procfile                   # Process definition for platforms that use one
|-- LICENSE                    # MIT
`-- README.md
```

## Setup

Requirements: **Python 3.11+** and **PostgreSQL**. The test suite is verified on Python 3.11 with PostgreSQL 18 locally and PostgreSQL 16 in CI.

```bash
git clone https://github.com/Gautamo1/HackRx6.0.git
cd HackRx6.0

python -m venv venv
# Windows:
venv\Scripts\activate
# macOS / Linux:
source venv/bin/activate

pip install -r requirements.txt
```

`requirements.txt` contains the pinned runtime dependencies and the test tools (`pytest`, `httpx`). `requirements-dev.txt` lists only the test pins for workflows that install runtime and test dependencies separately.

Copy `.env.example` to `.env` and fill in real values:

```bash
cp .env.example .env
```

```ini
GEMINI_API_KEY=your_gemini_api_key
API_TOKEN=replace_with_a_long_random_token
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

The `documents` table is created during application startup when it does not already exist. Skip that step with `SKIP_DB_INIT=1` only if the table is managed elsewhere or a test does not need it.

Run the API:

```bash
uvicorn main:app --host 127.0.0.1 --port 8000
```

`GET /` returns a JSON status message and `HEAD /` returns `200`; both are unauthenticated. The main endpoint is `POST /hackrx/run`. `python main.py` starts Uvicorn on `HOST` (default `0.0.0.0`) and `PORT` (default `8080`); the `Procfile` uses `${PORT}`.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | none | Required at use time for embeddings and answer generation. Missing key returns `503`. |
| `API_TOKEN` | none | Required shared Bearer token. Missing/blank value returns `503`; clients send `Authorization: Bearer <API_TOKEN>`. |
| `DATABASE_URL` | none | PostgreSQL connection string. Takes precedence over the `DB_*` variables. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` | `localhost`, `5432`, none, none, none | Component connection settings used when `DATABASE_URL` is not set. |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Answer model name. |
| `GEMINI_EMBED_MODEL` | `models/embedding-001` | Embedding model name. |
| `RATE_LIMIT_MAX_REQUESTS` | `10` | Allowed requests per token per window. Read when the app imports. |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window length in seconds. Read when the app imports. |
| `MAX_DOWNLOAD_BYTES` | `26214400` (25 MiB) | Maximum document size, checked from `Content-Length` and while streaming. |
| `ALLOWED_DOWNLOAD_HOSTS` | unset | Optional comma-separated host allowlist (exact host or subdomain). |
| `TMP_DIR` | `tmp` | Directory for downloaded documents. |
| `PARSER_CACHE_DIR` | `cache` | Directory for SHA-256-keyed extracted text caches. |
| `SKIP_DB_INIT` | unset | `1`, `true`, or `yes` skips table creation in the startup lifespan. |
| `HOST`, `PORT` | `0.0.0.0`, `8080` | Bind settings used only by `python main.py`. |

Configuration is read from the process environment or a local `.env` file. No credentials are hardcoded in the repository.

## Database schema

```sql
CREATE TABLE IF NOT EXISTS documents (
    doc_hash TEXT PRIMARY KEY,
    source_url TEXT,
    faiss_index BYTEA,
    metadata JSONB,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

- `doc_hash` is the SHA-256 of the downloaded file bytes.
- `faiss_index` is produced by `faiss.serialize_index` and read by `faiss.deserialize_index`.
- `metadata` is a JSON array of extracted text chunks in the same order as the vectors in the FAISS index.
- On a cache miss, the route saves the new index and chunks by calling `save_faiss_index_and_metadata_to_db`, which upserts the row (`ON CONFLICT (doc_hash) DO UPDATE`). A cache hit returns from PostgreSQL without saving, so the previously stored `source_url` remains even if the document is requested from a new URL. (The lower-level `insert_document` helper uses `ON CONFLICT DO NOTHING` and is not the route used for ingestion.)

## API

### `POST /hackrx/run`

Requires `Authorization: Bearer <API_TOKEN>`.

```json
{
  "documents": "https://example.com/policy.pdf",
  "questions": [
    "What is the grace period?",
    "What is the waiting period for a pre-existing condition?"
  ]
}
```

- `documents` is a non-blank URL of at most 4096 characters (trimmed).
- `questions` is a list of 1-50 non-blank strings (trimmed).
- One document is processed per request.

Response:

```json
{
  "answers": [
    "The grace period is 30 days.",
    "The waiting period is 4 years."
  ]
}
```

### Status codes

| Status | When |
|---|---|
| `200` | Answers returned. |
| `401` | Missing, malformed, or incorrect Bearer token; includes `WWW-Authenticate: Bearer`. |
| `422` | Invalid request body, blocked or unsafe URL, download failure, unsupported/oversized/HTML document, no extractable text, or a legacy/corrupt stored index that must be re-ingested. |
| `429` | Per-token rate limit exceeded; includes `Retry-After` in seconds. |
| `503` | `API_TOKEN` or `GEMINI_API_KEY` is not configured on the server. |

### Example request

```bash
curl -X POST http://127.0.0.1:8000/hackrx/run \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "documents": "https://example.com/policy.pdf",
    "questions": [
      "What is the grace period?",
      "What is the waiting period for a pre-existing condition?"
    ]
  }'
```

## Authentication and request validation

- Every `/hackrx/run` request passes through `verify_token`. `API_TOKEN` is read from the environment at request time.
- If `API_TOKEN` is unset or blank, requests fail closed with `503`.
- Missing or wrong credentials return `401`; comparison uses `hmac.compare_digest`.
- There are no user accounts, roles, sessions, or per-document permissions. One shared token protects the endpoint.
- Pydantic validates and trims the request. URL safety is re-checked independently by the downloader before any network request.

## Security and privacy notes

### Download and URL safety

`utils/url_guard.py` and `utils/downloader.py` enforce:

- `http` and `https` only, no embedded credentials, no control characters, valid port, and URL length at most 4096.
- Every resolved IPv4/IPv6 address must be globally routable. Loopback, RFC1918, link-local/cloud metadata, CGNAT, multicast, reserved, unspecified, and IPv4-mapped private addresses are rejected.
- Redirects are followed manually, up to 5 hops, and the URL rules are applied again on every hop.
- Optional host allowlisting via `ALLOWED_DOWNLOAD_HOSTS` (exact host or subdomain).
- A 25 MiB default size cap, checked against `Content-Length` and while streaming.
- Random server-side temporary filenames, not names derived from the URL.
- HTML rejection and magic-byte sniffing: a `%PDF-` header, a readable DOCX ZIP containing `word/document.xml`, or RFC 822-style email headers. A suffix or `Content-Type` alone is not trusted.
- User-facing errors do not include signed URL query strings or internal exception details.

**Residual risk:** DNS is resolved immediately before each request, so a hostile resolver could rebind between validation and the actual connection. Use `ALLOWED_DOWNLOAD_HOSTS` and network-level egress filtering where that matters.

### Stored data

- FAISS indexes use `faiss.serialize_index` / `faiss.deserialize_index`; chunk metadata uses JSON. Legacy pickle-formatted payloads are detected and rejected rather than unpickled.
- Document URLs, extracted chunks, and indexes are stored in PostgreSQL in plaintext. Protect database access and backups. There is no delete or cache-invalidation endpoint.

### Rate limiting and authentication

- The limiter is a per-token sliding window (default 10 requests per 60 seconds). Buckets are keyed by a SHA-256 fingerprint of the normalized Bearer credential, so case or whitespace variants of the same token share a bucket.
- Excess requests are rejected immediately with `429` and `Retry-After`; no request sleeps for a cooldown.
- The limiter is process-local: it resets on restart and is not shared between workers or instances.

### Data sent to third parties

- When configured, document chunks and questions are sent to Google Gemini for embeddings and answer generation. Do not process confidential material without approval.
- Retrieved text is inserted into the LLM prompt. Prompt injection from untrusted documents is **not** mitigated.
- There is no CORS middleware, file-upload endpoint, user account system, or per-document access control.

## Testing

```bash
# Unit + API tests (PostgreSQL integration tests are skipped)
python -m pytest

# Full suite with a disposable, test-marked PostgreSQL database
# PowerShell:
$env:TEST_DATABASE_URL = "postgresql://postgres@127.0.0.1:5432/hackrx_test"
$env:SKIP_DB_INIT = "1"
python -m pytest
```

The integration tests refuse to run unless the database name contains a test marker such as `test`, `_test`, or `-test`. Point `TEST_DATABASE_URL` only at a disposable database.

Local result on 26 December 2026 (Python 3.11.9, PostgreSQL 18):

| Run | Result |
|---|---|
| With `TEST_DATABASE_URL` | **179 passed**, 1 third-party deprecation warning, in 6.83 s |
| Without `TEST_DATABASE_URL` | **173 passed, 6 skipped**, 1 third-party deprecation warning, in 3.00 s |

| Area | Test file | Coverage |
|---|---|---|
| URL validation | `tests/test_url_guard.py` | Private/loopback/link-local/metadata/CGNAT/IPv4-mapped blocking, scheme/credential/control-character rejection, allowlist matching |
| Downloader | `tests/test_downloader.py` | Per-hop redirect checks, redirect cap, size caps, HTML rejection, magic-byte checks, random temp names, faked HTTP layer |
| Storage codec | `tests/test_storage_codec.py` | FAISS round-trip, legacy pickle rejection without unpickling, corrupt payloads, JSON metadata |
| PostgreSQL + FAISS | `tests/test_db_storage.py` | Real database round-trips for index/metadata save and load, upsert, legacy payload rejection, test-database guard |
| Test database guard | `tests/test_db_guard.py` | Accepts test-marked database names; rejects unmarked names and non-PostgreSQL URLs |
| Authentication | `tests/test_auth.py` | `503` when unconfigured, `401` paths, constant-time comparison, request-time key reads, token fingerprinting |
| Rate limiting | `tests/test_rate_limit.py` | Sliding window, retry-after calculation, key isolation, stale bucket cleanup, environment parsing |
| API routes | `tests/test_routes.py` | Cache-miss and cache-hit paths, error mapping, `429` with `Retry-After`, request validation, import without database side effects |
| Search | `tests/test_searcher.py` | Invalid FAISS indices skipped, top-k larger than index, optional rerank order and fallback |
| Utilities and Gemini | `tests/test_utils.py` | Chunking, EML parsing/cache, hashing, JSON cleanup, prompt/answer helpers and embeddings with a fake SDK |

CI (`.github/workflows/ci.yml`) runs on Python 3.11 with a PostgreSQL 16 service, installs `requirements.txt`, byte-compiles `main.py`, `api`, `utils`, and `tests`, and runs `python -m pytest`. The workflow passed on `main` on 24 December 2026.

**Not verified by this snapshot:** live Gemini embedding/answer quality, real remote downloads, PDF/DOCX extraction on real-world files, optional CrossEncoder reranking, and any deployed instance. Tests mock the network and the Gemini SDK.

## Limitations

- **In-process rate limiter:** resets on restart and does not coordinate across workers or instances.
- **Download before cache lookup:** the document is always downloaded before its hash is known. On a cache hit, the stored index is reused and the original `source_url` remains in the database even if the new URL differs.
- **No OCR:** scanned or image-only PDFs yield no text and return `422`.
- **No structured citations:** the response is only `{"answers": [...]}`; supporting chunks are not returned to the client.
- **Retrieval tuning:** FAISS returns the top 5 candidates, optional reranking caps the result at 3 chunks, and only the first 2 are placed in the prompt. Query and document text both use the Gemini `retrieval_document` task type, and no retrieval-quality benchmark is included.
- **Partial error handling:** database failures and non-configuration Gemini errors are not mapped to user-facing status codes; they surface as server errors.
- **Local files accumulate:** downloaded documents in `tmp/` and parsed-text caches in `cache/` are not cleaned automatically.
- **Legacy rows are unreadable:** documents stored with the old pickle encoding must be deleted and re-ingested.
- **Optional reranker not covered:** CrossEncoder is an optional dependency, is not installed by default, and is not exercised against a real model.
- **No maintained deployment:** the repository contains a `Procfile`, but no live URL is claimed or maintained here.
- **Model quality not evaluated:** default model names are current code defaults, not a guarantee of availability or answer quality.

## License

MIT. See [LICENSE](LICENSE).

## Author

**Gautam Kumar**

- Portfolio: [gautamo1.github.io](https://gautamo1.github.io)
- GitHub: [github.com/Gautamo1](https://github.com/Gautamo1)
- LinkedIn: [linkedin.com/in/dev-gautamkumar](https://linkedin.com/in/dev-gautamkumar)
- Email: [kumargautam802108@gmail.com](mailto:kumargautam802108@gmail.com)
