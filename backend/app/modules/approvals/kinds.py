"""Kinds of operation an approval policy covers (SEC §6) and their production defaults.

Non-production environments need no approval unless a policy says so (D-095)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    production_default: str  # single | dual
    # Organization-wide (no environment): always needs one other admin's approval, with
    # approvers holding approval.decide organization-wide (16c, D-121). Not configurable.
    org: bool = False


KINDS: dict[str, Kind] = {
    k.key: k
    for k in [
        Kind("access_change", "User, role and privilege changes", "single"),
        Kind("credential_rotation", "Password and credential rotation", "single"),
        Kind("data_change", "Other data and configuration changes", "single"),
        Kind("sql_write", "SQL writes", "single"),
        Kind(
            "sql_destructive",
            "Destructive SQL (DROP, TRUNCATE, DELETE or UPDATE without WHERE)",
            "dual",
        ),
        Kind("transfer", "Data transfers", "single"),
        Kind("transfer_to_lower", "Copying production data to a lower environment", "dual"),
        Kind("migration", "Schema migrations", "single"),
        Kind("migration_destructive", "Destructive schema migrations", "dual"),
        Kind("retention_change", "Retention increases and lifecycle changes", "single"),
        Kind("retention_reduction", "Retention reductions", "dual"),
        Kind("kafka_topic_delete", "Kafka topic deletion", "dual"),
        Kind("redis_bulk_delete", "Redis bulk deletion", "dual"),
        Kind("environment_delete", "Deleting the environment and everything in it", "dual"),
        Kind("org_two_factor", "Two-factor requirement for everyone", "single", org=True),
    ]
}


# Kinds whose approval mode is set per environment.
ENV_KINDS: dict[str, Kind] = {k: v for k, v in KINDS.items() if not v.org}
ORG_MODE = "single"


def default_mode(kind: str, is_production: bool) -> str:
    return KINDS[kind].production_default if is_production else "none"
