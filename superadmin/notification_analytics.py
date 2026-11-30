from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from notifications.models import Notification
from superadmin.views import PartnerAdminTokenAuthentication


def audience_metrics(queryset):
    stats = queryset.aggregate(
        sent=Count("id"),
        delivered=Count("id", filter=Q(delivered_at__isnull=False)),
        clicked_notifications=Count("id", filter=Q(clicked_at__isnull=False)),
        clicks=Sum("click_count"),
        unread=Count("id", filter=Q(is_read=False)),
        read=Count("id", filter=Q(is_read=True)),
    )
    stats["clicks"] = stats["clicks"] or 0
    stats["unread_rate"] = round(stats["unread"] / stats["sent"] * 100, 2) if stats["sent"] else 0
    stats["delivery_rate"] = round(stats["delivered"] / stats["sent"] * 100, 2) if stats["sent"] else 0
    stats["click_through_rate"] = round(stats["clicked_notifications"] / stats["delivered"] * 100, 2) if stats["delivered"] else 0
    return stats


class AdminNotificationAnalyticsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        notifications = Notification.objects.all()
        users = notifications.filter(user__isnull=False)
        instructors = notifications.filter(instructor__isnull=False)
        since = timezone.now() - timedelta(days=29)

        daily = (
            notifications.filter(created_at__gte=since)
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(
                sent=Count("id"),
                delivered=Count("id", filter=Q(delivered_at__isnull=False)),
                clicked_notifications=Count("id", filter=Q(clicked_at__isnull=False)),
                clicks=Sum("click_count"),
                unread=Count("id", filter=Q(is_read=False)),
            )
            .order_by("day")
        )

        by_type = list(
            notifications.values("notification_type")
            .annotate(
                sent=Count("id"),
                delivered=Count("id", filter=Q(delivered_at__isnull=False)),
                clicked=Count("id", filter=Q(clicked_at__isnull=False)),
                unread=Count("id", filter=Q(is_read=False)),
            )
            .order_by("-sent", "notification_type")[:20]
        )

        return Response({
            "generated_at": timezone.now(),
            "period_days": 30,
            "overall": audience_metrics(notifications),
            "users": audience_metrics(users),
            "instructors": audience_metrics(instructors),
            "daily": [
                {**row, "day": row["day"].isoformat(), "clicks": row["clicks"] or 0}
                for row in daily
            ],
            "by_type": by_type,
        })
