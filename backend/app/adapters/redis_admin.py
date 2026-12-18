"""Redis changes (Phase 6b): keys, key TTL, ACL users, client kill.

Safety rules, enforced here regardless of who asks (D-063):
- One key at a time. No pattern deletes, FLUSHDB/FLUSHALL or other bulk operations here
  (bulk delete by prefix lives in retention, with a dry run and approval, Phase 13c).
  Deletes use UNLINK; renames use RENAMENX, so an existing key is never overwritten; new
  keys are created only if absent.
- Edits check the key's type first and never create a key by accident; values are UTF-8
  text with size limits. Writes on a replica are refused.
- ACL rules are built from fixed command categories plus checked key/channel patterns:
  never `@admin`, `@dangerous` or `+@all`. DataCore never changes `default`, its own logins
  or users holding such rights. Passwords are generated here and sent as a SHA-256 hash
  (`#<hex>`); returned once, never stored.
- Key values never reach the audit log: only key names (shortened) and sizes."""

from __future__ import annotations

import hashlib
import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.adapters.base import ProbeError, Target, scrub
from app.adapters.postgres_admin import generate_password
from app.adapters.redis_catalog import KEY_MAX, connect

VALUE_MAX = 512 * 1024  # bytes of one value written
MEMBER_MAX = 64 * 1024  # bytes of a hash field, set/zset member or stream field name
TTL_MAX = 10 * 365 * 86400
NEW_USER_PATTERN = r"^[a-z_][a-z0-9_-]{0,62}$"
# Command categories DataCore may grant. Never @admin, @dangerous, @all, @scripting.
CATEGORIES = (
    "read",
    "write",
    "keyspace",
    "string",
    "hash",
    "list",
    "set",
    "sortedset",
    "stream",
    "bitmap",
    "hyperloglog",
    "geo",
    "pubsub",
    "transaction",
    "connection",
    "fast",
    "slow",
)
_PATTERN = re.compile(r"^[\x21-\x7e]{1,200}$")  # printable, no spaces
# Appended after the granted categories, so no category reaches administrative or
# dangerous commands (KI-142).
SAFETY_RULES = ("-@admin", "-@dangerous")
# Rules that make an ACL user an administrator (categories and single commands).
_ADMIN_RULES = (
    "+@all",
    "+@admin",
    "+@dangerous",
    "allcommands",
    "+acl",
    "+config",
    "+flushall",
    "+flushdb",
    "+shutdown",
    "+debug",
    "+module",
    "+replicaof",
    "+slaveof",
)

Text = Annotated[str, Field(max_length=VALUE_MAX)]
Member = Annotated[str, Field(min_length=1, max_length=MEMBER_MAX)]


def _bytes_ok(v: str, limit: int, what: str) -> str:
    if len(v.encode()) > limit:
        raise ValueError(f"{what} is longer than {limit} bytes")
    return v


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _sizes(self) -> _Params:
        for v in self.__dict__.values():
            texts = list(v.items()) if isinstance(v, dict) else [v]
            for t in texts:
                for x in t if isinstance(t, tuple) else (t,):
                    if isinstance(x, str):
                        _bytes_ok(x, VALUE_MAX, "a value")
                        if "\x00" in x:
                            raise ValueError("text can't contain NUL; use another tool for binary")
        return self


class _Key(_Params):
    db: int = Field(default=0, ge=0, le=255)
    key: str | None = Field(default=None, min_length=1, max_length=KEY_MAX)
    key_hex: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{2})+$", max_length=2 * KEY_MAX)

    @model_validator(mode="after")
    def _one_key(self) -> _Key:
        if (self.key is None) == (self.key_hex is None):
            raise ValueError("give the key as text or as hex")
        if self.key is not None:
            _bytes_ok(self.key, KEY_MAX, "key")
        return self

    @property
    def raw_key(self) -> bytes:
        return bytes.fromhex(self.key_hex) if self.key_hex is not None else str(self.key).encode()

    @property
    def shown_key(self) -> str:
        k = self.key if self.key is not None else f"0x{self.key_hex}"
        return k if len(k) <= 256 else k[:256] + "…"


class CreateKey(_Key):
    type: Literal["string", "hash", "list", "set", "zset", "stream"]
    value: Text | None = None  # string, list item, hash value
    field: Member | None = None  # hash field, set/zset member
    score: float | None = None
    fields: dict[Member, Text] | None = Field(default=None, max_length=50)  # stream entry
    ttl_seconds: int | None = Field(default=None, ge=1, le=TTL_MAX)

    @model_validator(mode="after")
    def _content(self) -> CreateKey:
        need = {
            "string": ("value",),
            "list": ("value",),
            "hash": ("field", "value"),
            "set": ("field",),
            "zset": ("field", "score"),
            "stream": ("fields",),
        }[self.type]
        if any(getattr(self, n) is None for n in need) or (
            self.type == "stream" and not self.fields
        ):
            raise ValueError(f"a new {self.type} needs {' and '.join(need)}")
        return self


class SetString(_Key):
    value: Text


class HashSet(_Key):
    field: Member
    value: Text


class HashDelete(_Key):
    field: Member


class ListPush(_Key):
    value: Text
    end: Literal["head", "tail"] = "tail"


class ListSet(_Key):
    index: int = Field(ge=-(2**31), le=2**31)
    value: Text


class ListRemove(_Key):
    value: Text
    count: int = Field(default=1, ge=1, le=1000)  # occurrences from the head


class SetMember(_Key):
    member: Member


class ZsetAdd(_Key):
    member: Member
    score: float


class StreamAdd(_Key):
    fields: dict[Member, Text] = Field(min_length=1, max_length=50)


class StreamDelete(_Key):
    id: str = Field(pattern=r"^\d{1,20}-\d{1,20}$")


class RenameKey(_Key):
    new_key: str = Field(min_length=1, max_length=KEY_MAX)


class KeyTtl(_Key):
    seconds: int | None = Field(default=None, ge=1, le=TTL_MAX)  # None: remove the TTL


class AclName(_Params):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[\x21-\x7e]+$")


class AclRules(_Params):
    categories: list[Literal[CATEGORIES]] = Field(default_factory=list, max_length=len(CATEGORIES))  # type: ignore[valid-type]
    keys: list[str] = Field(default_factory=list, max_length=20)
    channels: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("keys", "channels")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        for p in v:
            if not _PATTERN.fullmatch(p):
                raise ValueError("patterns are 1-200 printable characters without spaces")
        return v

    def rules(self) -> list[str]:
        return [
            "nocommands",
            "resetkeys",
            "resetchannels",
            *(f"+@{c}" for c in self.categories),
            # Broad categories such as @slow, @write and @keyspace also hold CONFIG, ACL,
            # SHUTDOWN, FLUSHALL, KEYS and CLIENT KILL: always take those away (KI-142).
            *SAFETY_RULES,
            *(f"~{k}" for k in self.keys),
            *(f"&{c}" for c in self.channels),
        ]


class AclCreate(AclRules):
    name: str = Field(pattern=NEW_USER_PATTERN)


class AclSetRules(AclRules):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[\x21-\x7e]+$")


class AclEnable(AclName):
    enabled: bool


class AclRotate(AclName):
    disconnect: bool = False  # also close the user's open connections (KI-052)


class AclSave(_Params):
    """ACL SAVE: writes the users in memory to the server's ACL file (KI-051)."""


class AclDelete(AclName):
    confirm: str = Field(max_length=128)

    @model_validator(mode="after")
    def _typed(self) -> AclDelete:
        if self.confirm != self.name:
            raise ValueError("type the user's name to confirm")
        return self


class ClientKill(_Params):
    client_id: int = Field(ge=0, le=2**63 - 1)


PARAMS: dict[str, type[_Params]] = {
    "create_key": CreateKey,
    "set_string": SetString,
    "hash_set": HashSet,
    "hash_delete": HashDelete,
    "list_push": ListPush,
    "list_set": ListSet,
    "list_remove": ListRemove,
    "set_add": SetMember,
    "set_remove": SetMember,
    "zset_add": ZsetAdd,
    "zset_remove": SetMember,
    "stream_add": StreamAdd,
    "stream_delete": StreamDelete,
    "delete_key": _Key,
    "rename_key": RenameKey,
    "set_key_ttl": KeyTtl,
    "acl_create_user": AclCreate,
    "acl_set_rules": AclSetRules,
    "acl_set_enabled": AclEnable,
    "acl_rotate_password": AclRotate,
    "acl_save": AclSave,
    "acl_delete_user": AclDelete,
    "client_kill": ClientKill,
}
_ACL = {
    "acl_create_user",
    "acl_set_rules",
    "acl_set_enabled",
    "acl_rotate_password",
    "acl_save",
    "acl_delete_user",
}
PERMISSION = {
    op: "redis.acl.manage" if op in _ACL else "redis.data.write"
    for op in PARAMS
    if op != "client_kill"
} | {"client_kill": "redis.client.kill"}
ALLOWED_ON_PRODUCTION = frozenset({"client_kill"})
NEEDS_MANAGE_LOGIN = frozenset(PERMISSION) - {"client_kill"}
UNAUDITED: frozenset[str] = frozenset()
# The type each element edit works on.
_TYPE_OF = {
    "set_string": "string",
    "hash_set": "hash",
    "hash_delete": "hash",
    "list_push": "list",
    "list_set": "list",
    "list_remove": "list",
    "set_add": "set",
    "set_remove": "set",
    "zset_add": "zset",
    "zset_remove": "zset",
    "stream_add": "stream",
    "stream_delete": "stream",
}


def validate(op: str, params: dict[str, Any]) -> _Params:
    model = PARAMS.get(op)
    if model is None:
        raise ProbeError("Unknown change.")
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        fields = sorted({".".join(str(x) for x in e["loc"]) or "request" for e in exc.errors()})
        raise ProbeError(f"Invalid {', '.join(fields)}.") from None


def _hash(password: str) -> str:
    return "#" + hashlib.sha256(password.encode()).hexdigest()


def _text(v: Any) -> str:
    return v.decode(errors="replace") if isinstance(v, bytes) else str(v)


def _words(v: Any) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [w for x in v for w in _text(x).split()]
    return _text(v).split() if v else []


def _acl_view(u: dict[str, Any]) -> dict[str, Any]:
    """An ACL user's rules for checks and the audit before-state: never password hashes.
    redis-py splits the rule string into `categories` and `commands`; both are kept."""
    return {k: _words(u.get(k)) for k in ("flags", "categories", "commands", "keys", "channels")}


LOGIN_PROTECTED = "DataCore doesn't change the default user or the logins it connects with."


def protected_reason(name: str, user: dict[str, Any], logins: set[str]) -> str | None:
    """Why DataCore won't change this ACL user, or None. The guard refuses the same users,
    so the page can hide the controls (it never decides on its own)."""
    if name == "default" or name in logins:
        return "DataCore's own login or the default user"
    view = _acl_view(user)
    if reaches_admin(view) and not datacore_shaped(view):
        return "administrative rights"
    return None


def datacore_shaped(view: dict[str, Any]) -> bool:
    """Rules made only of categories DataCore grants (no single commands, no allcommands).
    Users DataCore made before KI-142 look like this but may still reach admin commands
    through a broad category: they can be repaired by saving their rules again."""
    allowed = {"-@all", *(f"+@{c}" for c in CATEGORIES), *SAFETY_RULES}
    return (
        "allcommands" not in view["flags"]
        and not view["commands"]
        and all(c.lower() in allowed for c in view["categories"])
    )


def needs_safer_rules(view: dict[str, Any]) -> bool:
    """A DataCore-shaped user whose categories still reach admin or dangerous commands."""
    return datacore_shaped(view) and reaches_admin(view)


SAFER_RULES_FIRST = (
    "{name!r} was set up before DataCore removed administrative and dangerous commands from"
    " categories, so it can still run some. Save its rules again first."
)


def reaches_admin(view: dict[str, Any]) -> bool:
    """Whether these ACL rules can run administrative or dangerous commands. A granted
    category counts unless both `-@admin` and `-@dangerous` come after the last one: even
    @slow, @write, @read, @keyspace and @connection include such commands (KI-142)."""
    rules = {*view["flags"], *view["categories"], *view["commands"]}
    if rules & set(_ADMIN_RULES):
        return True
    cats = [c.lower() for c in view["categories"]]
    granted = [i for i, c in enumerate(cats) if c.startswith("+@")]
    if not granted:
        return False
    last = granted[-1]
    return not all(any(i > last and c == rule for i, c in enumerate(cats)) for rule in SAFETY_RULES)


# The simple access levels of the Users tab, as the categories they grant (Phase 19a).
LEVELS: dict[str, tuple[str, ...]] = {
    "read_only": ("read", "connection"),
    "read_write": ("read", "write", "transaction", "connection"),
}


_KEY_RULE = re.compile(r"^(%[RW]+)?~")  # "~app:*" and "%R~app:*" (read-only) -> "app:*"


def access_summary(view: dict[str, Any]) -> dict[str, Any]:
    """What an ACL user may do, in the Users tab's terms: a level, the key patterns and
    the channel patterns. `admin` users can run administrative or dangerous commands."""
    flags = [f.lower() for f in view["flags"]]
    granted = {c[2:].lower() for c in view["categories"] if c.startswith("+@")}
    if reaches_admin(view) and not datacore_shaped(view):
        level = "admin"  # users made only of DataCore categories get a re-save warning
    elif view["commands"] or "allcommands" in flags:
        level = "custom"
    elif not granted:
        level = "none"
    else:
        # Pub/sub is a separate choice in the Users tab, so it doesn't change the level.
        level = next((k for k, v in LEVELS.items() if granted - {"pubsub"} == set(v)), "custom")
    keys = ["*"] if "allkeys" in flags else [_KEY_RULE.sub("", k) for k in view["keys"]]
    channels = ["*"] if "allchannels" in flags else [ch.lstrip("&") for ch in view["channels"]]
    return {
        "level": level,
        "categories": sorted(granted),
        "keys": keys,
        "channels": channels if "pubsub" in granted or level in ("admin", "custom") else [],
        "enabled": "on" in flags,
    }


class _Guard:
    def __init__(self, client: Any, protected: set[str]) -> None:
        self.client = client
        self.logins = {p for p in protected if p}  # the logins DataCore connects with
        self.protected = self.logins | {"default"}

    def acl_user(self, name: str, *, repair: bool = False) -> dict[str, Any]:
        """An ACL user DataCore may change. `repair` is for changes that can only take
        rights away (replacing the rules, disabling); everything else also needs the user's
        current rules to be safe (KI-142)."""
        if name in self.protected:
            raise ProbeError(LOGIN_PROTECTED)
        u = self.client.acl_getuser(name)
        if not u:
            raise ProbeError(f"ACL user {name!r} doesn't exist.")
        view = _acl_view(u)
        reason = protected_reason(name, u, self.logins)
        if reason is not None:
            raise ProbeError(f"{name!r} has administrative rights; change it outside DataCore.")
        if not repair and needs_safer_rules(view):
            raise ProbeError(SAFER_RULES_FIRST.format(name=name))
        return view

    def writable(self) -> None:
        role = self.client.info("replication").get("role")
        if role in ("slave", "replica"):
            raise ProbeError("This endpoint is a replica: make key changes on the primary.")

    def key_type(self, key: bytes) -> str:
        return _text(self.client.type(key))


def apply(t: Target, op: str, raw: dict[str, Any], protected: set[str]) -> dict[str, Any]:
    import redis

    p = validate(op, raw)
    try:
        with connect(t, getattr(p, "db", 0)) as client:
            return _apply(client, _Guard(client, protected), op, p)
    except redis.ResponseError as exc:
        msg = str(exc)
        if "NOPERM" in msg or "no permissions" in msg.lower():
            msg = f"This endpoint's login isn't allowed to do that ({msg})"
        raise ProbeError(scrub(f"Redis refused: {msg}", t.password)) from None
    except redis.RedisError as exc:
        raise ProbeError(scrub(f"Redis connection failed: {exc}", t.password)) from None


def _apply(c: Any, g: _Guard, op: str, p: _Params) -> dict[str, Any]:
    if isinstance(p, ClientKill):
        clients = [x for x in c.client_list() if str(x.get("id")) == str(p.client_id)]
        if not clients:
            raise ProbeError("That client is no longer connected.")
        info = clients[0]
        if info.get("user") in g.logins or str(p.client_id) == str(c.client_id()):
            raise ProbeError("DataCore doesn't disconnect its own connections.")
        c.client_kill_filter(_id=p.client_id)
        before = {k: info.get(k) for k in ("addr", "name", "user", "db", "cmd", "age")}
        return {"message": f"Client {p.client_id} disconnected.", "before": before}

    if isinstance(p, AclCreate):
        if p.name in g.protected or c.acl_getuser(p.name):
            raise ProbeError(f"ACL user {p.name!r} already exists.")
        password = generate_password()
        c.execute_command("ACL", "SETUSER", p.name, "reset", "on", _hash(password), *p.rules())
        return {"message": f"User {p.name} created.", "password": password}
    if isinstance(p, AclSetRules):
        before = g.acl_user(p.name, repair=True)
        c.execute_command("ACL", "SETUSER", p.name, *p.rules())
        return {"message": f"Rules for {p.name} replaced.", "before": before}
    if isinstance(p, AclDelete):  # only takes rights away, so allowed before a re-save
        before = g.acl_user(p.name, repair=True)
        c.execute_command("ACL", "DELUSER", p.name)  # also closes its connections
        return {"message": f"User {p.name} deleted; its connections were closed.", "before": before}
    if isinstance(p, AclEnable):
        before = g.acl_user(p.name, repair=not p.enabled)
        c.execute_command("ACL", "SETUSER", p.name, "on" if p.enabled else "off")
        dropped = 0
        if not p.enabled:  # "off" stops new logins; existing connections are closed too
            dropped = int(c.execute_command("CLIENT", "KILL", "USER", p.name) or 0)
        msg = f"{p.name} {'enabled' if p.enabled else 'disabled'}"
        return {
            "message": msg + (f"; {dropped} connection(s) closed." if dropped else "."),
            "before": before,
        }
    if isinstance(p, AclSave):
        import redis

        try:
            c.execute_command("ACL", "SAVE")
        except redis.ResponseError as exc:
            msg = str(exc)
            if "not configured to use an ACL file" in msg:
                raise ProbeError(
                    "This server keeps its users in redis.conf, not an ACL file. DataCore doesn't"
                    " rewrite redis.conf: copy the users there by hand (ACL LIST shows them), or"
                    " switch the server to an ACL file (aclfile)."
                ) from None
            if "NOPERM" in msg or "no permissions" in msg.lower():
                raise ProbeError(
                    "The management login may not run ACL SAVE (it needs the acl|save command)."
                ) from None
            raise ProbeError(f"Redis refused ACL SAVE: {msg[:200]}") from None
        return {"message": "Users saved to the server's ACL file; they now survive a restart."}
    if isinstance(p, AclRotate):
        before = g.acl_user(p.name)
        password = generate_password()
        c.execute_command("ACL", "SETUSER", p.name, "resetpass", _hash(password))
        if p.disconnect:
            dropped = int(c.execute_command("CLIENT", "KILL", "USER", p.name) or 0)
            note = f"{dropped} open connection(s) closed."
        else:
            note = "existing connections stay open."
        return {
            "message": f"New password for {p.name}; {note}",
            "password": password,
            "before": before,
        }

    assert isinstance(p, _Key)
    g.writable()
    k = p.raw_key
    if isinstance(p, CreateKey):
        return _create(c, g, p, k)
    kind = g.key_type(k)
    if kind == "none":
        raise ProbeError("Key not found.")
    if op in _TYPE_OF and kind != _TYPE_OF[op]:
        raise ProbeError(f"The key is a {kind}, not a {_TYPE_OF[op]}.")
    pttl = c.pttl(k)
    ttl_before = pttl if pttl >= 0 else None

    if op == "delete_key":
        c.unlink(k)
        return {"message": "Key deleted.", "before": {"type": kind, "ttl_ms": ttl_before}}
    if isinstance(p, RenameKey):
        _bytes_ok(p.new_key, KEY_MAX, "new key")
        if not c.renamenx(k, p.new_key.encode()):
            raise ProbeError(f"{p.new_key!r} already exists; nothing was renamed.")
        return {"message": f"Renamed to {p.new_key}."}
    if isinstance(p, KeyTtl):
        if p.seconds is None:
            c.persist(k)
            return {"message": "TTL removed.", "before": {"ttl_ms": ttl_before}}
        c.expire(k, p.seconds)
        return {"message": f"Expires in {p.seconds} s.", "before": {"ttl_ms": ttl_before}}
    if isinstance(p, SetString):
        c.set(k, p.value.encode(), keepttl=True, xx=True)
        return {"message": "Value saved."}
    if isinstance(p, HashSet):
        new = c.hset(k, p.field, p.value)
        return {"message": "Field added." if new else "Field updated."}
    if isinstance(p, HashDelete):
        return {"message": "Field removed." if c.hdel(k, p.field) else "No such field."}
    if isinstance(p, ListPush):
        n = (c.lpushx if p.end == "head" else c.rpushx)(k, p.value)
        return {"message": f"Added; the list has {n} items."}
    if isinstance(p, ListSet):
        c.lset(k, p.index, p.value)
        return {"message": f"Item {p.index} replaced."}
    if isinstance(p, ListRemove):
        n = c.lrem(k, p.count, p.value)
        return {"message": f"{n} item(s) removed."}
    if op == "set_add":
        assert isinstance(p, SetMember)
        return {"message": "Member added." if c.sadd(k, p.member) else "Already a member."}
    if op == "set_remove":
        assert isinstance(p, SetMember)
        return {"message": "Member removed." if c.srem(k, p.member) else "Not a member."}
    if isinstance(p, ZsetAdd):
        new = c.zadd(k, {p.member: p.score})
        return {"message": "Member added." if new else "Score updated."}
    if op == "zset_remove":
        assert isinstance(p, SetMember)
        return {"message": "Member removed." if c.zrem(k, p.member) else "Not a member."}
    if isinstance(p, StreamAdd):
        entry = c.xadd(k, dict(p.fields), nomkstream=True)
        return {"message": f"Entry {_text(entry)} added."}
    if isinstance(p, StreamDelete):
        return {"message": "Entry deleted." if c.xdel(k, p.id) else "No such entry."}
    raise ProbeError("Unknown change.")


def _create(c: Any, g: _Guard, p: CreateKey, k: bytes) -> dict[str, Any]:
    ex = p.ttl_seconds
    if p.type == "string":
        assert p.value is not None
        if not c.set(k, p.value.encode(), nx=True, ex=ex):
            raise ProbeError("That key already exists.")
        return {"message": "String created."}
    if c.exists(k):
        raise ProbeError("That key already exists.")
    pipe = c.pipeline(transaction=True)
    if p.type == "hash":
        pipe.hset(k, p.field, p.value)
    elif p.type == "list":
        pipe.rpush(k, p.value)
    elif p.type == "set":
        pipe.sadd(k, p.field)
    elif p.type == "zset":
        pipe.zadd(k, {p.field: p.score})
    else:
        pipe.xadd(k, dict(p.fields or {}))
    if ex:
        pipe.expire(k, ex)
    pipe.execute()
    return {"message": f"{p.type.capitalize()} created."}


def audit_detail(op: str, raw: dict[str, Any]) -> dict[str, Any]:
    """The request for the audit log: key names shortened, values replaced by their size,
    never a password."""
    try:
        p = validate(op, raw)
    except ProbeError:
        return {"op": op}
    d: dict[str, Any] = {"op": op}
    for name, v in p.model_dump().items():
        if name in ("key", "key_hex"):
            continue
        if name in ("value", "member") and isinstance(v, str):
            d[f"{name}_bytes"] = len(v.encode())
        elif name == "fields" and isinstance(v, dict):
            d["field_names"] = [f[:100] for f in list(v)[:50]]
        elif isinstance(v, str) and len(v) > 100:
            d[name] = v[:100] + "…"
        elif v is not None:
            d[name] = v
    if isinstance(p, _Key):
        d["key"] = p.shown_key
    return d
