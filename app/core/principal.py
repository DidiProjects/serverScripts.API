"""Who is calling (docs/ARQUITETURA.md, section 4.1). Routes ask for what they need through the
dependencies in app/api/v1/dependencies.py; nothing else reads tokens."""

from dataclasses import dataclass, field

# The mirror groups the API keeps in authentik for the node's sssd (services/projects.py). They
# say nothing to the API: who is in a project is in its database.
PROJECT_GROUP_PREFIX = "exec-proj-"


@dataclass(frozen=True)
class Person:
    username: str
    display_name: str | None
    email: str | None
    groups: frozenset[str] = field(default_factory=frozenset)
    mfa: bool = False
    is_admin: bool = False
    # May use the Servidor: the access group in the token (config USER_GROUP).
    is_user: bool = False
    # The active projects the person is a member of, from the database at the request
    # (dependencies.current_person), never from the token.
    projects: frozenset[str] = field(default_factory=frozenset)

    @property
    def project_slugs(self) -> frozenset[str]:
        return self.projects

    def is_member(self, slug: str) -> bool:
        return slug in self.project_slugs

    @property
    def log_name(self) -> str:
        return self.username


@dataclass(frozen=True)
class ServiceClient:
    client_id: str
    scopes: frozenset[str] = field(default_factory=frozenset)

    @property
    def log_name(self) -> str:
        return f"client:{self.client_id}"


@dataclass(frozen=True)
class Internal:
    source: str

    @property
    def log_name(self) -> str:
        return f"internal:{self.source}"


Principal = Person | ServiceClient | Internal
