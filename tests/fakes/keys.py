import secrets

from app.integrations.openbao.client import KeyStoreError


class FakeKeyStore:
    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    async def get(self, slug: str) -> str | None:
        return self.keys.get(slug)

    async def create(self, slug: str) -> str:
        if slug in self.keys:
            raise KeyStoreError("openbao write answered 400")
        self.keys[slug] = secrets.token_hex(32)
        return self.keys[slug]

    async def destroy(self, slug: str) -> None:
        self.keys.pop(slug, None)
