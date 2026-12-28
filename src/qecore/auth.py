"""Who is using the dashboard: single sign-on through an authenticating proxy.

The dashboard does not speak OIDC or SAML itself. It sits behind a proxy that does (oauth2-proxy,
an AWS ALB with OIDC, Google IAP, Azure App Proxy...), which signs the person in with the
company's identity provider and passes who they are in headers. Configure it with:

    QE_AUTH=proxy
    QE_AUTH_PROXY_SECRET=...            # the proxy also sends X-QE-Proxy-Secret: <this>
    QE_AUTH_USER_HEADER=X-Forwarded-Email      (default)
    QE_AUTH_GROUPS_HEADER=X-Forwarded-Groups   (default; comma separated)

The shared secret is what makes the headers trustworthy: without it, anyone who can reach the
dashboard's port could send "X-Forwarded-Email: cfo@example.com". It is compared in constant time
and never logged.

Without QE_AUTH the dashboard serves 127.0.0.1 only, and decisions are recorded with the name the
person typed, marked "(unverified)" in the audit trail.
"""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Identity:
    user: str = ""
    groups: frozenset[str] = field(default_factory=frozenset)
    verified: bool = False

    def may_approve(self, approvers: list[str]) -> bool:
        """An empty list means anyone signed in. Entries are emails or group:<name>."""
        if not approvers:
            return True
        if not self.verified:
            return False
        for entry in approvers:
            if entry.startswith("group:") and entry[6:] in self.groups:
                return True
            if entry.lower() == self.user.lower():
                return True
        return False


@dataclass(frozen=True)
class AuthConfig:
    mode: str = "none"  # none or proxy
    secret: str = ""
    user_header: str = "X-Forwarded-Email"
    groups_header: str = "X-Forwarded-Groups"

    @classmethod
    def from_env(cls) -> AuthConfig:
        mode = os.getenv("QE_AUTH", "none").lower()
        if mode not in ("none", "proxy"):
            raise RuntimeError("QE_AUTH must be none or proxy")
        secret = os.getenv("QE_AUTH_PROXY_SECRET", "")
        if mode == "proxy" and len(secret) < 16:
            raise RuntimeError("QE_AUTH=proxy needs QE_AUTH_PROXY_SECRET of 16+ characters")
        return cls(
            mode,
            secret,
            os.getenv("QE_AUTH_USER_HEADER", cls.user_header),
            os.getenv("QE_AUTH_GROUPS_HEADER", cls.groups_header),
        )

    def __repr__(self) -> str:
        return f"AuthConfig(mode={self.mode!r})"

    def identify(self, headers: dict[str, str]) -> Identity | None:
        """The person behind a request, or None when proxy mode is on and the request did not
        come through the proxy (wrong or missing secret, or no user)."""
        if self.mode == "none":
            return Identity()
        given = headers.get("x-qe-proxy-secret", "")
        if not hmac.compare_digest(given.encode(), self.secret.encode()):
            return None
        user = headers.get(self.user_header.lower(), "").strip()
        if not user:
            return None
        groups = {g.strip() for g in headers.get(self.groups_header.lower(), "").split(",")}
        return Identity(user, frozenset(g for g in groups if g), True)
