# DataCore — Operations Runbooks

_Phase 14c (D-106). Commands run from `deployment/` on the DataCore host. `dc` below means:_

```bash
alias dc='docker compose --env-file production.vars --env-file release.vars -f compose.prod.yaml'
```

_`release.vars` holds the running version; `scripts/deploy.sh` writes it (14d). Before the first
deploy it doesn't exist: leave that `--env-file` out until then._

## 1. Backups

**What is backed up:** the metadata database (employees, roles and grants, environments and
endpoint settings, approvals, audit trail, job and transfer history, encrypted 2FA seeds).

**Not in the backup (on purpose):**

| Item | Where it lives instead |
|---|---|
| `DATACORE_DATA_KEY`, `DATACORE_SECRET_KEY`, database/Redis URLs, SMTP/Cloudflare tokens | Infisical. Keep the recovery kit (below) |
| Endpoint passwords | Infisical |
| Redis (job queue, login rate limits) | Transient; jobs are also recorded in the database |
| `acme` volume (certificates) | Re-issued by Traefik on start |
| Managed databases' own data | Their own backups; DataCore doesn't back them up |

### One-time setup

1. On a trusted machine (not the server): `age-keygen -o datacore-backup.key`. It prints the
   public key (`age1...`). Put the **public** key in `production.vars` as
   `DATACORE_BACKUP_AGE_RECIPIENT`. Keep the **private** key file offline (password manager
   plus a second, separate copy). Without it no backup can be restored.
2. **Recovery kit**, kept with the private key: an offline copy of `DATACORE_DATA_KEY` and the
   Infisical secret names from docs/DEPLOYMENT.md. Without the data key, a restore works but
   every user must re-enrol 2FA (seeds and recovery codes are encrypted with it).
3. Backup folder: `sudo install -d -o 10001 -g 10001 -m 0700 /srv/datacore/backups` (or your
   `DATACORE_BACKUP_DIR`).
4. The backup image is built and pushed with each release by Jenkins (14d).

### Daily job (your cron + rclone)

```cron
15 2 * * * cd /path/to/datacore/deployment && ./scripts/backup.sh && rclone copy /srv/datacore/backups onedrive:DataCore/backups --include 'datacore-*' >> /var/log/datacore-backup.log 2>&1
```

- `backup.sh` writes `datacore-<UTC>.dump.age` (encrypted), `.dump.age.sha256` and a `.json`
  manifest (schema version, row counts, audit head; no data, no secrets), and deletes local
  copies older than `DATACORE_BACKUP_KEEP_DAYS` (default 7). It exits non-zero on failure.
- Use `rclone copy` (not `sync`) so OneDrive keeps its own history; prune OneDrive by your
  retention policy (suggested: 30 daily, 12 monthly).
- The dump and manifest come from one database snapshot; the backup reads with the app role.
- **Alert on failure:** watch the log or the cron mail; a missing day is an incident.

### Restore test (monthly; also after major upgrades)

Restore the latest backup into a scratch database (steps 2–4 of §2) and drop it afterwards.
`deployment/scripts/prod-smoke.sh` does the same cycle against disposable containers.

## 2. Restore

Restore never overwrites: it only writes into a new, **empty** database and verifies it.

1. Download the three files (`.dump.age`, `.sha256`, `.json`) into the backup folder.
2. On the shared PostgreSQL, as an admin: `CREATE DATABASE datacore_restore OWNER <datacore owner>;`
3. Run (the private key is mounted only for this command):
   ```bash
   dc --profile ops run --rm -v /path/to/datacore-backup.key:/run/age/key:ro restore \
     python -m app.ops.backup restore /backups/datacore-<stamp>.dump.age \
     --identity /run/age/key --target-db datacore_restore --confirm datacore_restore
   ```
   It checks the checksum, decrypts, restores in one transaction, re-applies the app role's
   grants, then verifies the audit hash chain, the row counts and the audit head against the
   manifest. Any mismatch fails the command.
4. Switch over (downtime): `dc stop`; in PostgreSQL rename `datacore` → `datacore_old` and
   `datacore_restore` → `datacore`; `dc up -d --wait` (migrate brings the schema to the running
   version). Keep `datacore_old` until you are satisfied, then drop it.
5. Afterwards: everything since the backup is gone (including audit events). Record the
   restore and its reason; sessions created after the backup no longer exist.
6. Remove the private key from the server.

## 3. Upgrades

**Normal path (14d):** merge to `main`; the Jenkins build (`Jenkinsfile`) runs every check and
pushes `sha-<commit>` images. Run the deploy job (`Jenkinsfile.deploy`) with that `IMAGE_TAG`
and approve. On the host,
`scripts/deploy.sh`:

1. backs up the running version (the deploy stops if the backup fails);
2. pulls the new images and checks each against the digest Jenkins read from the registry;
3. runs `up --wait` (migrate first; the API and workers wait for it);
4. on success writes `release.vars` (new version) and keeps `release.vars.previous`.

**When it fails:**
- *Schema unchanged* (the migration didn't run or added nothing): the script starts the
  previous version again by itself and the job fails. Read `dc logs migrate api`.
- *Schema changed*: nothing is rolled back automatically; migrations are forward-only and the
  previous version may not run on the new schema. Either fix forward (a new commit, a new
  deploy), or go back: `dc stop`, restore the backup the deploy just took (§2, into a new
  database, then the rename), copy `release.vars.previous` to `release.vars`, `dc up -d --wait`.
- *Digest mismatch*: the image in the registry isn't the one CI pushed. Stop and investigate:
  nothing was changed on the host.

**By hand** (Jenkins down): on the host, in `/srv/datacore/deployment`, run
`DATACORE_IMAGE_PREFIX=ghcr.io/shinobidevopsx/datacore- scripts/deploy.sh sha-<commit> <backend digest> <frontend digest> <backup digest>`
(the digests from `docker buildx imagetools inspect ghcr.io/shinobidevopsx/datacore-<name>:sha-<commit>`).

Afterwards: `dc ps` all healthy; sign in; `check-endpoints` (docs/DEPLOYMENT.md).

## 4. Rotating secrets

| Secret | How | Effect |
|---|---|---|
| Infisical client secret | Create a new one in Infisical, replace `secrets/infisical_client_secret` (owner 10001, 0400), `dc up -d --force-recreate`, revoke the old one | None |
| `DATACORE_SECRET_KEY` | New value in Infisical, `dc up -d --force-recreate` | Open pages need a reload (CSRF tokens); pending SQL write previews must be redone |
| `DATACORE_DATA_KEY` | **Don't**, unless it leaked: there is no re-encryption tool yet (KI-115) | Every user must re-enrol 2FA (admin resets it); masking output changes |
| App role password | New `DATACORE_DATABASE_URL` in Infisical, `dc up -d --force-recreate` (migrate sets the new password first) | Short reconnect |
| Owner password | Change it in PostgreSQL, update `DATACORE_OWNER_DATABASE_URL` | None |
| Redis password | New `DATACORE_REDIS_URL`, `dc up -d --force-recreate` | Queued jobs are kept (AOF) |
| Cloudflare token | New token, update Infisical, recreate `file-secrets` and `traefik` | None |
| Backup age key | New key pair, new public key in `production.vars` | Keep the old private key until its backups expire |
| Endpoint passwords | Through DataCore (Phase 4/5/6/7 rotation) or Infisical | Next connection uses it (cache ≤ 5 min) |

## 5. Incidents

**Suspected account compromise:** disable the employee (this ends their sessions), review
`Audit & Approvals` for their actions, rotate any engine credentials they could reach.

**Suspected server compromise:** isolate the host from NetBird; from another machine revoke
the Infisical machine identity and the Cloudflare token; rotate engine passwords DataCore
manages; rebuild the host from a clean image; restore (§2) the last backup from before the
compromise; rotate every secret in §4 (including `DATACORE_DATA_KEY`, accepting 2FA
re-enrolment). Use the audit trail and Traefik access logs to scope what happened.

**Audit chain broken:** a restore verification or check reporting a broken chain means rows
were changed outside DataCore. Stop writes, preserve the database (`pg_dump`) for analysis,
compare with the last good backup's manifest (`audit_head`).

**Database unreachable / workers failing:** `dc ps`, `dc logs api worker`, then
`check-endpoints` for engines; for the metadata database check the shared PostgreSQL and the
`DATACORE_DB_NETWORK` network.

## 6. Disk pressure (KI-009)

- Check: `df -h`, `docker system df`.
- DataCore's own use: container logs (capped at 50 MB per container), the `redisdata` volume
  (broker, capped at 200 MB in memory), local backups (`DATACORE_BACKUP_KEEP_DAYS`), images.
- Safe to reclaim: old images (`docker image prune` after an upgrade), local backups already
  uploaded. Never delete Docker volumes of a running stack.
- Transfers stream between engines; they don't stage data on the DataCore host.

## 7. Certificates

Traefik renews automatically (30 days before expiry). If renewal fails, `dc logs traefik`
shows the ACME error: usually the Cloudflare token (scope or expiry) or DNS. After fixing,
`dc restart traefik`. Let's Encrypt rate limits: avoid deleting the `acme` volume repeatedly.

## 8. Releases

Before each release: `deployment/scripts/release-check.sh` on the release commit (about 15
minutes; security checks, load test, ZAP), then docs/RELEASE_CHECKLIST.md. Keep
`deployment/release/reports/` with the release record. If clients get HTTP 429 in normal use,
raise `DATACORE_RATE_AVERAGE`/`DATACORE_RATE_BURST` in `production.vars` and recreate Traefik.
