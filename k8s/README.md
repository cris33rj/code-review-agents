# Kubernetes manifests

These Kustomize manifests come from the project's first, single-node setup (local registry, Traefik Ingress) and are being replaced.

The replacement deploys the GHCR images by digest to a multi-node kubeadm cluster, with:

- explicit provider configuration in a ConfigMap and API keys in a Secret created out of band (never committed)
- startup, liveness and readiness probes, graceful shutdown and zero-downtime rolling updates
- restricted Pod Security settings, tolerations and topology spread
- NodePort exposure, later Helm charts and GitOps delivery

Until then, use `docker compose` (see the main README) to run the application.
