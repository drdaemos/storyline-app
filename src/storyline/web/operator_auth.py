"""Authentication for operator-wide read-only endpoints, isolated from user session auth."""

import hashlib
import hmac
import re
from collections.abc import Mapping, Sequence

from storyline.web.auth import bearer_token
from storyline.web.errors import AuthenticationError

SHA256_HEX_PATTERN = re.compile(r"[0-9a-fA-F]{64}")


def hash_operator_token(token: str) -> str:
    """Return the lowercase SHA-256 hex digest of an operator bearer token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class OperatorAuthenticator:
    """Verifies an operator ``Authorization: Bearer <token>`` against SHA-256 hex digests.

    Accepts multiple hashes so tokens can be rotated without downtime.
    """

    def __init__(self, token_hashes: Sequence[str]) -> None:
        normalized: list[str] = []
        for raw in token_hashes:
            digest = raw.strip().lower()
            if not digest:
                continue
            if SHA256_HEX_PATTERN.fullmatch(digest) is None:
                raise ValueError("Operator token hashes must be 64-character SHA-256 hex digests, not plaintext tokens.")
            normalized.append(digest)
        if not normalized:
            raise ValueError("Operator authentication requires at least one SHA-256 token hash.")
        self._hashes = tuple(normalized)

    def authenticate(self, headers: Mapping[str, str]) -> None:
        """Verify the Bearer token header or raise ``AuthenticationError``."""
        token = bearer_token(headers)
        if token is None:
            raise AuthenticationError("Operator bearer token is required.")
        candidate = hash_operator_token(token)
        # Evaluate every configured digest so response timing does not leak which slot matched.
        matched = False
        for expected in self._hashes:
            matched = hmac.compare_digest(candidate, expected) or matched
        if not matched:
            raise AuthenticationError("Operator bearer token was not accepted.")
