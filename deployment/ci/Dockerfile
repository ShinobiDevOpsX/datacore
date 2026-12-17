# DataCore CI runner (14d, D-108): the tools deployment/scripts/test.sh needs, and nothing else.
# Jenkins runs it with the host's Docker socket, the host network (the scripts reach the
# stacks they start on 127.0.0.1) and the workspace mounted at its path on the host, so the
# scripts' bind mounts resolve on the Docker host. See deployment/ci/README.md.
# Root on purpose (Trivy DS-0002 suppressed for this file only, in .trivyignore.yaml): the runner needs the host's
# Docker socket, which is root-equivalent on the host whatever the user, and it writes into
# Jenkins' root-owned workspace. It runs only CI; nothing deployed uses this image (KI-119).
FROM docker:29-cli@sha256:58be15472bcf1c174d3aac1364b098f164c27a27649ab8768cacc0193acae3af
RUN apk add --no-cache bash curl coreutils grep sed git
ENTRYPOINT []
CMD ["bash"]
