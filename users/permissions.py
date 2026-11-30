from rest_framework.permissions import BasePermission


class IsStudent(BasePermission):
    
    message = "Student access required"
    
    def has_permission(self, request, view):
        user = request.user
        
        return (
            user.is_authenticated
            and user.is_active
            and not user.is_staff
            and not user.is_superuser
        )