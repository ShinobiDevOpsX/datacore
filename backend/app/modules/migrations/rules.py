"""When a migration may run on a stage (Phase 10b, D-084).

Plain functions over loaded rows, so the API (async session) and the worker (sync session)
apply the same rules: the API before queueing, the worker again right before running."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.adapters import migrations as checks

# What a stage holds for one migration, from its runs in order.
APPLIED, RECOVERED, PARTIAL, UNKNOWN, PENDING = (
    "applied",
    "recovered",
    "partial",
    "unknown",
    "pending",
)
LIVE = (APPLIED, PARTIAL, UNKNOWN)  # something of the migration may be in the database


@dataclass(frozen=True)
class StageInfo:
    id: UUID
    position: int
    label: str
    database: str
    is_production: bool
    active: bool
    has_manage_login: bool


@dataclass
class Decision:
    problems: list[str] = field(default_factory=list)
    confirm: str | None = None  # the phrase to type, when one is needed

    @property
    def ok(self) -> bool:
        return not self.problems


def statuses(runs: Iterable[Any]) -> dict[tuple[UUID, UUID], str]:
    """(migration id, stage id) -> status, replaying finished runs oldest first. A failed run
    that changed nothing leaves the status as it was."""
    out: dict[tuple[UUID, UUID], str] = {}
    for r in sorted(runs, key=lambda r: r.created_at):
        key = (r.migration_id, r.stage_id)
        if r.state == "succeeded":
            out[key] = APPLIED if r.kind == "apply" else RECOVERED
        elif r.state in ("failed", "interrupted") and r.changed in ("partial", "unknown"):
            out[key] = PARTIAL if r.changed == "partial" else UNKNOWN
    return out


def recovery_needed(m: Any, engine: str) -> bool:
    a = checks.analyze(m.script, engine)
    return (a.destructive or engine == "clickhouse") and not (
        m.recovery_script.strip() or m.recovery_notes.strip()
    )


def decide(
    kind: str,
    m: Any,
    stage: StageInfo,
    *,
    engine: str,
    track_active: bool,
    migrations: list[Any],
    stages: list[StageInfo],
    runs: list[Any],
    exclude_run: UUID | None = None,
) -> Decision:
    """Whether `kind` ("apply" or "recovery") of migration `m` may run on `stage` now.
    Permissions are checked by the caller."""
    d = Decision()
    st = statuses(r for r in runs if r.state not in ("queued", "running"))
    here = st.get((m.id, stage.id), PENDING)
    if not track_active:
        d.problems.append("The track is archived.")
    # Production runs go through approval (Phase 13c); the API and worker check it.
    if not stage.active:
        d.problems.append("The stage's endpoint is disabled or archived.")
    if not stage.has_manage_login:
        d.problems.append("The stage's endpoint has no management login, which changes need.")
    if any(
        r.stage_id == stage.id and r.state in ("queued", "running") and r.id != exclude_run
        for r in runs
    ):
        d.problems.append("Another migration run is queued or running on this stage.")

    if kind == "apply":
        a = checks.analyze(m.script, engine)
        if not a.ok:
            d.problems.append("The script doesn't pass its checks.")
        if recovery_needed(m, engine):
            d.problems.append("Add a recovery script or notes first.")
        if here == APPLIED:
            d.problems.append("Already applied on this stage.")
        versions = {x.version: x for x in migrations}
        for v in m.depends_on or []:
            dep = versions.get(v)
            if dep is None or st.get((dep.id, stage.id)) != APPLIED:
                d.problems.append(f"Version {v} isn't applied on this stage yet.")
        for s in stages:
            if s.position < stage.position and st.get((m.id, s.id)) != APPLIED:
                d.problems.append(f"Apply it on {s.label} · {s.database} first.")
        dry = (m.dry_runs or {}).get(str(stage.id))
        if stage.is_production:
            # No dry runs on production (they would take the same locks twice, D-099): the
            # script must instead have been applied on a lower stage, checked above.
            if not any(s.position < stage.position for s in stages):
                d.problems.append("A production stage needs a lower stage to test on first.")
        elif (
            not dry
            or dry.get("checksum") != m.checksum
            or dry.get("error")
            or any(x.get("status") == "failed" for x in dry.get("results", []))
        ):
            d.problems.append("Needs a passing dry run of the current script on this stage.")
        if (
            a.destructive or not a.transactional or engine == "clickhouse" or here in LIVE
            or stage.is_production
        ):  # fmt: skip
            d.confirm = stage.database
    else:
        if not m.recovery_script.strip():
            d.problems.append("This migration has no recovery script.")
        elif not checks.analyze(m.recovery_script, engine).ok:
            d.problems.append("The recovery script doesn't pass its checks.")
        if here not in LIVE:
            d.problems.append("Nothing of this migration is applied on this stage.")
        for x in migrations:
            if m.version in (x.depends_on or []) and st.get((x.id, stage.id)) in LIVE:
                d.problems.append(f"Version {x.version} depends on it and is applied here.")
        d.confirm = stage.database
    return d
