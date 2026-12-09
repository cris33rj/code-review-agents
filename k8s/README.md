# Kubernetes manifests

Plain manifests applied with Kustomize. They deploy the GHCR images **by digest** into the
`code-review` namespace: the API (2 replicas, ClusterIP Service `code-review-agents:80`) and the
nginx frontend (2 replicas, NodePort Service on port `30080`).

The pods meet Pod Security `restricted` (non-root, read-only root filesystem, no capabilities,
`RuntimeDefault` seccomp), the namespace warns on violations, and rollouts never drop below the
desired replica count (`maxUnavailable: 0`, long grace periods for in-flight reviews).

## Prerequisites

- A cluster reachable with kubectl, and the name of its context in `CTX`.
- Permission to create a namespace, Secrets, Deployments and Services in it.
- An API key for the provider set in `configmap.yaml` (`LLM_PROVIDER`, OpenAI by default).

## Deploy

```bash
CTX=your-context-name
kubectl --context "$CTX" apply -f k8s/namespace.yaml

# The API key goes from .env straight to the API server: not on screen, not in shell history,
# not in a process argument. Requires Bash. Check first that the key line exists and is not empty.
if [ "$(grep -cE '^OPENAI_API_KEY=.+' .env)" = 1 ]; then
  kubectl --context "$CTX" -n code-review create secret generic code-review-secrets \
    --from-env-file=<(grep -E '^OPENAI_API_KEY=.+' .env)
else
  echo "STOP: .env needs exactly one non-empty OPENAI_API_KEY line"
fi
kubectl --context "$CTX" -n code-review describe secret code-review-secrets   # a non-zero byte count

kubectl --context "$CTX" apply -k k8s/
kubectl --context "$CTX" -n code-review rollout status deploy/code-review-agents
kubectl --context "$CTX" -n code-review rollout status deploy/code-review-frontend
```

The frontend then answers on port `30080` of every node. Without direct access to the nodes,
use `kubectl --context "$CTX" -n code-review port-forward svc/code-review-frontend 13000:80` and
open `http://127.0.0.1:13000`.

The app has no authentication and every review spends paid LLM credits: do not expose the
NodePort beyond a network you trust.

## Operate

- Configuration (`configmap.yaml`) and the Secret are read at container start. After changing
  either, run `kubectl --context "$CTX" -n code-review rollout restart deploy/code-review-agents`.
- To rotate the key, recreate the Secret without `kubectl apply` (which would keep a copy of it
  in an annotation), then restart the rollout:
  `kubectl ... create secret generic code-review-secrets --from-env-file=<(...) --dry-run=client -o yaml | kubectl ... replace -f -`.
- `kubectl --context "$CTX" delete -k k8s/` removes the namespace and everything in it, Secret included.
