from rest_framework import serializers

from courses.aws import presigned_material_url, presigned_thumbnail_url
from courses.models import Course, CourseLesson, CourseMaterial, CourseSection, CourseVideo


class CourseVideoReadSerializer(serializers.ModelSerializer):
    thumbnail_url = serializers.SerializerMethodField()

    def get_thumbnail_url(self, obj):
        return presigned_thumbnail_url(obj.thumbnail_key)

    class Meta:
        model = CourseVideo
        fields = [
            "video_id", "original_name", "content_type", "size_bytes", "thumbnail_url",
            "scan_status", "scan_provider", "scan_error", "duration_seconds",
            "media_metadata", "risk_score", "findings", "moderation_model_version", "scanned_at",
        ]


class CourseMaterialReadSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = CourseMaterial
        fields = ["material_id", "title", "original_name", "content_type", "size_bytes", "created_at", "download_url"]

    def get_download_url(self, obj):
        return presigned_material_url(obj.object_key)


class CourseLessonReadSerializer(serializers.ModelSerializer):
    video = CourseVideoReadSerializer(read_only=True)

    class Meta:
        model = CourseLesson
        fields = ["lesson_id", "title", "description", "position", "is_preview", "video"]


class CourseSectionReadSerializer(serializers.ModelSerializer):
    lessons = CourseLessonReadSerializer(many=True, read_only=True)

    class Meta:
        model = CourseSection
        fields = ["section_id", "title", "position", "lessons"]


class CourseReadSerializer(serializers.ModelSerializer):
    enrollment_count = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    def get_thumbnail_url(self, obj):
        return presigned_thumbnail_url(obj.thumbnail_key)

    def get_enrollment_count(self, obj):
        if hasattr(obj, "enrollment_count"):
            return obj.enrollment_count
        return obj.enrollments.count()

    instructor_id = serializers.UUIDField(read_only=True)
    instructor_name = serializers.SerializerMethodField()
    instructor_email = serializers.EmailField(source="instructor.email", read_only=True)
    sections = CourseSectionReadSerializer(many=True, read_only=True)
    materials = CourseMaterialReadSerializer(many=True, read_only=True)

    class Meta:
        model = Course
        fields = [
            "course_id", "instructor_id", "instructor_name", "instructor_email",
            "title", "description", "category", "level", "duration", "price", "certificate_delivery", "thumbnail_url", "enrollment_count",
            "learning_outcomes", "prerequisites", "status", "review_note",
            "reviewed_by", "reviewed_at", "archived_at", "created_at", "updated_at", "sections", "materials",
        ]
        read_only_fields = fields

    def get_instructor_name(self, obj):
        profile = getattr(obj.instructor, "profile", None)
        return profile.full_name if profile else ""


class CourseWriteSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=180, min_length=5)
    description = serializers.CharField(min_length=30)
    category = serializers.CharField(max_length=100, min_length=2)
    level = serializers.ChoiceField(choices=["Beginner", "Intermediate", "Advanced"])
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)

    class Meta:
        model = Course
        fields = [
            "title", "description", "category", "level", "duration", "price",
            "learning_outcomes", "prerequisites", "certificate_delivery",
        ]

    def validate_learning_outcomes(self, value):
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise serializers.ValidationError("Provide learning outcomes as a list of strings.")
        if len(value) > 50:
            raise serializers.ValidationError("A course can have at most 50 learning outcomes.")
        return [item.strip() for item in value if item.strip()]


class SectionCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseSection
        fields = ["title", "position"]


class LessonCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseLesson
        fields = ["title", "description", "position", "is_preview"]
        extra_kwargs = {"is_preview": {"required": False}}

