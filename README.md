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

Errors are provider-neutral: timeouts return 504, unavailable or rate-limited providers 503, provider auth or request errors 502.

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

The project is being taken step by step from a local kubeadm cluster to Amazon EKS, adding one production practice per stage (deployment and networking, hardening, Helm, CI/CD, supply chain security, GitOps, observability, LLMOps, IaC). The manifests in [`k8s/`](k8s/) deploy both images by digest with probes, graceful shutdown, topology spread and restricted Pod Security settings; see [`k8s/README.md`](k8s/README.md).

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
