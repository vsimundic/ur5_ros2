"""Small server-side authorization boundary for a local exhibition operator."""

from hmac import compare_digest
from typing import Optional
from urllib.parse import unquote

from fastapi import HTTPException, Header, status


class OperatorAuthorizer:
    """Validate a runtime-provided bearer token without storing user accounts."""

    def __init__(self, token: str) -> None:
        """Store the configured password for constant-time comparisons."""
        if not token or not token.strip():
            raise ValueError('operator authorization token must not be empty')
        self._token = token.encode('utf-8')

    async def require_operator(
        self, authorization: Optional[str] = Header(default=None)
    ) -> None:
        """Reject every operator capability lacking the configured bearer token."""
        authorization = authorization or ''
        if authorization.startswith('Bearer '):
            supplied = authorization.removeprefix('Bearer ')
        elif authorization.startswith('Operator '):
            supplied = unquote(authorization.removeprefix('Operator '))
        else:
            supplied = ''
        if not compare_digest(supplied.encode('utf-8'), self._token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail='operator authorization required',
                headers={'WWW-Authenticate': 'Bearer'},
            )
