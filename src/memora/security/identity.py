"""Caller identity resolution for local STDIO and authenticated Streamable HTTP transports."""

from __future__ import annotations

import hmac
from typing import Literal

from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel, ConfigDict, Field

from memora.database.connection import Database
from memora.models.memory import Agent
from memora.repositories.agents import AgentRepository, InvalidAgentIdentity
from memora.security.audit import record_auth_failure

TransportMode = Literal["stdio", "http"]


class CallerIdentity(BaseModel):
    """Resolved authenticated caller identity. Credentials are excluded from serialization."""

    model_config = ConfigDict(frozen=True)

    agent: Agent
    credential: str = Field(repr=False, exclude=True)
    transport: TransportMode


class IdentityResolver:
    """Resolve authenticated caller identities from transport context, never tool payloads."""

    def __init__(
        self,
        database: Database,
        *,
        transport: TransportMode = "stdio",
        local_agent_token: str | None = None,
        http_auth_token: str | None = None,
    ) -> None:
        self.database = database
        self.agents = AgentRepository(database)
        self.transport = transport
        self._local_agent_token = (
            local_agent_token.strip() if local_agent_token and local_agent_token.strip() else None
        )
        self._http_auth_token = (
            http_auth_token.strip() if http_auth_token and http_auth_token.strip() else None
        )

    def resolve_stdio(self, *, operation: str | None = None) -> CallerIdentity:
        if not self._local_agent_token:
            record_auth_failure(
                self.database,
                transport="stdio",
                reason="missing_local_agent_token",
                operation=operation,
            )
            raise InvalidAgentIdentity(
                "No local agent credential is configured. Set MEMORA_AGENT_TOKEN or pass "
                "--agent-token with a registered agent credential."
            )
        try:
            agent = self.agents.resolve_identity(self._local_agent_token)
        except InvalidAgentIdentity:
            record_auth_failure(
                self.database,
                transport="stdio",
                reason="invalid_local_agent_token",
                operation=operation,
            )
            raise
        return CallerIdentity(agent=agent, credential=self._local_agent_token, transport="stdio")

    def resolve_http_token(
        self,
        bearer_token: str | None,
        *,
        operation: str | None = None,
        record_failure: bool = True,
    ) -> CallerIdentity:
        candidate = bearer_token.strip() if bearer_token else ""
        if not candidate:
            if record_failure:
                record_auth_failure(
                    self.database,
                    transport="http",
                    reason="missing_bearer_token",
                    operation=operation,
                )
            raise InvalidAgentIdentity("Bearer token authentication is required")

        # If a server HTTP transport token is configured and matched, bind to the
        # explicitly configured local agent credential (never an anonymous/admin fallback).
        if self._http_auth_token and hmac.compare_digest(candidate, self._http_auth_token):
            if not self._local_agent_token:
                if record_failure:
                    record_auth_failure(
                        self.database,
                        transport="http",
                        reason="no_bound_agent_identity",
                        operation=operation,
                    )
                raise InvalidAgentIdentity(
                    "HTTP auth token matched, but no agent identity is configured "
                    "(set MEMORA_AGENT_TOKEN)."
                )
            try:
                agent = self.agents.resolve_identity(self._local_agent_token)
            except InvalidAgentIdentity:
                if record_failure:
                    record_auth_failure(
                        self.database,
                        transport="http",
                        reason="invalid_bound_agent_identity",
                        operation=operation,
                    )
                raise
            return CallerIdentity(agent=agent, credential=self._local_agent_token, transport="http")

        # Otherwise allow direct per-agent registered credential bearer tokens.
        try:
            agent = self.agents.resolve_identity(candidate)
        except InvalidAgentIdentity:
            if record_failure:
                record_auth_failure(
                    self.database,
                    transport="http",
                    reason="invalid_bearer_token",
                    operation=operation,
                )
            raise
        return CallerIdentity(agent=agent, credential=candidate, transport="http")

    def resolve_current(self, *, operation: str | None = None) -> CallerIdentity:
        """Resolve the caller for the currently executing MCP tool or resource."""
        if self.transport == "http":
            access_token = get_access_token()
            if access_token is None:
                record_auth_failure(
                    self.database,
                    transport="http",
                    reason="missing_access_context",
                    operation=operation,
                )
                raise InvalidAgentIdentity("Authenticated HTTP bearer token is required")
            return self.resolve_http_token(access_token.token, operation=operation)
        return self.resolve_stdio(operation=operation)
