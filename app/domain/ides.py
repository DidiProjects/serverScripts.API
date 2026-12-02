"""The IDEs a session can open, as the portal lists them. `available` is what the hub can start
today: an IDE whose image is not ready yet is listed as coming."""

from app.domain.schemas.me import IdeOption

CATALOG = (
    IdeOption(id="jupyter", name="JupyterLab", available=True),
    IdeOption(id="rstudio", name="RStudio", available=True),
    IdeOption(id="vscode", name="VS Code", available=True),
    IdeOption(id="terminal", name="Terminal", available=True),
)
