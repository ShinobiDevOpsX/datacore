# DataCore CI/CD (Phase 14d, D-108, D-112)

| Piece | What it does |
|---|---|
| `Jenkinsfile` (repo root) | Multibranch build: checks every branch and pull request; a passing build of `main` pushes `<prefix>{backend,frontend,backup}:sha-<commit>` (never overwritten) |
| `Jenkinsfile.deploy` (repo root) | Deploy job: by hand, one approval, deploys a `sha-` version to the DataCore host |
| `deployment/scripts/ci.sh` | `test`: every check (`scripts/test.sh`, scans included) with ports and names that fit a shared host. `images <tag>`: builds the release images |
| `deployment/ci/Dockerfile` | CI runner: Docker CLI with Compose and Buildx, bash, curl, git |
| `deployment/scripts/deploy.sh` | Runs on the DataCore host: backup, pull, digest check, `up --wait`, rollback only when the schema did not change |

The settings a fork changes (registry, image prefix, credential IDs, approvers, host
folder) are in a marked block at the top of each Jenkinsfile. Today they point at
`ghcr.io/shinobidevopsx/datacore-`.

## How the build runs the checks

The build runs `ci.sh test` in the runner container with the host's Docker socket, the host
network (the scripts reach the stacks they start on 127.0.0.1) and the workspace mounted at its
path on the host. When Jenkins itself runs in a container, the build finds where its home is on
the host (`docker inspect` of its own container) so the scripts' bind mounts resolve there.
That is the access a Jenkins with Docker already has; nothing new is exposed.

Ports used on the Jenkins host while a build runs (127.0.0.1 only): 38000, 38025, 38080 (dev
stack), 38443, 38081 (production smoke), 35000 (throwaway registry). Smoke subnets:
10.231.241.0/28 and 10.231.241.16/28. Override with the variables at the top of `ci.sh`.

## Run it locally first

```bash
docker build -t datacore-ci-runner:local deployment/ci
```

```bash
docker run --rm --network host -u "$(id -u):$(id -g)" --group-add "$(stat -c %g /var/run/docker.sock)" -e HOME=/tmp -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD":"$PWD" -v "$(dirname "$PWD")":"$(dirname "$PWD")" -w "$PWD" datacore-ci-runner:local deployment/scripts/ci.sh test
```

Release checks (security, load, ZAP; about 15 minutes): `deployment/scripts/release-check.sh`.

## One-time setup

1. **Repository:** create the private repository (today `ShinobiDevOpsX/datacore`) and push
   this code.
2. **Registry:** GHCR needs no setup beyond a token. Create a GitHub token with
   `write:packages` (and `read:packages`) for Jenkins, and one with `read:packages` for the
   DataCore host. Packages pushed to GHCR start private.
3. **Jenkins** (needs Docker on the agent, plus the Pipeline, Git, GitHub Branch Source,
   Docker Pipeline, SSH Agent and Credentials Binding plugins):
   - a **Multibranch Pipeline** on the repository (script path `Jenkinsfile`), with a GitHub
     webhook or scan trigger; Jenkins reports each build's result on the commit. Keep
     "Discover pull requests from forks" → **Trust** at "From users with Admin or Write
     permission" (or stricter). Pull requests are built only when opened by someone in
     `TRUSTED_PR_AUTHORS` at the top of `Jenkinsfile` (KI-147): a build runs the pull
     request's own scripts with the host's Docker, next to the push and deploy credentials.
     Better still, run pull-request builds on an agent that holds neither credential;
   - a **Pipeline** job "Pipeline script from SCM" on the repository, branch `main`, script
     path `Jenkinsfile.deploy`, no trigger.
4. **Credentials:**
   - `ghcr-push`: Username with password, the GitHub user and the `write:packages` token;
   - `datacore-deploy-ssh`: SSH key of a deploy user on the DataCore host (member of the
     `docker` group, owner of `/srv/datacore/deployment`);
   - `datacore-deploy-host`: secret text, `user@<NetBird address>`;
   - `datacore-deploy-known-hosts`: secret text, the host's `ssh-keyscan` line(s), checked
     against the fingerprint shown on the host (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`).
5. **DataCore host:** `docker login ghcr.io` once as the deploy user with the
   `read:packages` token; `/srv/datacore/deployment` with `production.vars`, `secrets/` and
   the backup folder as in docs/DEPLOYMENT.md. The Jenkins agent must reach its SSH port.
6. **First deploy:** run the deploy job with the first pushed `sha-` tag and
   `FIRST_INSTALL` ticked (no database to back up yet), then create the first admin
   (docs/DEPLOYMENT.md).

## When you fork it

Change the settings block at the top of both Jenkinsfiles (registry, `IMAGE_PREFIX`,
credential IDs, approvers) and the examples in docs/RUNBOOKS.md §3 if you like. If the fork's
Jenkins uses a shared library or another repository layout, the two files carry over as they
are: they only need Docker on the agent and the plugins above.
