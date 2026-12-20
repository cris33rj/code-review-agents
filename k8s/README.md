# Kubernetes manifests

Plain manifests applied with Kustomize, in two parts with different owners:

| Directory | Contents | Applied by |
|---|---|---|
| [`platform/`](platform/) | The `code-review` namespace with Pod Security `restricted` enforced, default-deny network policies with the allowed flows, and the operator and viewer RBAC roles | A cluster administrator |
| `.` (this directory) | ServiceAccounts, ConfigMap, Services and Deployments of the API and the nginx frontend, images pinned by digest | An operator (group `code-review-operators`) |

The app's deployer cannot change the namespace, its network policies or RBAC: those are the
guardrails it runs inside. Allowed flows and the reasoning are in
[`docs/security/threat-model.md`](../docs/security/threat-model.md).

## Requirements

- A cluster reachable with kubectl, and the name of its context in `CTX` (administrator) and
  `OPS` (operator; the same context works if you are both).
- The Cilium CNI for `platform/cilium-policies.yaml`: NodePort and probe ingress by entity,
  and API egress restricted to the LLM provider's domain. On another CNI, remove that file
  from `platform/kustomization.yaml` and replace those three rules with what your CNI offers;
  without them, the frontend is unreachable and the API cannot reach the provider.
- An API key for the provider set in `configmap.yaml` (`LLM_PROVIDER`, OpenAI by default).
  Changing the provider also means changing `matchName` in `platform/cilium-policies.yaml`.

## Deploy

```bash
CTX=admin-context-name; OPS=operator-context-name

# 1. Platform (administrator)
kubectl --context "$CTX" apply -k k8s/platform/

# 2. The API key (administrator, once): from .env straight to the API server, never on screen or in history
if [ "$(grep -cE '^OPENAI_API_KEY=.+' .env)" = 1 ]; then
  kubectl --context "$CTX" -n code-review create secret generic code-review-secrets \
    --from-env-file=<(grep -E '^OPENAI_API_KEY=.+' .env)
else
  echo "STOP: .env needs exactly one non-empty OPENAI_API_KEY line"
fi

# 3. App (operator)
kubectl --context "$OPS" apply -k k8s/
kubectl --context "$OPS" -n code-review rollout status deploy/code-review-agents
kubectl --context "$OPS" -n code-review rollout status deploy/code-review-frontend
```

The frontend then answers on port `30080` of every node. Without direct access to the nodes,
use `kubectl --context "$OPS" -n code-review port-forward svc/code-review-frontend 13000:80` and
open `http://127.0.0.1:13000`.

The app has no authentication and every review spends paid LLM credits: do not expose the
NodePort beyond a network you trust.

## Operate

- Configuration and the Secret are read at container start: after changing either, run
  `kubectl --context "$OPS" -n code-review rollout restart deploy/code-review-agents`.
- Operators can update the Secret `code-review-secrets` but not read, patch, delete or create it.
  Rotate the key with
  `kubectl ... create secret generic code-review-secrets --from-env-file=<(...) --dry-run=client -o yaml | kubectl ... replace -f -`,
  then restart the rollout. `/ready` only shows that a key is present: confirm with a real review,
  from new pods only, before revoking the old key.
- After any change to the network policies, restart the affected Deployments: a policy that is
  too tight often shows only when a pod starts.
- FQDN egress allows the addresses DNS returns for the provider's domain, not the name itself; the
  node entities allow any traffic from a node. See the threat model for what that leaves open.
- `kubectl delete -k k8s/` removes the app and keeps the namespace and the Secret.
  `kubectl delete -k k8s/platform/` removes the namespace and everything in it.

The cluster this runs on also encrypts Secrets at rest and writes an API audit log; both are
API server settings, outside these manifests.
