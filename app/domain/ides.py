"""The IDEs a session can open, as the portal lists them. `available` is what the hub can start
today; the terminal session is planned (INFRA docs/plano/UX-SERVIDOR.md, 4.1) and shows as
coming until its image exists."""

from app.domain.schemas.me import IdeOption

CATALOG = (
    IdeOption(id="jupyter", name="JupyterLab", available=True),
    IdeOption(id="rstudio", name="RStudio", available=True),
    IdeOption(id="vscode", name="VS Code", available=True),
    IdeOption(id="terminal", name="Terminal", available=False),
)
