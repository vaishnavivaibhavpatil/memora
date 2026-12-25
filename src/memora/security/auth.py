"""FastMCP bearer token verifier and transport security checks."""

from __future__ import annotations

import ipaddress

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.auth import TokenVerifier

from memora.repositories.agents import InvalidAgentIdentity
from memora.security.identity import IdentityResolver, TransportMode


class MemoraTokenVerifier(TokenVerifier):
    """Verify HTTP bearer tokens against Memora's configured identity resolver."""

    def __init__(self, resolver: IdentityResolver) -> None:
        super().__init__()
        self._resolver = resolver

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            caller = self._resolver.resolve_http_token(token, operation="http.authenticate")
        except InvalidAgentIdentity:
            return None
        return AccessToken(
            token=token,
            client_id=str(caller.agent.id),
            subject=str(caller.agent.id),
            scopes=[],
            claims={
                "agent_name": caller.agent.name,
                "transport": "http",
            },
        )


def is_loopback_host(host: str) -> bool:
    """Return True if host refers to a local loopback interface."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_transport_security(
    *,
    transport: TransportMode,
    http_auth_token: str | None = None,
    agent_token: str | None = None,
    allow_agent_tokens_only: bool = False,
) -> None:
    """Fail closed if a transport lacks explicit identity/authentication configuration."""
    has_http_token = bool(http_auth_token and http_auth_token.strip())
    has_agent_token = bool(agent_token and agent_token.strip())

    if transport == "stdio":
        if not has_agent_token:
            raise ValueError(
                "STDIO transport requires a registered agent credential "
                "(set MEMORA_AGENT_TOKEN or pass --agent-token)."
            )
        return

    if not has_http_token and not allow_agent_tokens_only:
        raise ValueError(
            "HTTP transport requires explicit authentication configuration "
            "(set MEMORA_HTTP_AUTH_TOKEN or pass --http-auth-token)."
        )
    if has_http_token and not has_agent_token and not allow_agent_tokens_only:
        raise ValueError(
            "HTTP transport with MEMORA_HTTP_AUTH_TOKEN requires a bound agent identity "
            "(set MEMORA_AGENT_TOKEN or pass --agent-token)."
        )
