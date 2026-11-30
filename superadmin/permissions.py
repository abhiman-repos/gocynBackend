from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.permissions import BasePermission
from superadmin.models import AdminAccessGrant


def get_default_admin():
    """The first provisioned Django superuser is the immutable owner account."""
    User = get_user_model()
    return User.objects.filter(is_superuser=True).order_by("date_joined", "user_id").first()


def is_default_admin(user):
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    owner = get_default_admin()
    return bool(owner and owner.pk == user.pk)


def has_admin_access(user):
    if is_default_admin(user):
        return True
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active or not user.is_staff:
        return False
    return AdminAccessGrant.objects.filter(
        user=user,
        revoked_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).exists()


class IsDefaultAdmin(BasePermission):
    message = "Default admin access required."

    def has_permission(self, request, view):
        return is_default_admin(getattr(request, "user", None))

class IsAdmin(BasePermission):
    
    message = " Admin access required."
    
    def has_permission(self, request, view):
        user = request.user
        
        return (
            user.is_authenticated
            and user.is_staff
            and not user.is_superuser
        )
        
class IsSuperAdmin(BasePermission):
    message = "Superadmin access required."
    
    def has_permission(self, request, view):
        user = request.user
        
        return (
            user.is_authenticated
            and user.is_active
            and user.is_active
            and user.is_staff
            and user.is_superuser
        )
