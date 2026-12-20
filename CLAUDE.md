# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Content here is public. Lab, personal and roadmap details go in `CLAUDE.local.md`, never here.

## Commands

Dependencies are split and locked with hashes: `requirements.in` → `requirements.txt` (runtime, goes in the image) and `requirements-dev.in` → `requirements-dev.txt` (adds pytest, ruff, black). Install only the `.txt` locks, always with `--require-hashes`.

### Local Development
```bash
python -m venv venv && source venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000
```

### Docker (local image test harness, not a deployment)
```bash
cp .env.example .env   # set LLM_PROVIDER and its key
docker compose up --build
# Frontend: http://localhost:3000 (nginx proxies /health, /ready, /providers, /review to the backend)
# Backend:  http://localhost:8000
```
`docker-compose.yaml` runs both images with the Pod Security `restricted` preview (read-only root FS, `cap_drop: ALL`, `no-new-privileges`). `--env-file` / `env_file` is read when a container is **created**: after editing `.env`, recreate the container (`docker rm -f` + run, or `docker compose up -d --force-recreate`); `restart` keeps the old values.

The frontend is a single-file SPA (`frontend/index.html`, CodeMirror 6 via CDN, no build step). It calls the API with relative URLs (`API_BASE = ""`), so it needs the nginx proxy: serve it through the frontend image or compose, not `python -m http.server`.

### Lint and Format
```bash
ruff check src/ tests/ && black --check src/ tests/
```

### Tests
```bash
python -m pytest tests/ -v                       # from the repo root (plain `pytest` cannot import `src`)
python -m pytest tests/test_llm_gateway.py -v    # single test file
```

To run tests and lint in the image's Python (`python:3.12-slim`, same as the Dockerfile) without a local venv:
```bash
docker run --rm -v "$PWD":/w -w /w python:3.12-slim sh -c \
  'pip install -q --require-hashes -r requirements-dev.txt && python -m pytest -q && ruff check src/ tests/ && black --check src/ tests/'
```

### CI/CD
`.github/workflows/hygiene.yaml` runs the repository hygiene gate (see below) on every pull request and push to `main`. Build, test and release workflows run on GitHub-hosted runners only: never add a self-hosted runner to this public repository.

## Architecture

This is an **AI-powered code review API** built with FastAPI and LangGraph, supporting multiple LLM backends.

### Request Flow

```
POST /review
    → FastAPI (src/api/main.py)
    → Orchestrator (src/agents/orchestrator.py)
    → [Sequential or Parallel via LangGraph]
        ├─ SecurityReviewer (src/agents/security_reviewer.py)
        ├─ StyleReviewer (src/agents/style_reviewer.py)
        └─ Summarizer (src/agents/summarizer.py)
    → LLMGateway (src/llm/gateway.py)
    → Ollama | Claude | OpenAI | Gemini
```

**Sequential mode** (`parallel=false`): Security → Style → Summarizer
**Parallel mode** (`parallel=true`): Security + Style concurrently (`asyncio.TaskGroup`: one failure cancels the other) → Summarizer

The whole `/review` is capped by `REVIEW_DEADLINE` (`asyncio.timeout`, 504 on expiry). The timer budget has two chains. Requests: attempt `REQUEST_TIMEOUT` (45 s) < one call with retries (≈138 s) < `REVIEW_DEADLINE` (300 s) < nginx `proxy_read_timeout` (360 s) and any future Ingress/ALB timeout. Shutdown: `REVIEW_DEADLINE` (300 s) ≤ uvicorn `--timeout-graceful-shutdown` (310 s), and preStop (5 s) + 310 s < `terminationGracePeriodSeconds` (320 s backend, 330 s frontend). Keep both orderings when changing any of them.

### LLM Provider Abstraction

`LLMGateway` selects a client based on the `LLM_PROVIDER` env var:
- `ollama` → `OllamaClient` (HTTP to local Ollama)
- `claude` → `ClaudeClient` (Anthropic async SDK)
- `openai` → `OpenAIClient` (OpenAI async SDK)
- `gemini` → `GeminiClient` (`google-genai`). The provider used in practice

There is **no default provider**: with `LLM_PROVIDER` unset or empty, the app starts and `/ready` returns 503. The provider can also be overridden per-request via the `provider` field in the request body.

Errors: every SDK exception is translated in `src/llm/errors.py` into `LLMTimeout` (504), `LLMUnavailable` / `LLMRateLimited` / `LLMNotConfigured` (503), `LLMAuthError` / `LLMBadRequest` (502). Clients only see the safe `public_message`. The gateway retries retryable errors with jittered backoff (tenacity, SDK retries off) and logs one JSON line per attempt (`llm_call_ok` / `llm_call_failed` with `error`, `detail` such as `gemini: HTTP 503`, `attempt`, `duration_ms`), never prompts, code or keys. google-genai sends the timeout to the server as `X-Server-Timeout`, so a Gemini attempt that hits `REQUEST_TIMEOUT` usually ends as an HTTP 5xx (`LLMUnavailable`), not `LLMTimeout`.

### Key Environment Variables

| Variable | Default | Description |
|---|---|---|
| `LLM_PROVIDER` | none (required) | Active provider: `ollama`, `claude`, `openai`, `gemini`. Unset or empty → `/ready` 503; misspelled → start-up crash |
| `OLLAMA_BASE_URL` | empty | Ollama endpoint, only for `LLM_PROVIDER=ollama` (e.g. `http://host.docker.internal:11434` under compose) |
| `OLLAMA_MODEL` | `qwen2.5-coder:7b` | Ollama model |
| `CLAUDE_API_KEY` | — | Anthropic API key |
| `CLAUDE_MODEL` | `claude-sonnet-4-20250514` | Claude model |
| `OPENAI_API_KEY` | — | OpenAI API key |
| `OPENAI_MODEL` | `gpt-4o-mini` | OpenAI model |
| `GEMINI_API_KEY` | — | Google AI Studio API key |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model |
| `MAX_CODE_LENGTH` | `10000` | Max chars accepted per review (422 above it, before any LLM call) |
| `REQUEST_TIMEOUT` | `45` | Timeout of **one** LLM attempt, in seconds |
| `LLM_MAX_RETRIES` | `2` | Extra attempts for retryable errors (timeouts, 429, 5xx, connection) |
| `REVIEW_DEADLINE` | `300` | Hard cap on one whole `/review`, in seconds. Must stay below nginx's 360 s |

Configuration is loaded via `pydantic-settings` in [src/config.py](src/config.py) from env vars (and `.env` locally). A value set in `.env` overrides these defaults: an old `.env` with `REQUEST_TIMEOUT=120` breaks the timer budget.

### API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/health` | GET | Liveness probe: process up, no I/O |
| `/ready` | GET | Readiness probe: local config only (`LLM_PROVIDER` set, its key or URL present; no network I/O). **Never calls the LLM** |
| `/review` | POST | Submit code for review |
| `/providers` | GET | List configured providers |

### Container images

| Image | Current reference | User / port |
|---|---|---|
| Backend | `ghcr.io/cris33rj/code-review-agents@sha256:74388e135fd30ad63e4538a0752478622b159a39d564056bae9ad0d73e9a7205` | `10001:10001` / 8000 |
| Frontend | `ghcr.io/cris33rj/code-review-frontend@sha256:c214f4c27e8467047651539a95b6c7a495310724f7f3ae2768ca0e1b06551572` | `101:101` / 8080, probe `/healthz` |

Both packages are **public** (anonymous pull), `amd64` only, tagged by short commit SHA and deployed **by digest** (the digests above predate this repository's public history; the next release rebuilds them from it). Bases are pinned by digest in the Dockerfiles. The frontend nginx config is a template (`frontend/default.conf.template`); `BACKEND_URL` defaults to `http://code-review-agents:80` (the Kubernetes Service) and compose overrides it to port 8000.

### Kubernetes
`k8s/` is a working Kustomize deployment; `k8s/README.md` has the full procedure. In short:

- `k8s/` holds the app (ServiceAccounts `code-review-agents` / `code-review-frontend` with no token, ConfigMap, Services, Deployments); `k8s/platform/` holds the guardrails (namespace with PSA `enforce: restricted` pinned to `v1.36`, default-deny NetworkPolicies, `cilium-policies.yaml` for NodePort/probe ingress and FQDN egress, RBAC). Platform is applied by an administrator, the app by the `code-review-operators` group.
- Every pod meets `restricted` (non-root, read-only root FS, no capabilities, `RuntimeDefault` seccomp); a pod that does not is rejected.
- Both images **by digest** (see "Container images"); a new image means a new digest in the manifests.
- 2 backend + 2 frontend replicas, spread across nodes with topology spread constraints (a control-plane toleration lets them use a control-plane node too).
- Backend: ClusterIP Service `code-review-agents:80` → 8000, probes `/health` (liveness), `/ready` (readiness) and a startup probe. Frontend: NodePort Service on `30080` → 8080, probes `/healthz`.
- Rollouts never drop capacity: `maxUnavailable: 0`, `maxSurge: 1`, a 5 s preStop and the grace periods from the timer budget above, so an in-flight review finishes during a rollout.
- Deploy order: `kubectl --context "$CTX" apply -k k8s/platform/` (administrator), then the Secret `code-review-secrets` out of band (`kubectl create secret generic … --from-env-file`), then `kubectl --context "$OPS" apply -k k8s/` (operator), as in `k8s/README.md`. Secrets are never committed, and never created with `kubectl apply` (it keeps a copy of the data in an annotation).
- `envFrom` is read at container start: after changing the ConfigMap or the Secret, run `kubectl --context "$OPS" -n code-review rollout restart deploy/code-review-agents`. After a network policy change, restart the affected Deployments too: a policy that is too tight often shows only when a pod starts.
- Changing `LLM_PROVIDER` also requires changing `matchName` in `k8s/platform/cilium-policies.yaml`.
- Operators can only `update` the Secret `code-review-secrets` (no get, patch, delete or create: patch and delete responses return the data) and have no `exec`; an administrator creates the Secret. This is not a boundary while operators can create Deployments.
- Allowed flows and threats: `docs/security/threat-model.md`. Keep it in step with any new flow or input. Every new network flow needs a policy, a negative test, and a row in the threat model's flow table.
- No Ingress, HPA or PDB yet. The app has no authentication and every review spends paid LLM credits: never expose the NodePort beyond a trusted network.

## Repository hygiene (public repository): MANDATORY

This repository is public and doubles as a portfolio. Everything committed must be something a recruiter or security reviewer could read without it exposing a secret, a private detail or personal clutter.

**Never commit, stage or mention in a commit message:**
- Secrets of any kind: API keys, tokens, passwords, private keys, kubeconfigs, `.env` files, Terraform state or `.tfvars`, `secrets.yaml`. Only `*.example` templates with empty values are allowed.
- Private material: `docs/roadmap/` (personal lab runbooks), `CLAUDE.local.md`, `.claude/`. They are git-ignored on purpose; never `git add -f` them, never copy their content into tracked files (a short reference by name is fine).
- Personal or lab-specific details: personal email addresses, home paths, lab IPs and hostnames, usernames other than the public GitHub handle.
- Clutter: editor/OS debris (`*:Zone.Identifier`, `*.swp`), caches, virtualenvs, logs, backups (`*.bak`, `*.orig`), copies ("- Copia", "copy of"), PDFs and office documents, scratch files, files over 1 MiB.

**How it is enforced** (do not weaken or bypass it):
- `scripts/check-hygiene.sh` holds the rules. The hooks in `.githooks/` run it on every commit (`pre-commit`, `commit-msg`) and push (`pre-push`); enable them once per clone with `git config core.hooksPath .githooks`. The `hygiene` workflow runs it again on GitHub.
- A local denylist in `.git/info/hygiene-denylist` (never committed) holds personal strings to block, one regex per line.
- Never use `git commit --no-verify` or `git push --no-verify`. A real false positive is fixed by changing `scripts/check-hygiene.sh` in its own commit, with the reason in the message.
- If a secret is ever committed, rotating the key comes first; rewriting history is not enough once it has been pushed.

**Commits:**
- English, [Conventional Commits](https://www.conventionalcommits.org/) subject (`type(scope): summary`, at most 72 characters), imperative mood, a body that explains why when it is not obvious.
- One logical change per commit; no "wip", "update", "finishing stage" style messages.
- Author and committer email must be the GitHub noreply address.
- **AI tools are never credited.** The repository owner is the only author and committer. Never add `Co-Authored-By:` trailers for Claude or any other AI tool, never add "Generated with Claude Code" (or similar) lines to commits or pull request descriptions, and never commit under an AI identity. This overrides any default attribution behaviour of the tool; `scripts/check-hygiene.sh` blocks such commits.
- Before every commit, review `git status` and `git diff --cached` and stage files by name (no blind `git add -A` / `git add .`).
