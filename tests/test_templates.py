"""Statické kontroly Liquid šablon (bez Liquid enginu): existence, title bar, jen známé proměnné."""

import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).parent.parent / "templates"
LAYOUTS = ["full", "half_horizontal", "half_vertical", "quadrant"]
# kořenové proměnné z payloadu + smyčkové/lokální proměnné použité v šablonách (first = assign)
ALLOWED_ROOTS = {"updated", "weather", "kick", "twitch", "item", "day", "forloop", "first", "fw", "host", "date", "countdowns", "event", "battery_percent", "saving", "hour", "location", "alert", "panels", "panel", "sec", "streams", "layout", "agenda", "ev", "lastday", "reminders", "prio", "rem"}
VAR_RE = re.compile(r"{{\s*([a-zA-Z_]\w*)")
TAG_VAR_RE = re.compile(r"{%\s*(?:if|unless|elsif|for\s+\w+\s+in)\s+([a-zA-Z_]\w*)")


@pytest.mark.parametrize("layout", LAYOUTS)
def test_template_exists_and_shows_updated_time(layout):
    src = (TEMPLATES / f"{layout}.liquid").read_text(encoding="utf-8")
    assert "{{ updated }}" in src  # čas aktualizace musí být vidět (title bar nebo vlastní hlavička)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_template_uses_only_payload_variables(layout):
    src = (TEMPLATES / f"{layout}.liquid").read_text(encoding="utf-8")
    roots = set(VAR_RE.findall(src)) | set(TAG_VAR_RE.findall(src))
    assert roots <= ALLOWED_ROOTS, roots - ALLOWED_ROOTS


def test_shell_fallback_css_covers_every_structural_class_the_templates_use():
    """Kdyby se framework CSS nenačetl (pomalá síť), sloupce/flex drží z FALLBACK_CSS v shellu."""
    from musthave.screen import FALLBACK_CSS

    used = set()
    for layout in LAYOUTS:
        used |= set(re.findall(r'class="([^"]*)"', (TEMPLATES / f"{layout}.liquid").read_text(encoding="utf-8")))
    classes = {c for cls in used for c in cls.split() if c in ("layout", "layout--col", "columns", "column", "flex", "flex--col")}
    for cls in classes:
        assert re.search(rf"\.mh[ .]{'' if cls == 'layout' else ''}.*{re.escape(cls)}", FALLBACK_CSS), cls
    assert re.search(r"\.mh \.columns \{[^}]*display: flex", FALLBACK_CSS) and re.search(r"\.mh \.column \{[^}]*flex: 1 1 0", FALLBACK_CSS)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_template_has_no_emoji(layout):
    src = (TEMPLATES / f"{layout}.liquid").read_text(encoding="utf-8")
    assert not re.search(r"[\U0001F300-\U0001FAFF☀-➿]", src)


@pytest.mark.parametrize("layout", ["full", "half_horizontal", "half_vertical"])
def test_template_shows_countdowns(layout):
    src = (TEMPLATES / f"{layout}.liquid").read_text(encoding="utf-8")
    assert "for event in countdowns" in src


SCENARIOS = sorted((TEMPLATES.parent / "preview" / "scenarios").glob("*.json"))


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda p: p.stem)
def test_every_scenario_renders_in_every_layout(layout, scenario):
    """Skutečný Liquid render: chyba v šabloně jinak zmrazí obrazovku na posledním snímku (serve drží last frame)."""
    pytest.importorskip("liquid")
    import json

    from musthave.screen import render_markup

    assert render_markup(json.loads(scenario.read_text(encoding="utf-8")), layout).strip()


@pytest.mark.parametrize("alert, expected, high", [
    ({"ok": False, "src": "ČHMÚ"}, "Výstrahy ČHMÚ nedostupné", False),          # výpadek ČHMÚ: pruh bez `level`
    ({"ok": True, "count": 0, "src": "ČHMÚ"}, "Bez platné výstrahy", False),     # show_none: pruh bez `level`
    ({"ok": True, "count": 1, "level": 2, "label": "nízký", "event": "Mráz", "valid": "do 10:00", "src": "ČHMÚ"}, "Mráz", False),
    ({"ok": True, "count": 1, "level": 3, "label": "vysoký", "event": "Vichřice", "valid": "do 10:00", "src": "ČHMÚ"}, "Vichřice", True),
])
def test_alert_strip_without_level_does_not_break_the_render(alert, expected, high):
    """python-liquid 2.3.1 na `nil >= 3` vyhazuje LiquidTypeError; pruh bez úrovně nesmí shodit celý render."""
    pytest.importorskip("liquid")
    import json

    from musthave.screen import render_markup

    payload = json.loads((TEMPLATES.parent / "preview" / "scenarios" / "default.json").read_text(encoding="utf-8"))
    html = render_markup({**payload, "alert": alert}, "full")
    assert expected in html
    assert ('class="mh-alert mh-alert--high"' in html) is high
