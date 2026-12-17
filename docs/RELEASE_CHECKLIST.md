# DataCore — Release candidate checklist (Phase 14e)

What must be true before the first production deploy, and who does it. "Owner" items need
your infrastructure or decisions; nothing here assumes addresses or credentials. Passing these
makes DataCore a production deployment candidate. It does not make it free of vulnerabilities:
keep scanning, patching and reviewing after launch.

## A. The release itself (CI)

- [ ] The Jenkins build (`Jenkinsfile`) is green on the commit being released: tests, dev stack, production
      smoke test (backup, restore, deploy), gitleaks, Trivy, SBOM.
- [ ] `deployment/scripts/release-check.sh` passed on that commit: security checks, load test
      and ZAP scans. Keep `deployment/release/reports/` with the release record.
- [ ] Images `<prefix>{backend,frontend,backup}:sha-<commit>` are in the registry.
- [ ] Open known issues reviewed (docs/KNOWN_ISSUES.md); every open Medium or higher has an
      owner decision recorded (fix, accept, or a date).

## B. Infrastructure (owner)

- [ ] **CI/CD set up** (KI-118): repository, registry tokens, Jenkins jobs, deploy
      credentials; deployment/ci/README.md.
- [ ] **DataCore host**: disk headroom (KI-009), Docker with Compose 2.24 or newer, the deploy
      user, `/srv/datacore/deployment` with `production.vars` (from `production.vars.example`)
      and the Infisical client secret file (docs/DEPLOYMENT.md).
- [ ] **NetBird**: the host's NetBird address in `DATACORE_BIND_ADDRESS`; the Jenkins host can
      reach its SSH port; every managed database host is reachable over NetBird (KI-005).
- [ ] **DNS and TLS**: the DataCore name points at the NetBird address (KI-114); a Cloudflare
      token limited to DNS edit on that zone is in Infisical.
- [ ] **Infisical**: every secret in docs/DEPLOYMENT.md exists in the production path; the
      machine identity can read only that path.
- [ ] **Email** (KI-017): a production SMTP relay in `DATACORE_SMTP_HOST`; invitations and
      password resets don't work without it.
- [ ] **Backups**: age key pair made offline; public key in `production.vars`; recovery kit
      stored (docs/RUNBOOKS.md §1); cron and rclone set up.
- [ ] **Monitoring**: Prometheus scrape job for DataCore's `/metrics` with the token
      (KI-098, docs/DEPLOYMENT.md).

## C. Security sign-off (owner)

- [ ] **Public database ports** (KI-008, High): database ports on the Hostinger hosts are
      published on all interfaces. Close them to the internet (allow NetBird only) or record an
      accepted risk before DataCore is given production credentials.
- [ ] **Engine TLS** (KI-011): decide whether managed engines get TLS; until then, database
      traffic is protected only by NetBird.
- [ ] **Allowlist**: `DATACORE_ENDPOINT_ALLOWED_NETWORKS` lists only the NetBird ranges of the
      managed databases.
- [ ] **Engine logins** DataCore uses are least-privilege (not superusers), stored in
      Infisical, one per environment.
- [ ] **Rate limit**: `DATACORE_RATE_AVERAGE`/`DATACORE_RATE_BURST` reviewed for your users
      (defaults 30/s, burst 60, per client address).
- [ ] **Approval policies** for production reviewed in Audit & Approvals (dual approval where
      you want it).
- [ ] Who has `docker` access on the DataCore host is limited (KI-111).

## D. Go-live (owner, with the runbooks)

1. Run the deploy job (`Jenkinsfile.deploy`) with the release's `sha-` tag and **First install** ticked; approve.
2. Create the first admin (docs/DEPLOYMENT.md) and sign in; enrol MFA (mandatory).
3. Add environments, clusters and endpoints; run `check-endpoints` (docs/DEPLOYMENT.md).
4. Invite the team; assign roles and environment scopes (production read-only by default).
5. Take a backup by hand (`scripts/backup.sh`), upload it, and **restore it into a scratch
   database** (docs/RUNBOOKS.md §2) to prove the recovery kit works. Drop the scratch database.
6. Check Prometheus is scraping DataCore and the Grafana links work.
7. Record the release: version, date, who approved, the reports from A.

## E. After go-live

- Daily backup lands on OneDrive; restore test monthly (docs/RUNBOOKS.md §1).
- Rebuild and redeploy at least monthly so base images and dependencies pick up fixes (Trivy
  in CI fails a build on new High/Critical findings).
- Re-run `release-check.sh` before each larger release.
- Review the audit trail and open approvals regularly; revoke access of leavers the same day.
