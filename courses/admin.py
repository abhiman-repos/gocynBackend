from django.contrib import admin

from courses.models import Course, CourseLesson, CourseReviewEvent, CourseSection, CourseVideo


class CourseSectionInline(admin.TabularInline):
    model = CourseSection
    extra = 0


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("title", "instructor", "status", "updated_at")
    list_filter = ("status", "category", "level")
    search_fields = ("title", "instructor__email", "instructor__profile__full_name")
    readonly_fields = ("course_id", "created_at", "updated_at", "reviewed_at")
    inlines = (CourseSectionInline,)


@admin.register(CourseVideo)
class CourseVideoAdmin(admin.ModelAdmin):
    list_display = ("original_name", "scan_status", "risk_score", "scanned_at")
    list_filter = ("scan_status", "scan_provider")
    readonly_fields = ("video_id", "object_key", "findings", "scanned_at", "created_at", "updated_at")


admin.site.register(CourseLesson)
admin.site.register(CourseReviewEvent)
