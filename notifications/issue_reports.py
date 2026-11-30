from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import IssueReport
from superadmin.views import PartnerAdminTokenAuthentication


def serialize_issue(report):
    return {
        "id": report.pk,
        "reporter_email": report.reporter_email_snapshot,
        "category": report.category,
        "category_label": report.get_category_display(),
        "subject": report.subject,
        "description": report.description,
        "page_url": report.page_url,
        "status": report.status,
        "admin_note": report.admin_note,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
        "reviewed_at": report.reviewed_at,
    }


class IssueReportCreateView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        category = str(request.data.get("category", "")).strip()
        subject = str(request.data.get("subject", "")).strip()
        description = str(request.data.get("description", "")).strip()
        page_url = str(request.data.get("page_url", "")).strip()
        allowed_categories = {choice.value for choice in IssueReport.Category}
        if category not in allowed_categories:
            return Response({"detail": "Choose a valid issue category."}, status=status.HTTP_400_BAD_REQUEST)
        if not subject or len(subject) > 180:
            return Response({"detail": "Enter a subject of 1 to 180 characters."}, status=status.HTTP_400_BAD_REQUEST)
        if len(description) < 20 or len(description) > 5000:
            return Response({"detail": "Describe the problem in at least 20 characters (up to 5,000)."}, status=status.HTTP_400_BAD_REQUEST)
        if len(page_url) > 500:
            return Response({"detail": "The page address must be 500 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        report = IssueReport.objects.create(
            user=request.user,
            reporter_email_snapshot=getattr(request.user, "email", ""),
            category=category,
            subject=subject,
            description=description,
            page_url=page_url,
        )
        return Response({"detail": "Your report was sent to the support team.", "report": serialize_issue(report)}, status=status.HTTP_201_CREATED)


class AdminIssueReportsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        queryset = IssueReport.objects.all()
        status_filter = request.query_params.get("status", "all")
        allowed_statuses = {choice.value for choice in IssueReport.Status}
        if status_filter != "all":
            if status_filter not in allowed_statuses:
                return Response({"detail": "Choose a valid report status."}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(status=status_filter)
        try:
            limit = min(max(int(request.query_params.get("limit", 100)), 1), 200)
        except (TypeError, ValueError):
            limit = 100
        return Response({
            "results": [serialize_issue(item) for item in queryset[:limit]],
            "total_count": queryset.count(),
            "open_count": IssueReport.objects.filter(status=IssueReport.Status.OPEN).count(),
        })


class AdminIssueReportDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def patch(self, request, report_id):
        report = IssueReport.objects.filter(pk=report_id).first()
        if not report:
            return Response({"detail": "Report not found."}, status=status.HTTP_404_NOT_FOUND)
        new_status = str(request.data.get("status", report.status)).strip()
        admin_note = str(request.data.get("admin_note", report.admin_note)).strip()
        if new_status not in {choice.value for choice in IssueReport.Status}:
            return Response({"detail": "Choose a valid report status."}, status=status.HTTP_400_BAD_REQUEST)
        if len(admin_note) > 2000:
            return Response({"detail": "Admin notes must be 2,000 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        report.status = new_status
        report.admin_note = admin_note
        report.reviewed_at = timezone.now() if new_status in {IssueReport.Status.RESOLVED, IssueReport.Status.CLOSED} else None
        report.save(update_fields=["status", "admin_note", "reviewed_at", "updated_at"])
        return Response(serialize_issue(report))
