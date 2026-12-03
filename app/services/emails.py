"""The e-mails people get (INTEGRACOES.md, section 7): one template per kind in
app/templates/email/, <name>.txt (subject, a blank line, the text) and <name>.html, in Portuguese.

A template takes only the values its placeholders name, all of them plain facts about the session
or the project (names of projects and packages, times, minutes, reasons): no template has a place
for a file name, and a value that looks like a path is refused, so none reaches an e-mail.
"""

import html
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from string import Template

FOLDER = Path(__file__).resolve().parent.parent / "templates" / "email"
KINDS = (
    "session_ready",
    "estimate_earlier",
    "session_ending",
    "idle_warning",
    "session_ended",
    "prep_failed",
    "retention_warning",
    "project_closed",
    "project_invite",
)
# The reasons a session ends (session_state.EndReason), as people read them.
END_REASONS = {
    "time_limit": "o tempo pedido acabou",
    "idle": "ficou sem uso por tempo demais",
    "admin": "o administrador a encerrou",
    "failed": "houve uma falha na plataforma",
    "project_closed": "o projeto foi encerrado",
}
# A slash between non-digits ("dados/vendas.csv") or a backslash; dates ("05/12") pass.
_PATH = re.compile(r"\\|[^\d\s]/|/[^\d\s]")


# The one value that is an address: `link`, the platform's own page (an invitation).
_LINK = re.compile(r"https://[^\s<>\"']+")


@dataclass(frozen=True)
class Email:
    subject: str
    text: str
    html: str


@cache
def _load(kind: str) -> tuple[Template, Template, Template]:
    subject, _, text = (FOLDER / f"{kind}.txt").read_text(encoding="utf-8").partition("\n\n")
    page = (FOLDER / f"{kind}.html").read_text(encoding="utf-8")
    return Template(subject.strip()), Template(text), Template(page)


def placeholders(kind: str) -> set[str]:
    return {name for template in _load(kind) for name in template.get_identifiers()}


def render(kind: str, **values: object) -> Email:
    """Every placeholder must be given and nothing else; KeyError or ValueError otherwise."""
    if kind not in KINDS:
        raise ValueError(f"unknown e-mail {kind}")
    expected = placeholders(kind)
    if set(values) != expected:
        raise ValueError(f"{kind} takes {sorted(expected)}")
    plain = {key: str(value) for key, value in values.items()}
    if "link" in plain and not _LINK.fullmatch(plain["link"]):
        raise ValueError(f"{kind}: the link is not an https address")
    if any(_PATH.search(value) for key, value in plain.items() if key != "link"):
        raise ValueError(f"{kind}: a value looks like a path")
    subject, text, page = _load(kind)
    escaped = {key: html.escape(value) for key, value in plain.items()}
    return Email(subject.substitute(plain), text.substitute(plain), page.substitute(escaped))
