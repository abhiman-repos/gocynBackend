import hashlib
from datetime import timedelta

from django.utils import timezone

from users.models import RevokedAuthToken


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def revoke_token(token: str, token_type: str, lifetime_seconds: int) -> None:
    RevokedAuthToken.objects.get_or_create(
        token_hash=token_fingerprint(token),
        defaults={
            "token_type": token_type,
            "expires_at": timezone.now() + timedelta(seconds=lifetime_seconds),
        },
    )


def is_token_revoked(token: str, token_type: str) -> bool:
    return RevokedAuthToken.objects.filter(
        token_hash=token_fingerprint(token),
        token_type=token_type,
        expires_at__gt=timezone.now(),
    ).exists()
