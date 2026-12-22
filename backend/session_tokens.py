"""Translate between persistent platform credential references and worker inputs."""

from hashlib import sha256


class MissingSessionToken(Exception):
    def __init__(self):
        super().__init__("该会话原用的 CTF2 Token 已不在配置中，请重新添加原 Token 后重试。")


def token_ref(token: str) -> str:
    # Platform credentials are opaque random tokens. Pool positions change on removal.
    return sha256(b"odele/ctf2/v1\0" + token.encode("utf-8")).hexdigest()


def replace_tokens(spec: dict) -> None:
    """Normalize a private copy of a spec. Never retain the original pool."""
    primary = spec.pop("ctf2_token", None)
    if isinstance(primary, str) and primary:
        spec["ctf2_token_ref"] = token_ref(primary)
    backups = spec.pop("tokens", None)
    if isinstance(backups, list):
        spec["token_refs"] = [token_ref(t) for t in backups if isinstance(t, str) and t]


class TokenPool:
    def __init__(self, tokens: list[str]):
        self._entries = {token_ref(t): (i, t) for i, t in enumerate(tokens)}

    def lookup(self, ref: str | None) -> str | None:
        entry = self._entries.get(ref) if isinstance(ref, str) else None
        return entry[1] if entry else None

    def index(self, ref: str) -> int | None:
        entry = self._entries.get(ref) if isinstance(ref, str) else None
        return entry[0] if entry else None

    def for_worker(self, spec: dict) -> dict:
        """Only rehydrate the original selection, in its original order."""
        result = {}
        if "ctf2_token_ref" in spec:
            ref = spec["ctf2_token_ref"]
            primary = self.lookup(ref)
            if not primary:
                raise MissingSessionToken()
            result["ctf2_token"] = primary
            result["token_index"] = self.index(ref)
        if "token_refs" in spec:
            result["tokens"] = [t for ref in spec["token_refs"] if (t := self.lookup(ref))]
        return result
