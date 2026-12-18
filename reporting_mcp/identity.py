import asyncio
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

SCOPE = "Reports.Read"


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    api_id: str
    client_id: str
    user_id: str
    resource: str

    @classmethod
    def from_environment(cls):
        def identifier(key):
            return str(UUID(os.environ[key]))

        resource = os.environ["MCP_RESOURCE_URL"]
        url = urlsplit(resource)
        if (
            url.scheme != "https"
            or not url.hostname
            or resource != f"https://{url.hostname}/mcp"
        ):
            raise ValueError("MCP_RESOURCE_URL muss die Form https://host/mcp haben.")
        return cls(
            identifier("MCP_TENANT_ID"),
            identifier("MCP_API_ID"),
            identifier("MCP_CLIENT_ID"),
            identifier("MCP_USER_ID"),
            resource,
        )

    @property
    def authority(self):
        return f"https://login.microsoftonline.com/{self.tenant_id}"

    @property
    def scope(self):
        return f"{self.resource}/{SCOPE}"

    def auth_settings(self):
        return AuthSettings(
            issuer_url=f"{self.authority}/oauth21/2026-08",
            resource_server_url=self.resource,
            validate_token_resource=True,
            required_scopes=[self.scope],
        )


class EntraVerifier:
    def __init__(self, identity: Identity):
        self.identity = identity
        self.keys = jwt.PyJWKClient(
            f"{identity.authority}/discovery/v2.0/keys", timeout=4
        )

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
            ):
                return None
            return AccessToken(
                token=token,
                client_id=identity.client_id,
                subject=identity.user_id,
                expires_at=claims["exp"],
                scopes=[identity.scope],
                resource=identity.resource,
            )
        except (jwt.PyJWTError, OSError, TypeError, ValueError, OverflowError):
            return None
