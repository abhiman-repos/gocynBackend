from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from notifications.models import NotificationReport
from superadmin.views import PartnerAdminTokenAuthentication


def _serialize_report(report):
    return {
        "id": report.pk,
        "notification_id": report.notification_id_snapshot,
        "notification_title": report.notification_title_snapshot,
        "notification_message": report.notification_message_snapshot,
        "reporter_email": report.reporter_email_snapshot,
        "reporter_type": report.reporter_type_snapshot,
        "reason": report.reason,
        "reason_label": report.get_reason_display(),
        "feedback": report.feedback,
        "status": report.status,
        "admin_note": report.admin_note,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
        "reviewed_at": report.reviewed_at,
    }


class AdminNotificationReportsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        queryset = NotificationReport.objects.all()
        status_filter = request.query_params.get("status", "all")
        allowed_statuses = {choice.value for choice in NotificationReport.Status}
        if status_filter != "all":
            if status_filter not in allowed_statuses:
                return Response({"detail": "Choose a valid report status."}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(status=status_filter)

        try:
            limit = min(max(int(request.query_params.get("limit", 50)), 1), 100)
        except (TypeError, ValueError):
            limit = 50
        rows = list(queryset[:limit])
        return Response({
            "results": [_serialize_report(report) for report in rows],
            "total_count": queryset.count(),
            "open_count": NotificationReport.objects.filter(status=NotificationReport.Status.OPEN).count(),
        })


class AdminNotificationReportDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def patch(self, request, report_id):
        report = NotificationReport.objects.filter(pk=report_id).first()
        if not report:
            return Response({"detail": "Report not found."}, status=status.HTTP_404_NOT_FOUND)

        new_status = str(request.data.get("status", report.status)).strip()
        admin_note = str(request.data.get("admin_note", report.admin_note)).strip()
        if new_status not in {choice.value for choice in NotificationReport.Status}:
            return Response({"detail": "Choose a valid report status."}, status=status.HTTP_400_BAD_REQUEST)
        if len(admin_note) > 2000:
            return Response({"detail": "Admin notes must be 2,000 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)

        report.status = new_status
        report.admin_note = admin_note
        report.reviewed_at = timezone.now() if new_status in {
            NotificationReport.Status.RESOLVED,
            NotificationReport.Status.DISMISSED,
        } else None
        report.save(update_fields=["status", "admin_note", "reviewed_at", "updated_at"])
        return Response(_serialize_report(report))
