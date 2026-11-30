"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from instructors.search import PublicMentorListView, SemanticCatalogSearchView

urlpatterns = [
    path('admin/', admin.site.urls),
    path("api/auth/", include("users.urls")),
    path("api/instructors/", include("instructors.urls")),
    path("api/instructors/courses/", include("courses.instructor_urls")),
    path("api/courses/", include("courses.public_urls")),
    path("api/opportunities/", include("opportunities.public_urls")),
    path("api/notifications/", include(("notifications.urls", "notifications"), namespace="user-notifications")),
    path("api/instructors/notifications/", include(("notifications.instructor_urls", "instructor-notifications"), namespace="instructor-notifications")),
    path("api/mentors/list/", PublicMentorListView.as_view(), name="public-mentor-list"),
    path("api/search/semantic/", SemanticCatalogSearchView.as_view(), name="semantic-catalog-search"),
    path("api/admin/", include("superadmin.urls"))
]
