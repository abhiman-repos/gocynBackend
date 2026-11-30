from django.utils import timezone
from django.db import IntegrityError, transaction
from django.db.models import F
from rest_framework import status
from rest_framework.generics import ListAPIView, RetrieveUpdateAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.pagination import PageNumberPagination
from rest_framework_simplejwt.authentication import JWTAuthentication

from instructors.authentication import InstructorTokenAuthentication
from .models import Notification, NotificationPreference, NotificationReport
from .serializers import NotificationPreferenceSerializer, NotificationSerializer


class NotificationsPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class NotificationAudienceMixin:
    instructor_audience = False

    def get_authenticators(self):
        classes = [InstructorTokenAuthentication] if self.instructor_audience else [JWTAuthentication]
        return [auth() for auth in classes]

    def get_recipient(self):
        return self.request.user.instructor if self.instructor_audience else self.request.user

    def get_queryset(self):
        field = "instructor" if self.instructor_audience else "user"
        return Notification.objects.filter(**{field: self.get_recipient()})


class NotificationListView(NotificationAudienceMixin, ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = NotificationSerializer
    pagination_class = NotificationsPagination

    def get_queryset(self):
        queryset = super().get_queryset()
        if not self.get_preference().in_app_enabled:
            return queryset.none()
        return queryset

    def get_preference(self):
        field = "instructor" if self.instructor_audience else "user"
        preference, _ = NotificationPreference.objects.get_or_create(**{field: self.get_recipient()})
        return preference

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        rows = response.data.get("results", []) if isinstance(response.data, dict) else response.data
        notification_ids = [row["id"] for row in rows if "id" in row]
        if notification_ids:
            self.get_queryset().filter(
                pk__in=notification_ids, delivered_at__isnull=True
            ).update(delivered_at=timezone.now())
        return response


class NotificationUnreadCountView(NotificationListView):
    def get(self, request, *args, **kwargs):
        count = self.get_queryset().filter(is_read=False).count()
        return Response({"count": count})


class NotificationActionView(NotificationAudienceMixin, APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, notification_id):
        notification = self.get_queryset().filter(pk=notification_id).first()
        if not notification:
            return Response({"detail": "Notification not found."}, status=status.HTTP_404_NOT_FOUND)
        if not notification.is_read:
            read_at = timezone.now()
            # Use a direct, idempotent update so marking as read does not invoke
            # model save hooks or serialize unrelated image fields in the response.
            Notification.objects.filter(pk=notification.pk, is_read=False).update(
                is_read=True,
                read_at=read_at,
            )
            notification.is_read = True
            notification.read_at = read_at
        return Response({
            "id": notification.pk,
            "is_read": notification.is_read,
            "read_at": notification.read_at,
        })

    def post(self, request, notification_id):
        notification = self.get_queryset().filter(pk=notification_id).first()
        if not notification:
            return Response({"detail": "Notification not found."}, status=status.HTTP_404_NOT_FOUND)
        Notification.objects.filter(pk=notification.pk).update(
            clicked_at=timezone.now(), click_count=F("click_count") + 1
        )
        notification.refresh_from_db(fields=["clicked_at", "click_count"])
        return Response({"clicked_at": notification.clicked_at, "click_count": notification.click_count})

    def delete(self, request, notification_id):
        notification = self.get_queryset().filter(pk=notification_id).first()
        if not notification:
            return Response({"detail": "Notification not found."}, status=status.HTTP_404_NOT_FOUND)
        notification.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationMarkAllReadView(NotificationAudienceMixin, APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        self.get_queryset().filter(is_read=False).update(is_read=True, read_at=timezone.now())
        return Response({"detail": "Notifications marked as read."})


class NotificationClearView(NotificationAudienceMixin, APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request):
        self.get_queryset().delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationPreferenceView(NotificationAudienceMixin, RetrieveUpdateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = NotificationPreferenceSerializer

    def get_object(self):
        field = "instructor" if self.instructor_audience else "user"
        preference, _ = NotificationPreference.objects.get_or_create(**{field: self.get_recipient()})
        return preference


class NotificationReportCreateView(NotificationAudienceMixin, APIView):
    permission_classes = [IsAuthenticated]
    valid_reasons = {choice.value for choice in NotificationReport.Reason}

    def post(self, request, notification_id):
        notification = self.get_queryset().filter(pk=notification_id).first()
        if not notification:
            return Response({"detail": "Notification not found."}, status=status.HTTP_404_NOT_FOUND)

        reason = str(request.data.get("reason", "")).strip()
        feedback = str(request.data.get("feedback", "")).strip()
        if reason not in self.valid_reasons:
            return Response({"detail": "Choose a valid reason for this report."}, status=status.HTTP_400_BAD_REQUEST)
        if len(feedback) < 10 or len(feedback) > 2000:
            return Response({"detail": "Please provide at least 10 characters of feedback (up to 2,000)."}, status=status.HTTP_400_BAD_REQUEST)

        is_instructor = self.instructor_audience
        reporter = self.get_recipient()
        existing = NotificationReport.objects.filter(
            notification_id_snapshot=notification.pk,
            reporter_type_snapshot="instructor" if is_instructor else "user",
            reporter_id_snapshot=str(reporter.pk),
        ).exists()
        if existing:
            return Response({"detail": "You have already reported this notification."}, status=status.HTTP_409_CONFLICT)

        report_values = {
            "notification": notification,
            "notification_id_snapshot": notification.pk,
            "notification_title_snapshot": notification.title,
            "notification_message_snapshot": notification.message,
            "reporter_id_snapshot": str(reporter.pk),
            "reporter_email_snapshot": getattr(reporter, "email", ""),
            "reporter_type_snapshot": "instructor" if is_instructor else "user",
            "reason": reason,
            "feedback": feedback,
        }
        try:
            with transaction.atomic():
                report = NotificationReport.objects.create(**report_values)
        except IntegrityError:
            return Response({"detail": "You have already reported this notification."}, status=status.HTTP_409_CONFLICT)
        return Response({"detail": "Report submitted for admin review.", "report_id": report.pk}, status=status.HTTP_201_CREATED)
