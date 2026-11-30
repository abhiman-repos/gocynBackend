
from rest_framework.permissions import BasePermission

class IsInstructor(BasePermission):
    
    """ ONlY Authenticate and approved instructors. """
    
    message = " Approved instructor access required. "
    
    def has_permission(self, request, view):
        
        instructor = getattr(request, "instructor", None)
        if instructor is None:
            instructor = getattr(request.user, "instructor", None)
        
        return (
            instructor is not None
            and instructor.status == "approved"
        )

class IsInstructorOwner(BasePermission):
    """ Instructor can access only their own resources ."""
    
    def has_object_permission(self, request, view, obj):
        instructor = getattr(request, "instructor", None)
        if instructor is None:
            instructor = getattr(request.user, "instructor", None)
        
        if instructor is None:
            return False
        
        return obj.instructor_id == instructor.instructor_id
