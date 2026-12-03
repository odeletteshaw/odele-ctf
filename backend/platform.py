"""CTF2 platform client — backed by the platform's MCP server (Streamable HTTP).

The controller calls the same methods as before; each maps to one MCP tool. Auth is
`Authorization: Bearer <CTF2_AGENT_TOKEN>`; tokens live in the console DB (Settings page).
Business errors (MCP isError=true) become PlatformError, preserving retryable /
retry_after_ms / hint from the tool's error payload. Attachment downloads still use plain
HTTP against the signed URL the MCP tool returns.
"""

import os

import httpx

from backend.mcp_client import McpError, get_client
from backend.settings import settings

DEFAULT_BASE = "https://ctf2.dasctf.com"


def list_tokens() -> list[str]:
    """CTF2 agent tokens: the DB-configured list, or the .env/environment fallback."""
    return settings.tokens()


class PlatformError(Exception):
    def __init__(self, code, message, retryable=False, retry_after_ms=None, hint=None,
                 status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after_ms = retry_after_ms
        self.hint = hint
        self.status = status


class PlatformClient:
    def __init__(self, token: str | None = None, base: str | None = None):
        tokens = list_tokens()
        self.token = token or os.environ.get("CTF2_AGENT_TOKEN") or (tokens[0] if tokens else None)
        if not self.token:
            raise RuntimeError("no CTF2 agent token set (add CTF2_AGENT_TOKEN_0 to .env)")
        self.mcp = get_client(self.token)

    def close(self) -> None:
        # The MCP session is cached per token; nothing to tear down per PlatformClient.
        pass

    def _call(self, tool: str, args: dict) -> dict:
        try:
            return self.mcp.call(tool, args)
        except McpError as e:
            raise PlatformError(
                code=e.code, message=e.message,
                retryable=bool(e.extra.get("retryable", False)),
                retry_after_ms=e.extra.get("retry_after_ms"),
                hint=e.extra.get("hint"),
            ) from e

    # --- agent identity / discovery ----------------------------------------
    def whoami(self) -> dict:
        return self._call("ctf2_agent_whoami", {})

    def next_challenges(self, limit: int = 1, category: str | None = None,
                        source: str = "practice", difficulty: str | None = None) -> dict:
        args: dict = {"limit": limit, "source": source}
        if category:
            args["category"] = category
        if difficulty:
            args["difficulty"] = difficulty
        return self._call("ctf2_agent_next_challenges", args)

    # --- practice ----------------------------------------------------------
    def list_challenges(self, ground_id, **params) -> dict:
        return self._call("ctf2_list_practice_challenges",
                          {"practice_ground_id": ground_id, **params})

    def get_challenge(self, ground_id, challenge_id) -> dict:
        return self._call("ctf2_get_practice_challenge",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id})

    def get_attachment_url(self, ground_id, challenge_id, file_id) -> str:
        data = self._call("ctf2_get_attachment_url",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id,
                           "file_id": file_id})
        if isinstance(data, dict) and "url" in data:
            return data["url"]
        if isinstance(data, str):
            return data
        raise PlatformError("invalid_response", f"unexpected attachment response: {data!r}")

    def download_attachment(self, ground_id, challenge_id, file_id, dest_dir) -> str:
        """Download an attachment into dest_dir; returns the saved file path."""
        url = self.get_attachment_url(ground_id, challenge_id, file_id)
        resp = httpx.get(url, follow_redirects=True, timeout=180)
        resp.raise_for_status()
        name = file_id
        cd = resp.headers.get("content-disposition", "")
        if "filename=" in cd:
            name = cd.split("filename=", 1)[1].strip('";')
        path = os.path.join(dest_dir, name)
        with open(path, "wb") as f:
            f.write(resp.content)
        return path

    # --- environment (container challenges) ---------------------------------
    def get_environment(self, ground_id, challenge_id) -> dict:
        return self._call("ctf2_get_environment",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id})

    def start_environment(self, ground_id, challenge_id) -> dict:
        return self._call("ctf2_start_challenge_environment",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id})

    def delete_environment(self, ground_id, challenge_id) -> dict:
        return self._call("ctf2_user_delete_practice_id_challenges_challengeid_environment",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id})

    def extend_environment(self, ground_id, challenge_id) -> dict:
        return self._call("ctf2_extend_environment",
                          {"practice_ground_id": ground_id, "challenge_id": challenge_id})

    # --- submit / notes ----------------------------------------------------
    def submit_flag(self, ground_id, challenge_id, flag: str, sub_flag_id=None) -> dict:
        body = {"practice_ground_id": ground_id, "challenge_id": challenge_id,
                "flag": flag, "confirmation": True}
        if sub_flag_id is not None:
            body["sub_flag_id"] = sub_flag_id
        return self._call("ctf2_submit_flag", body)

    def log_note(self, challenge_id: str, kind: str, content: str) -> dict:
        return self._call("ctf2_agent_log_note",
                          {"challenge_id": challenge_id, "kind": kind, "content": content})
