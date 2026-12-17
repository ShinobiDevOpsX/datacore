"""Start a DataCore process with its secrets read from Infisical (Phase 14a, D-102).

Production containers run `python -m app.core.bootstrap -- <command...>`. The bootstrap logs
in to Infisical with the Universal Auth machine identity, reads only the secrets listed for
that service, puts them in the environment of the command it then replaces itself with, and
exits on any problem without printing a value. Secrets never sit in an env file, in the
compose file or in `docker inspect`; the one file on the host is the identity's client secret,
mounted as a Docker secret.

Settings (not secret):
  DATACORE_BOOTSTRAP_SECRETS        "infisical", or "none" to run the command as it is
  DATACORE_INFISICAL_URL            Infisical address
  DATACORE_INFISICAL_CLIENT_ID      machine identity client ID
  DATACORE_INFISICAL_CLIENT_SECRET_FILE  default /run/secrets/infisical_client_secret
  DATACORE_BOOTSTRAP_PROJECT        project ID or slug
  DATACORE_BOOTSTRAP_ENVIRONMENT    environment slug, e.g. prod
  DATACORE_BOOTSTRAP_PATH           folder, default /
  DATACORE_BOOTSTRAP_KEYS           comma list: NAME, NAME=TARGET (store under another
                                    variable name), ?NAME (optional: skipped if absent)
  DATACORE_BOOTSTRAP_FILES          NAME=/path,...: write those secrets to files (mode 0440)
                                    for tools that read a file (Traefik's DNS token)
  DATACORE_BOOTSTRAP_REDIS_CONF     with this set, write a Redis config holding the password
                                    from DATACORE_REDIS_URL to that path, then run the
                                    command (if any) without secrets in its environment

Workers that read endpoint passwords at run time (DATACORE_SECRET_PROVIDER=infisical) also
get the client secret as DATACORE_INFISICAL_CLIENT_SECRET; other services never do.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from app.integrations.secrets import InfisicalProvider, SecretRef, SecretUnavailable

EX_CONFIG = 78
NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
# Generated passwords only: written unquoted into redis.conf and read back by the healthcheck.
REDIS_PASSWORD = re.compile(r"^[A-Za-z0-9._~-]{24,256}$")
ATTEMPTS = 6


class BootstrapError(Exception):
    pass


@dataclass(frozen=True)
class Key:
    name: str
    target: str
    optional: bool


def parse_keys(spec: str) -> list[Key]:
    keys: list[Key] = []
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        optional = item.startswith("?")
        name, _, target = item.removeprefix("?").partition("=")
        target = target or name
        if not NAME.match(name) or not NAME.match(target):
            raise BootstrapError(f"Invalid entry in DATACORE_BOOTSTRAP_KEYS: {item!r}.")
        keys.append(Key(name, target, optional))
    if not keys:
        raise BootstrapError("DATACORE_BOOTSTRAP_KEYS lists no secrets.")
    if len({k.target for k in keys}) != len(keys):
        raise BootstrapError("DATACORE_BOOTSTRAP_KEYS sets the same variable twice.")
    return keys


def _required(env: dict[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise BootstrapError(f"{name} is not set.")
    return value


def _client_secret(env: dict[str, str]) -> str:
    default = "/run/secrets/infisical_client_secret"
    path = env.get("DATACORE_INFISICAL_CLIENT_SECRET_FILE") or default
    try:
        with open(path, encoding="utf-8") as fh:
            secret = fh.read().strip()
    except OSError:
        raise BootstrapError(f"The Infisical client secret file {path} can't be read.") from None
    if not secret:
        raise BootstrapError(f"The Infisical client secret file {path} is empty.")
    return secret


def _get(provider: InfisicalProvider, ref: SecretRef, sleep: float) -> str | None:
    """The value, or None if Infisical says it doesn't exist. Retries while unreachable."""
    for attempt in range(ATTEMPTS):
        try:
            return provider.get(ref)
        except SecretUnavailable as exc:
            if "was not found" in exc.message:
                return None
            if attempt == ATTEMPTS - 1:
                raise BootstrapError(exc.message) from None
            time.sleep(min(sleep * 2**attempt, 10))
    return None  # pragma: no cover


def fetch(
    env: dict[str, str], provider: InfisicalProvider | None = None, sleep: float = 1.0
) -> tuple[dict[str, str], str]:
    """The secrets for this service, keyed by target variable, and the client secret."""
    keys = parse_keys(_required(env, "DATACORE_BOOTSTRAP_KEYS"))
    project = _required(env, "DATACORE_BOOTSTRAP_PROJECT")
    environment = _required(env, "DATACORE_BOOTSTRAP_ENVIRONMENT")
    path = env.get("DATACORE_BOOTSTRAP_PATH") or "/"
    client_secret = _client_secret(env)
    if provider is None:
        url = _required(env, "DATACORE_INFISICAL_URL")
        if not url.startswith(("https://", "http://")):
            raise BootstrapError("DATACORE_INFISICAL_URL must be an http(s) address.")
        provider = InfisicalProvider(
            url, _required(env, "DATACORE_INFISICAL_CLIENT_ID"), client_secret, timeout=10
        )
    found: dict[str, str] = {}
    for key in keys:
        value = _get(provider, SecretRef(project, environment, path, key.name), sleep)
        if value is None:
            if key.optional:
                continue
            raise BootstrapError(f"Secret {key.name} was not found in Infisical.")
        if "\x00" in value or not value:
            raise BootstrapError(f"Secret {key.name} is empty or holds a NUL byte.")
        found[key.target] = value
    return found, client_secret


def redis_conf(redis_url: str) -> str:
    password = unquote(urlsplit(redis_url).password or "")
    if not REDIS_PASSWORD.match(password):
        raise BootstrapError(
            "The password in DATACORE_REDIS_URL must be 24+ characters of letters, digits"
            " and . _ ~ - (generate one)."
        )
    return f"requirepass {password}\n"


def _write_0440(path: str, content: str) -> None:
    """Write a new file next to `path`, then swap it in: a recreated writer must replace the
    read-only (0440) file it wrote before, which can't be opened for writing (14d)."""
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o440)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, 0o440)
        os.replace(tmp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise BootstrapError(f"Can't write {path} ({type(exc).__name__}).") from exc


def write_redis_conf(path: str, redis_url: str) -> None:
    _write_0440(path, redis_conf(redis_url))


def parse_files(spec: str) -> list[tuple[str, str]]:
    """`NAME=/absolute/path,...`: secrets to write to files for tools that read a file."""
    out: list[tuple[str, str]] = []
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        name, _, path = item.partition("=")
        if not NAME.match(name) or not path.startswith("/") or ".." in path.split("/"):
            raise BootstrapError(f"Invalid entry in DATACORE_BOOTSTRAP_FILES: {item!r}.")
        out.append((name, path))
    return out


def write_secret_file(path: str, value: str) -> None:
    _write_0440(path, value)


def child_env(env: dict[str, str], found: dict[str, str], client_secret: str) -> dict[str, str]:
    out = {**env, **found}
    out.pop("DATACORE_INFISICAL_CLIENT_SECRET", None)
    if env.get("DATACORE_SECRET_PROVIDER") == "infisical":
        out["DATACORE_INFISICAL_CLIENT_SECRET"] = client_secret
    return out


def main_process_env(proc: str = "/proc") -> dict[str, str]:
    """The environment of the container's main process: PID 1, or its child when PID 1 is
    an init (compose `init: true`). Same user and container only; used by healthchecks so
    they don't ask Infisical again."""
    with open(f"{proc}/1/cmdline", "rb") as fh:
        first = fh.read().split(b"\0")[0]
    pid = "1"
    if first.rsplit(b"/", 1)[-1] in (b"docker-init", b"tini", b"init"):
        children = []
        for entry in os.listdir(proc):
            if entry.isdigit() and entry != "1":
                try:
                    with open(f"{proc}/{entry}/stat", encoding="ascii") as fh:
                        ppid = fh.read().rsplit(")", 1)[1].split()[1]
                except (OSError, IndexError):
                    continue
                if ppid == "1":
                    children.append(int(entry))
        if not children:
            raise BootstrapError("The main process isn't running.")
        pid = str(min(children))
    try:
        with open(f"{proc}/{pid}/environ", "rb") as fh:
            raw = fh.read()
    except OSError:
        raise BootstrapError("The main process's environment can't be read.") from None
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        name, sep, value = item.partition(b"=")
        if sep:
            env[name.decode(errors="replace")] = value.decode(errors="replace")
    return env


def main(argv: list[str]) -> int:
    if argv[:1] == ["--inherit"]:
        # Healthchecks: run the command with the main process's environment.
        command = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        try:
            if not command:
                raise BootstrapError("No command to run.")
            os.execvpe(command[0], command, main_process_env())  # noqa: S606
        except BootstrapError as exc:
            print(f"bootstrap: {exc}", file=sys.stderr)
            return EX_CONFIG
        return 0  # pragma: no cover
    command = argv[1:] if argv[:1] == ["--"] else argv
    env = dict(os.environ)
    mode = env.get("DATACORE_BOOTSTRAP_SECRETS", "none")
    try:
        if mode == "none":
            if not command:
                raise BootstrapError("No command to run.")
            os.execvp(command[0], command)  # noqa: S606 (the container's command)
        if mode != "infisical":
            raise BootstrapError("DATACORE_BOOTSTRAP_SECRETS must be infisical or none.")
        found, client_secret = fetch(env)
        conf = env.get("DATACORE_BOOTSTRAP_REDIS_CONF")
        files = parse_files(env.get("DATACORE_BOOTSTRAP_FILES", ""))
        if conf or files:
            if conf:
                if "DATACORE_REDIS_URL" not in found:
                    raise BootstrapError(
                        "DATACORE_REDIS_URL must be listed to write the Redis config."
                    )
                write_redis_conf(conf, found["DATACORE_REDIS_URL"])
                print(f"bootstrap: Redis config written to {conf}", file=sys.stderr)
            for name, path in files:
                if name in found:  # an optional secret that is absent writes nothing
                    write_secret_file(path, found[name])
                    print(f"bootstrap: {name} written to {path}", file=sys.stderr)
            if not command:
                return 0
            # A tmpfs volume is emptied once no container mounts it, so the writer stays up
            # (e.g. `sleep infinity`), without the secrets in its environment.
            os.execvp(command[0], command)  # noqa: S606
        if not command:
            raise BootstrapError("No command to run.")
        print(f"bootstrap: {len(found)} secret(s) loaded from Infisical", file=sys.stderr)
        os.execvpe(command[0], command, child_env(env, found, client_secret))  # noqa: S606
    except BootstrapError as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return EX_CONFIG
    except OSError as exc:
        print(f"bootstrap: can't start the command ({type(exc).__name__})", file=sys.stderr)
        return EX_CONFIG
    return 0  # pragma: no cover (exec replaced the process)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
