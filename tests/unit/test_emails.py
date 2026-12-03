"""E-mail templates (roadmap 5.5): every kind renders with its values only, in text and HTML, and
no template has a place for a file name."""

import pytest

from app.services.emails import KINDS, placeholders, render

# Every value a template may ask for: facts about sessions and projects, never files; `link` is
# the platform's own page (an invitation), and only an https address.
ALLOWED = {"project", "time", "date_time", "minutes", "reason", "packages", "days", "by", "link"}
SAMPLE = {
    "project": "Painel <vendas>",
    "time": "14:30",
    "date_time": "05/12 às 14:30",
    "minutes": 30,
    "reason": "o tempo pedido acabou",
    "packages": "dplyr (r), torch (python)",
    "days": 7,
    "by": "Ana",
    "link": "https://web.test/scripts/convite#abc",
}


@pytest.mark.parametrize("kind", KINDS)
def test_every_template_renders_with_facts_only(kind):
    names = placeholders(kind)
    assert names <= ALLOWED, names - ALLOWED
    email = render(kind, **{name: SAMPLE[name] for name in names})
    assert email.subject and "\n" not in email.subject and "$" not in email.subject
    assert "Painel <vendas>" in email.text and "$" not in email.text
    assert "Painel &lt;vendas&gt;" in email.html and "<vendas>" not in email.html
    assert email.html.startswith("<!doctype html>")


def test_values_must_match_the_template_and_paths_are_refused():
    with pytest.raises(ValueError):
        render("session_ended", project="Painel")
    with pytest.raises(ValueError):
        render("session_ended", project="Painel", reason="x", path="dados/vendas.csv")
    for path in ("dados/vendas.csv", r"C:\dados", "/srv/exec"):
        with pytest.raises(ValueError):
            render("session_ended", project=path, reason="x")
    with pytest.raises(ValueError):
        render("unknown")


def test_the_link_is_only_an_https_address():
    values = {"project": "Painel", "by": "Ana", "days": 7}
    for link in (
        "dados/vendas.csv",
        "http://web.test/convite",
        "javascript:alert(1)",
        'https://x" onclick="y',
    ):
        with pytest.raises(ValueError):
            render("project_invite", link=link, **values)
    email = render("project_invite", link="https://web.test/scripts/convite#t0k3n", **values)
    assert "https://web.test/scripts/convite#t0k3n" in email.text
