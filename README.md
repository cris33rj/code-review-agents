# Code Review Agents

AI-powered code review API: specialized agents, orchestrated with LangGraph, review a code snippet for security issues and style, then a summarizer consolidates the findings.

## Features

- **Multi-agent review**: security reviewer, style reviewer and summarizer
- **Pluggable LLM backend**: Gemini, Claude, OpenAI or a local Ollama model, selected by configuration or per request
- **Sequential or parallel** execution of the reviewers (`asyncio.TaskGroup`)
- **Production-minded API**: provider-neutral error mapping, per-attempt timeouts, jittered retries, a hard review deadline, JSON logs with request IDs, liveness and readiness probes
- **Hardened containers**: non-root numeric users, read-only root filesystem, base images pinned by digest, unprivileged nginx frontend

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      API Request                            │
│                    POST /review                             │
└─────────────────────────┬───────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────┐
│                    Orchestrator                             │
│                   (LangGraph)                               │
└─────────────────────────┬───────────────────────────────────┘
                          │
            ┌─────────────┴─────────────┐
            │                           │
            ▼                           ▼
┌───────────────────┐       ┌───────────────────┐
│ Security Reviewer │       │  Style Reviewer   │
│  (vulnerabilities)│       │ (best practices)  │
└─────────┬─────────┘       └─────────┬─────────┘
          │                           │
          └─────────────┬─────────────┘
                        │
                        ▼
          ┌───────────────────────────┐
          │       Summarizer          │
          │  (consolidate findings)   │
          └─────────────┬─────────────┘
                        │
                        ▼
          LLM gateway: Gemini | Claude | OpenAI | Ollama
```

- **Sequential mode** (`parallel=false`): security → style → summarizer.
- **Parallel mode** (`parallel=true`): security and style run concurrently in an `asyncio.TaskGroup` (one failure cancels the other), then the summarizer.
- **LLM gateway**: picks the client from `LLM_PROVIDER` or from the request's `provider` field, retries retryable errors with jittered backoff and logs one JSON line per attempt (never prompts, code or keys). There is no default provider: when none is configured the app starts and `/ready` returns 503 instead of calling a provider by mistake.

### Timeout budget

The timeouts are chained so that each layer gives up before the one outside it, and the client always gets a controlled error instead of a dropped connection:

```
Requests:  one attempt (45 s) < one call with retries (≈138 s)
           < whole review (300 s) < nginx proxy_read_timeout (360 s)
Shutdown:  whole review (300 s) ≤ uvicorn graceful shutdown (310 s)
           < preStop (5 s) + 310 s < terminationGracePeriodSeconds (320 s)
```

A rolling update therefore lets in-flight reviews finish before a pod stops.

## Quick start

Prerequisites: Docker with Compose, and an API key for one provider (for example a free Google AI Studio key for Gemini).

```bash
git clone https://github.com/cris33rj/code-review-agents.git
cd code-review-agents

cp .env.example .env        # set LLM_PROVIDER and that provider's API key
docker compose up --build

# Frontend: http://localhost:3000
# API:      http://localhost:8000
curl http://localhost:8000/ready
```

### Review a snippet

```bash
curl -X POST http://localhost:8000/review \
  -H "Content-Type: application/json" \
  -d '{
    "code": "def login(user, pwd):\n    query = f\"SELECT * FROM users WHERE user='\''{user}'\'' AND pwd='\''{pwd}'\''\"\n    return db.execute(query)",
    "language": "python"
  }'
```

## API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Liveness: the process is up (no I/O) |
| `/ready` | GET | Readiness: a provider is configured and its key or URL is present (local checks only, never calls the LLM) |
| `/review` | POST | Review a code snippet |
| `/providers` | GET | List the providers and whether each is configured |

Errors are provider-neutral: every SDK exception is translated into a domain error, and clients only see a safe message.

| Error | HTTP | When |
|-------|------|------|
| `LLMTimeout` | 504 | An attempt or the whole review ran out of time |
| `LLMUnavailable`, `LLMRateLimited`, `LLMNotConfigured` | 503 | Provider down, rate limit hit, or provider not configured |
| `LLMAuthError`, `LLMBadRequest` | 502 | Invalid key, or the provider rejected the request |

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `LLM_PROVIDER` | none (required) | `gemini`, `claude`, `openai` or `ollama`. Unset: the app starts and `/ready` returns 503 |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | — / `gemini-2.5-flash` | Google AI Studio |
| `CLAUDE_API_KEY` / `CLAUDE_MODEL` | — / `claude-sonnet-4-20250514` | Anthropic |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | — / `gpt-4o-mini` | OpenAI |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | empty / `qwen2.5-coder:7b` | Local Ollama, e.g. `http://host.docker.internal:11434` under Compose |
| `MAX_CODE_LENGTH` | `10000` | Max characters per review (422 above it) |
| `REQUEST_TIMEOUT` | `45` | Timeout of one LLM attempt, in seconds |
| `LLM_MAX_RETRIES` | `2` | Extra attempts for retryable errors |
| `REVIEW_DEADLINE` | `300` | Hard cap on one whole review, in seconds |

## Container images

Images are published to GitHub Container Registry, tagged by commit SHA and deployed by digest:

- `ghcr.io/cris33rj/code-review-agents` (API, UID 10001, port 8000)
- `ghcr.io/cris33rj/code-review-frontend` (nginx-unprivileged, UID 101, port 8080)

## Kubernetes

The project is being taken step by step from a local kubeadm cluster to Amazon EKS, adding one production practice per stage (deployment and networking, hardening, Helm, CI/CD, supply chain security, GitOps, observability, LLMOps, IaC). The manifests in [`k8s/`](k8s/) deploy both images by digest with probes, graceful shutdown and topology spread; the namespace enforces Pod Security `restricted`, traffic is default-deny with the API's egress limited to the LLM provider's domain, each workload has its own identity with no API token, and operators work through a least-privilege role. See [`k8s/README.md`](k8s/README.md) and the [threat model](docs/security/threat-model.md).

## Repository layout

```
├── src/
│   ├── api/main.py            FastAPI endpoints and the review deadline
│   ├── agents/                LangGraph orchestrator and the three agents
│   ├── llm/gateway.py         clients for the four providers, retries
│   ├── llm/errors.py          SDK exceptions → domain errors
│   └── config.py              settings via pydantic-settings
├── frontend/                  single-file SPA (CodeMirror 6) + nginx-unprivileged
├── k8s/                       Kustomize manifests for the app (images by digest)
│   └── platform/              namespace, network policies, RBAC (applied by an administrator)
├── docs/security/             threat model and allowed data flows
├── tests/                     pytest suite (no real LLM calls)
├── scripts/check-hygiene.sh   repository hygiene rules
├── .githooks/                 pre-commit, commit-msg and pre-push hooks
├── Dockerfile, docker-compose.yaml
└── requirements*.in / *.txt   dependencies locked with hashes
```

## Development

```bash
python -m venv venv && source venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
git config core.hooksPath .githooks      # enable the repository hygiene hooks

python -m pytest tests/ -v               # run from the repo root
ruff check src/ tests/ && black --check src/ tests/
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000
```

Dependencies are split into runtime (`requirements.in`) and development (`requirements-dev.in`) and locked with hashes in the matching `.txt` files.

Commits follow [Conventional Commits](https://www.conventionalcommits.org/). The hooks in `.githooks/` and the `hygiene` workflow run [`scripts/check-hygiene.sh`](scripts/check-hygiene.sh), which blocks secrets, private files and clutter.

## License

[MIT](LICENSE)
