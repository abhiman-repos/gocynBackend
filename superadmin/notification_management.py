import uuid

from botocore.exceptions import ClientError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.aws import s3_client
from instructors.models import Instructor
from notifications.models import Notification
from superadmin.views import PartnerAdminTokenAuthentication


ICON_CHOICES = {"bell", "megaphone", "calendar", "book", "sparkles", "info", "alert"}
NOTIFICATION_TYPES = {"announcement", "event", "course", "promotion", "account", "system"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
IMAGE_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
    "GIF": ("gif", "image/gif"),
}


def _recipient_queries():
    User = get_user_model()
    users = User.objects.filter(is_active=True).exclude(
        notification_preference__in_app_enabled=False
    )
    instructors = Instructor.objects.filter(status=Instructor.Status.APPROVED).exclude(
        notification_preference__in_app_enabled=False
    )
    return users, instructors


def _validated_image(upload):
    if upload is None:
        return None, ""
    if upload.size > MAX_IMAGE_BYTES:
        return None, "Choose an image smaller than 5 MB."
    try:
        upload.seek(0)
        image = Image.open(upload)
        image_format = image.format
        if image_format not in IMAGE_FORMATS:
            return None, "Use a JPEG, PNG, WebP, or GIF image."
        if image.width * image.height > MAX_IMAGE_PIXELS:
            return None, "The image dimensions are too large."
        image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return None, "The selected file is not a valid image."
    finally:
        upload.seek(0)
    extension, content_type = IMAGE_FORMATS[image_format]
    return (extension, content_type), ""


class AdminNotificationCreateView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get(self, request):
        users, instructors = _recipient_queries()
        user_count = users.count()
        instructor_count = instructors.count()
        return Response({
            "users": user_count,
            "instructors": instructor_count,
            "all": user_count + instructor_count,
        })

    def post(self, request):
        title = str(request.data.get("title", "")).strip()
        message = str(request.data.get("message", "")).strip()
        audience = str(request.data.get("audience", "")).strip()
        notification_type = str(request.data.get("notification_type", "announcement")).strip().lower()
        icon = str(request.data.get("icon", "bell")).strip().lower()
        redirect_url = str(request.data.get("redirect_url", "")).strip()

        if not title or len(title) > 180:
            return Response({"detail": "Title is required and must be 180 characters or fewer."}, status=400)
        if not message or len(message) > 1000:
            return Response({"detail": "Message is required and must be 1000 characters or fewer."}, status=400)
        if audience not in {"users", "instructors", "all"}:
            return Response({"detail": "Choose users, instructors, or all recipients."}, status=400)
        if notification_type not in NOTIFICATION_TYPES:
            return Response({"detail": "Choose a supported notification type."}, status=400)
        if icon not in ICON_CHOICES:
            return Response({"detail": "Choose a supported notification icon."}, status=400)
        if redirect_url and (not redirect_url.startswith("/") or redirect_url.startswith("//")):
            return Response({"detail": "The destination must be an internal path beginning with /."}, status=400)

        upload = request.FILES.get("image")
        validated_image, image_error = _validated_image(upload)
        if image_error:
            return Response({"detail": image_error}, status=400)

        users, instructors = _recipient_queries()
        user_ids = list(users.values_list("pk", flat=True)) if audience in {"users", "all"} else []
        instructor_ids = list(instructors.values_list("pk", flat=True)) if audience in {"instructors", "all"} else []
        recipient_count = len(user_ids) + len(instructor_ids)
        if recipient_count == 0:
            return Response({"detail": "There are no recipients with in-app notifications enabled for this audience."}, status=400)

        image_key = ""
        if upload is not None:
            extension, content_type = validated_image
            image_key = f"notifications/{uuid.uuid4().hex}.{extension}"
            try:
                s3_client().put_object(
                    Bucket=settings.COURSE_MEDIA_BUCKET,
                    Key=image_key,
                    Body=upload,
                    ContentType=content_type,
                    ContentDisposition="inline",
                    CacheControl="public, max-age=3600",
                )
            except ClientError:
                return Response({"detail": "The notification image could not be saved. Try again or send without an image."}, status=503)

        created_at = timezone.now()
        rows = [
            Notification(
                user_id=user_id,
                title=title,
                message=message,
                notification_type=notification_type,
                icon=icon,
                image_key=image_key,
                redirect_url=redirect_url,
                created_at=created_at,
            )
            for user_id in user_ids
        ]
        rows.extend(
            Notification(
                instructor_id=instructor_id,
                title=title,
                message=message,
                notification_type=notification_type,
                icon=icon,
                image_key=image_key,
                redirect_url=redirect_url,
                created_at=created_at,
            )
            for instructor_id in instructor_ids
        )

        try:
            with transaction.atomic():
                Notification.objects.bulk_create(rows, batch_size=1000)
        except Exception:
            if image_key:
                try:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=image_key)
                except ClientError:
                    pass
            raise

        return Response({
            "detail": "Notification created.",
            "audience": audience,
            "created_count": recipient_count,
        }, status=status.HTTP_201_CREATED)
