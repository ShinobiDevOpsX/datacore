"""Grafana panel links (Phase 21, D-149)."""

import pytest

from app.modules.monitoring.grafana import PanelLinkError, parse_panel_link

BASE = "https://grafana.example.test"


def test_view_panel_link() -> None:
    p = parse_panel_link(
        f"{BASE}/d/abc-123/postgres-overview?orgId=1&from=now-6h&to=now&var-instance=pg1"
        "&var-db=a&var-db=b&viewPanel=panel-12&refresh=5s",
        BASE,
    )
    assert (p.dashboard_uid, p.dashboard_slug, p.panel_id, p.org_id) == (
        "abc-123",
        "postgres-overview",
        12,
        1,
    )
    assert p.variables == {"instance": ["pg1"], "db": ["a", "b"]}


def test_solo_and_sub_path() -> None:
    base = "https://ops.example.test/grafana"
    p = parse_panel_link(f"{base}/d-solo/U1/x?panelId=3", base + "/")
    assert (p.dashboard_uid, p.panel_id, p.org_id, p.variables) == ("U1", 3, None, {})
    # No slug: Grafana accepts any slug, so one is filled in.
    assert parse_panel_link(f"{BASE}/d/U2?viewPanel=4", BASE).dashboard_slug == "_"
    # The default port counts as the same origin.
    assert (
        parse_panel_link("https://grafana.example.test:443/d/U/s?viewPanel=1", BASE).panel_id == 1
    )


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", "Paste"),
        ("https://evil.example.test/d/U/s?viewPanel=1", "must start with"),
        ("http://grafana.example.test/d/U/s?viewPanel=1", "must start with"),
        ("https://grafana.example.test:8443/d/U/s?viewPanel=1", "must start with"),
        ("https://grafana.example.test.evil.test/d/U/s?viewPanel=1", "must start with"),
        ("https://user:pw@grafana.example.test/d/U/s?viewPanel=1", "login"),
        ("https://grafana.example.test/d/U/s", "dashboard link"),
        ("https://grafana.example.test/d/U/s?viewPanel=abc", "panel number"),
        ("https://grafana.example.test/d/U/s?viewPanel=1&orgId=x", "organization"),
        ("https://grafana.example.test/explore?viewPanel=1", "isn't a Grafana"),
        ("https://grafana.example.test/d/U%22onload/s?viewPanel=1", "isn't a Grafana"),
        ("https://grafana.example.test/d/U/s/extra?viewPanel=1", "isn't a Grafana"),
        ("https://grafana.example.test/d/U/s?viewPanel=1&var-a%20b=1", "variable"),
        ("https://grafana.example.test/d/U/s?viewPanel=1&var-a=" + "x" * 201, "variable"),
        ("javascript:alert(1)", "must start with"),
    ],
)
def test_refused(url: str, message: str) -> None:
    with pytest.raises(PanelLinkError) as exc:
        parse_panel_link(url, BASE)
    assert message in str(exc.value)
    assert "evil" not in str(exc.value)  # never echoes the link


def test_prefix_must_be_a_path_segment() -> None:
    with pytest.raises(PanelLinkError):
        parse_panel_link(
            "https://ops.example.test/grafanax/d/U/s?viewPanel=1",
            "https://ops.example.test/grafana",
        )


def test_limits() -> None:
    many = "&".join(f"var-v{i}=1" for i in range(21))
    with pytest.raises(PanelLinkError, match="too many dashboard variables"):
        parse_panel_link(f"{BASE}/d/U/s?viewPanel=1&{many}", BASE)
    values = "&".join("var-v=1" for _ in range(21))
    with pytest.raises(PanelLinkError, match="too many values"):
        parse_panel_link(f"{BASE}/d/U/s?viewPanel=1&{values}", BASE)
