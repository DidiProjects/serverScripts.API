"""Package names per runtime, as the platform's installer accepts them (INFRA
images/ide-common/exec_prep.py): checked when a list is saved, so a list never carries something
an installer would read as an option. R takes no version pin (install.packages from the P3M
mirror); Python pins with == ~= >= <= !=, npm with @."""

import re

NAMES = {
    "r": re.compile(r"^[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]$"),
    "python": re.compile(
        r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?((==|~=|>=|<=|!=)[A-Za-z0-9.*+!-]+)?$"
    ),
    "node": re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*(@[A-Za-z0-9.^~*+-]+)?$"),
}
MAX_PER_RUNTIME = 200


def invalid_names(runtime: str, packages: list[str]) -> list[str]:
    return [name for name in packages if not NAMES[runtime].match(name)]


def normalized(packages: list[str]) -> list[str]:
    """Without blanks and repeats, in the order given."""
    return list(dict.fromkeys(name.strip() for name in packages if name.strip()))
