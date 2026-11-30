from rest_framework.permissions import BasePermission


def get_instructor(request):
    user = getattr(request, "user", None)
    return getattr(user, "instructor", None)


class IsApprovedInstructor(BasePermission):
    message = "An approved instructor account is required."

    def has_permission(self, request, view):
        instructor = get_instructor(request)
        return bool(instructor and instructor.status == "approved")

