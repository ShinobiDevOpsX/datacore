"""Connection tests and version detection for every supported engine (Phase 3b).

Each probe opens one connection with the endpoint's credentials, reads the server version
with a read-only call, and closes the connection. Engine-specific code stays here."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable

from app.adapters.base import ProbeError, ProbeResult, Target, scrub

SUPPORTED_POSTGRES = (14, 17)


def _fail(t: Target, prefix: str, exc: BaseException) -> ProbeError:
    return ProbeError(scrub(f"{prefix}: {exc}", t.password))


def probe_postgresql(t: Target) -> ProbeResult:
    import psycopg

    sslmode = {"disable": "disable", "require": "require", "verify-full": "verify-full"}[t.tls_mode]
    kwargs: dict[str, object] = {
        "host": t.host,
        "hostaddr": t.address if t.address != t.host else None,
        "port": t.port,
        "dbname": t.database or "postgres",
        "user": t.username,
        "password": t.password,
        "sslmode": sslmode,
        "connect_timeout": max(1, int(t.timeout)),
        "application_name": "datacore",
        "options": f"-c statement_timeout={int(t.timeout * 1000)}",
    }
    if t.verify:
        kwargs["sslrootcert"] = "system"
    try:
        with psycopg.connect(
            **{k: v for k, v in kwargs.items() if v is not None},  # type: ignore[arg-type]
            autocommit=True,
        ) as conn:
            row = conn.execute("SHOW server_version_num").fetchone()
            full = conn.execute("SHOW server_version").fetchone()
    except psycopg.Error as exc:
        raise _fail(t, "PostgreSQL connection failed", exc) from None
    num = int(row[0]) if row else 0
    major = num // 10000
    version = f"PostgreSQL {full[0] if full else major}"
    note = (
        ""
        if major in SUPPORTED_POSTGRES
        else f" PostgreSQL {major} isn't a supported version (14, 17); features may be limited."
    )
    return ProbeResult(version, f"Connected.{note}")


def probe_clickhouse(t: Target) -> ProbeResult:
    import clickhouse_connect
    from clickhouse_connect.driver.exceptions import ClickHouseError

    try:
        client = clickhouse_connect.get_client(
            host=t.address,
            port=t.port,
            username=t.username or "default",
            password=t.password or "",
            database=t.database or "",
            secure=t.tls,
            verify=t.verify,
            server_host_name=t.host if t.verify else None,
            connect_timeout=t.timeout,
            send_receive_timeout=t.timeout,
            autogenerate_session_id=False,
        )
        try:
            version = client.server_version
        finally:
            client.close()
    except (ClickHouseError, OSError) as exc:
        raise _fail(t, "ClickHouse connection failed", exc) from None
    return ProbeResult(f"ClickHouse {version}", "Connected.")


def probe_redis(t: Target) -> ProbeResult:
    import redis

    from app.adapters.redis_catalog import make_client

    client = make_client(t)
    try:
        info = client.info("server")
    except redis.RedisError as exc:
        raise _fail(t, "Redis connection failed", exc) from None
    finally:
        client.close()
    return ProbeResult(f"Redis {info.get('redis_version', '?')}", "Connected.")


KafkaConf = dict[str, str | int | float | bool]


def _kafka_config(t: Target) -> KafkaConf:
    sasl = bool(t.username)
    protocol = ("SASL_" if sasl else "") + ("SSL" if t.tls else "PLAINTEXT")
    conf: KafkaConf = {
        "bootstrap.servers": f"{t.address}:{t.port}",
        "security.protocol": protocol,
        "socket.timeout.ms": int(t.timeout * 1000),
        "socket.connection.setup.timeout.ms": int(t.timeout * 1000),
        "client.id": "datacore",
        "log_level": 0,
    }
    if t.tls:
        conf["enable.ssl.certificate.verification"] = t.verify
    if sasl:
        conf.update(
            {
                "sasl.mechanism": t.sasl_mechanism or "PLAIN",
                "sasl.username": t.username or "",
                "sasl.password": t.password or "",
            }
        )
    return conf


def _kafka_metadata(t: Target) -> tuple[int, str | None]:
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient

    try:
        admin = AdminClient(_kafka_config(t))
        md = admin.list_topics(timeout=t.timeout)
    except KafkaException as exc:
        raise _fail(t, "Kafka protocol connection failed", exc) from None
    return len(md.brokers), md.cluster_id


def probe_kafka(t: Target) -> ProbeResult:
    brokers, cluster_id = _kafka_metadata(t)
    # librdkafka doesn't expose the broker version; it's reported as unknown (KI-030).
    return ProbeResult(None, f"Connected. {brokers} broker(s), cluster {cluster_id or '?'}.")


_RP_VERSION = re.compile(r"v?\d+\.\d+\.\d+")


def probe_redpanda(t: Target) -> ProbeResult:
    brokers, cluster_id = _kafka_metadata(t)
    detail = f"Connected. {brokers} broker(s), cluster {cluster_id or '?'}."
    if not t.admin_port:
        return ProbeResult(None, detail + " Add the Admin API port to detect the version.")
    scheme = "https" if t.tls else "http"
    host = t.host if t.verify else t.address
    if ":" in host:
        host = f"[{host}]"
    req = urllib.request.Request(f"{scheme}://{host}:{t.admin_port}/v1/brokers")  # noqa: S310
    if t.username and t.password:
        token = base64.b64encode(f"{t.username}:{t.password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
    try:
        import ssl

        ctx = ssl.create_default_context()
        if t.tls and not t.verify:
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with urllib.request.urlopen(  # noqa: S310
            req, timeout=t.timeout, context=ctx if t.tls else None
        ) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return ProbeResult(None, detail + f" Admin API refused the request (HTTP {exc.code}).")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return ProbeResult(None, detail + " " + scrub(f"Admin API unreachable: {exc}", t.password))
    versions = sorted(
        {
            m.group(0)
            for b in data
            if isinstance(b, dict) and (m := _RP_VERSION.search(str(b.get("version", ""))))
        }
    )
    if not versions:
        return ProbeResult(None, detail + " Admin API returned no version.")
    mixed = " Brokers run different versions." if len(versions) > 1 else ""
    return ProbeResult(f"Redpanda {', '.join(versions)}", detail + mixed)


PROBES: dict[str, Callable[[Target], ProbeResult]] = {
    "postgresql": probe_postgresql,
    "clickhouse": probe_clickhouse,
    "redis": probe_redis,
    "kafka": probe_kafka,
    "redpanda": probe_redpanda,
}


def probe(t: Target) -> ProbeResult:
    try:
        fn = PROBES[t.engine]
    except KeyError:
        raise ProbeError(f"Unsupported engine {t.engine}.") from None
    return fn(t)
