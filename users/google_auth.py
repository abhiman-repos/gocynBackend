from django.conf import settings
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from rest_framework.exceptions import AuthenticationFailed


def verify_google_id_token(token):
    if not settings.GOOGLE_CLIENT_ID:
        raise AuthenticationFailed("Google login is not configured.")
    
    try:
        claims = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            settings.GOOGLE_CLIENT_ID,
            
        )
        
    except ValueError as exc:
        raise AuthenticationFailed(
            "Invalid or expired Google ID token."
            ) from exc
    
    if claims.get("iss") not in (
        "accounts.google.com",
        "https://accounts.google.com",
        
    ):
        raise AuthenticationFailed("Invalid Google token issuer.")
    
    if not claims.get("sub"):
        raise AuthenticationFailed("Google accounts ID is missing.")
    
    if not claims.get("email_verified"):
        raise AuthenticationFailed("Google email is missing.")
    
    return claims