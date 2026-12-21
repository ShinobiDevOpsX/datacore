"""Grafana panel links (Phase 21, D-149).

An admin pastes the link of a Grafana panel ("Share" or "View panel"). Only the parts that
name the panel are kept: dashboard uid and slug, panel id, organization and dashboard
variables. The browser rebuilds the embed address from these and the configured Grafana
address, so a pasted link can never point the frame anywhere else."""

import re
from dataclasses import dataclass, field
from urllib.parse import SplitResult, parse_qsl, urlsplit

UID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SLUG = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
VAR_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")
PANEL = re.compile(r"^(?:panel-)?(\d{1,9})$")
MAX_VARS = 20
MAX_VALUES = 20
MAX_VALUE_LEN = 200


class PanelLinkError(ValueError):
    """The text is safe to show: it never echoes the pasted link."""


@dataclass
class PanelLink:
    dashboard_uid: str
    dashboard_slug: str
    panel_id: int
    org_id: int | None
    variables: dict[str, list[str]] = field(default_factory=dict)


def _origin(p: SplitResult) -> tuple[str, str, int]:
    scheme = p.scheme.lower()
    port = p.port or (443 if scheme == "https" else 80)  # .port raises ValueError if bad
    return scheme, (p.hostname or "").lower(), port


def parse_panel_link(url: str, grafana_url: str) -> PanelLink:
    """Parse a Grafana panel link that must start with `grafana_url`."""
    text = (url or "").strip()
    if not text or len(text) > 2000:
        raise PanelLinkError("Paste the link of a Grafana panel.")
    try:
        link, base = urlsplit(text), urlsplit(grafana_url)
        same = _origin(link) == _origin(base)
    except ValueError:
        raise PanelLinkError("That isn't a valid link.") from None
    if link.username or link.password:
        raise PanelLinkError("The link must not contain a login.")
    prefix = base.path.rstrip("/")
    if not same or not (link.path == prefix or link.path.startswith(prefix + "/")):
        raise PanelLinkError(
            "The link must start with the Grafana address DataCore is set up with."
        )
    rest = [s for s in link.path[len(prefix) :].split("/") if s]
    if len(rest) not in (2, 3) or rest[0] not in ("d", "d-solo") or not UID.match(rest[1]):
        raise PanelLinkError("That isn't a Grafana dashboard or panel link.")
    slug = rest[2] if len(rest) == 3 else "_"
    if not SLUG.match(slug):
        raise PanelLinkError("That isn't a Grafana dashboard or panel link.")

    panel: int | None = None
    org: int | None = None
    variables: dict[str, list[str]] = {}
    for key, value in parse_qsl(link.query, keep_blank_values=True):
        if key in ("viewPanel", "panelId", "editPanel"):
            m = PANEL.match(value)
            if not m:
                raise PanelLinkError("The panel number in the link isn't valid.")
            panel = int(m.group(1))
        elif key == "orgId":
            if not value.isdigit() or len(value) > 9:
                raise PanelLinkError("The organization number in the link isn't valid.")
            org = int(value)
        elif key.startswith("var-"):
            name = key[4:]
            if not VAR_NAME.match(name) or len(value) > MAX_VALUE_LEN:
                raise PanelLinkError("A dashboard variable in the link isn't valid.")
            values = variables.setdefault(name, [])
            if len(values) >= MAX_VALUES:
                raise PanelLinkError("A dashboard variable has too many values.")
            values.append(value)
            if len(variables) > MAX_VARS:
                raise PanelLinkError("The link has too many dashboard variables.")
        # from, to, refresh, theme and anything else are set by DataCore or dropped.
    if panel is None:
        raise PanelLinkError(
            "That's a dashboard link. Open the panel's menu in Grafana, choose View (or Share), "
            "and paste that link."
        )
    return PanelLink(rest[1], slug, panel, org, variables)
