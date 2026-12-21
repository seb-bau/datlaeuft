import asyncio
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

SCOPE = "Reports.Read"
DETAIL_SCOPE = "Details.Read"
WRITE_SCOPE = "Inspections.Write"


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    api_id: str
    client_id: str
    user_id: str
    resource: str
    details: bool = False
    group_id: str | None = None
    inspections: bool = False

    def __post_init__(self):
        if self.inspections and not (self.details and self.group_id):
            raise ValueError("Verkehrssicherung benötigt den Detailmodus und eine Entra-Gruppe.")

    @classmethod
    def from_environment(cls):
        def identifier(key):
            return str(UUID(os.environ[key]))

        resource = os.environ["MCP_RESOURCE_URL"]
        url = urlsplit(resource)
        if url.scheme != "https" or not url.hostname or resource != f"https://{url.hostname}/mcp":
            raise ValueError("MCP_RESOURCE_URL muss die Form https://host/mcp haben.")
        mode = os.environ.get("MCP_ENABLE_DETAILS", "0")
        if mode not in {"0", "1"}:
            raise ValueError("MCP_ENABLE_DETAILS muss 0 oder 1 sein.")
        group = os.environ.get("MCP_ALLOWED_GROUP_ID", "").strip()
        if mode == "1" and not group:
            raise ValueError("MCP_ALLOWED_GROUP_ID muss eine Gruppen-ID oder none sein.")
        inspections = os.environ.get("MCP_ENABLE_INSPECTIONS", "0")
        if inspections not in {"0", "1"}:
            raise ValueError("MCP_ENABLE_INSPECTIONS muss 0 oder 1 sein.")
        return cls(
            identifier("MCP_TENANT_ID"),
            identifier("MCP_API_ID"),
            identifier("MCP_CLIENT_ID"),
            identifier("MCP_USER_ID"),
            resource,
            details=mode == "1",
            group_id=str(UUID(group)) if mode == "1" and group != "none" else None,
            inspections=inspections == "1",
        )

    @property
    def authority(self):
        return f"https://login.microsoftonline.com/{self.tenant_id}"

    @property
    def scope(self):
        return f"{self.resource}/{SCOPE}"

    @property
    def scopes(self):
        return [self.scope, f"{self.resource}/{DETAIL_SCOPE}"] if self.details else [self.scope]

    @property
    def write_scope(self):
        return f"{self.resource}/{WRITE_SCOPE}"

    def authorization_scopes(self, *, write=False):
        scopes = self.scopes
        if write and self.inspections:
            scopes.append(self.write_scope)
        return [*scopes, "offline_access"]

    def auth_settings(self):
        return AuthSettings(
            issuer_url=f"{self.authority}/oauth21/2026-08",
            resource_server_url=self.resource,
            validate_token_resource=True,
            required_scopes=self.scopes,
        )


class EntraVerifier:
    def __init__(self, identity: Identity):
        self.identity = identity
        self.keys = jwt.PyJWKClient(f"{identity.authority}/discovery/v2.0/keys", timeout=4)

    async def verify_token(self, token: str) -> AccessToken | None:
        identity = self.identity
        try:
            header = jwt.get_unverified_header(token)
            if (
                header.get("alg") != "RS256"
                or not isinstance(header.get("kid"), str)
                or not header["kid"]
            ):
                return None
            key = await asyncio.to_thread(self.keys.get_signing_key, header["kid"])
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=f"{identity.authority}/v2.0",
                audience=identity.api_id,
                options={"require": ["exp", "nbf", "iat"], "strict_aud": True},
            )
            if (
                claims.get("ver") != "2.0"
                or claims.get("tid") != identity.tenant_id
                or claims.get("azp") != identity.client_id
                or claims.get("oid") != identity.user_id
                or not isinstance(claims.get("scp"), str)
                or SCOPE not in claims["scp"].split()
                or (identity.details and DETAIL_SCOPE not in claims["scp"].split())
            ):
                return None
            if identity.details and identity.group_id:
                groups = claims.get("groups")
                if not isinstance(groups, list) or identity.group_id not in groups:
                    return None
            scopes = identity.scopes
            if identity.inspections and WRITE_SCOPE in claims["scp"].split():
                scopes.append(identity.write_scope)
            return AccessToken(
                token=token,
                client_id=identity.client_id,
                subject=identity.user_id,
                expires_at=claims["exp"],
                scopes=scopes,
                resource=identity.resource,
            )
        except (jwt.PyJWTError, OSError, TypeError, ValueError, OverflowError):
            return None
