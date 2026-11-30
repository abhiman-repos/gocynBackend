from rest_framework import serializers
from courses.aws import presigned_thumbnail_url
from .models import Notification, NotificationPreference


class NotificationSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    def get_image_url(self, obj):
        return presigned_thumbnail_url(obj.image_key) if obj.image_key else ""

    class Meta:
        model = Notification
        fields = ("id", "title", "message", "notification_type", "icon", "image_url", "is_read", "redirect_url", "created_at", "read_at")
        read_only_fields = fields


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        fields = ("in_app_enabled",)
