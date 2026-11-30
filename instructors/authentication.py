# instructors/authentication.py
from django.core import signing
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from instructors.models import Instructor
from users.models import RevokedAuthToken
from users.token_blacklist import is_token_revoked

TOKEN_SALT = "instructor-auth"
TOKEN_MAX_AGE = 60 * 60 * 24 * 7      # 7 days


def generate_instructor_token(instructor: Instructor) -> str:
    return signing.dumps(str(instructor.instructor_id), salt=TOKEN_SALT)


class InstructorUser:
    """Lightweight shim so DRF permissions (IsAuthenticated) work with Instructor."""
    is_authenticated = True
    is_anonymous = False
    is_staff = False
    is_superuser = False

    def __init__(self, instructor: Instructor):
        self.instructor = instructor
        self.pk = instructor.instructor_id
        self.id = instructor.instructor_id
        self.email = instructor.email

    def __str__(self):
        return self.email


class InstructorTokenAuthentication(BaseAuthentication):
    token_max_age_seconds = TOKEN_MAX_AGE

    def authenticate(self, request):
        headers = getattr(request, "headers", None)
        if headers:
            auth = headers.get("Authorization", "")
        else:
            auth = getattr(request, "META", {}).get("HTTP_AUTHORIZATION", "")

        if not auth or not auth.lower().startswith("bearer "):
            return None

        token = auth.split(" ", 1)[1].strip()
        try:
            instructor_id = signing.loads(
                token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE
            )
        except signing.SignatureExpired:
            raise AuthenticationFailed("Token has expired.")
        except signing.BadSignature:
            raise AuthenticationFailed("Invalid token.")

        if is_token_revoked(token, RevokedAuthToken.TokenType.INSTRUCTOR):
            raise AuthenticationFailed("Token has been revoked.")

        try:
            instructor = Instructor.objects.select_related("profile").get(
                instructor_id=instructor_id
            )
        except Instructor.DoesNotExist:
            raise AuthenticationFailed("Instructor not found.")

        if instructor.status == Instructor.Status.SUSPENDED:
            raise AuthenticationFailed("Account suspended.")

        return (InstructorUser(instructor), token)
