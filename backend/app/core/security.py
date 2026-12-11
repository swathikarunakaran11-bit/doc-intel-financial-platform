import re
from typing import Optional

from fastapi import Header, HTTPException, status

from backend.app.core.config import settings


def get_current_owner(
    x_user_id: Optional[str] = Header(default=None, alias="X-User-Id"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """
    Resolve authorized document owner scope and enforce optional bearer token authentication.
    """
    if settings.APP_AUTH_TOKEN:
        expected = f"Bearer {settings.APP_AUTH_TOKEN}"
        if authorization != expected:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing authentication token.",
            )

    if not x_user_id:
        return settings.DEFAULT_OWNER_ID

    cleaned = re.sub(r"[^a-zA-Z0-9_\-.]", "", x_user_id.strip())
    if not cleaned:
        return settings.DEFAULT_OWNER_ID
    return cleaned[:64]
