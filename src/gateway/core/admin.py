"""Admin credential verification shared by Gateway management routes."""

from __future__ import annotations

import secrets

from ai_routing_shared.exceptions import AuthorisationError

from .config import GatewaySettings


def require_admin_key(provided: str | None, settings: GatewaySettings) -> None:
    """Validate an admin key without exposing comparison details."""

    if not provided or not secrets.compare_digest(provided, settings.admin_api_key):
        raise AuthorisationError("Admin access required.")
