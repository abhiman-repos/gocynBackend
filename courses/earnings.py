import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Count, Exists, OuterRef, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.models import (
    CourseEnrollment,
    CourseInvoice,
    CourseLesson,
    CourseLessonProgress,
    Course,
    CoursePaymentOrder,
    CoursePromotionCampaign,
    CoursePromotionInvoice,
    CourseReview,
    InstructorPayoutEvent,
    InstructorPayoutRequest,
)
from courses.permissions import IsApprovedInstructor, get_instructor
from instructors.authentication import InstructorTokenAuthentication
from instructors.models import Instructor
from superadmin.views import PartnerAdminTokenAuthentication

MINIMUM_WITHDRAWAL_PAISE = 100_000
BUSINESS_TIME_ZONE = ZoneInfo(getattr(settings, "EARNINGS_TIME_ZONE", "Asia/Kolkata"))
def _money(paise):
    return str((Decimal(paise or 0) / Decimal(100)).quantize(Decimal("0.01")))


def _paid_invoices(instructor=None):
    query = CourseInvoice.objects.filter(order__status=CoursePaymentOrder.Status.PAID)
    if instructor is not None:
        query = query.filter(order__course__instructor=instructor)
    return query.select_related(
        "order__user", "order__course", "order__course__instructor", "order__course__instructor__profile"
    )


def _period_bounds():
    today = timezone.localdate(timezone=BUSINESS_TIME_ZONE)
    tz = BUSINESS_TIME_ZONE
    start_today = timezone.make_aware(datetime.combine(today, time.min), tz)
    start_week = timezone.make_aware(datetime.combine(today - timedelta(days=today.weekday()), time.min), tz)
    start_month = timezone.make_aware(datetime.combine(today.replace(day=1), time.min), tz)
    start_year = timezone.make_aware(datetime.combine(today.replace(month=1, day=1), time.min), tz)
    return today, start_today, start_week, start_month, start_year


def _invoice_metrics(query, start=None, end=None):
    scoped = query
    if start is not None:
        scoped = scoped.filter(issued_at__gte=start)
    if end is not None:
        scoped = scoped.filter(issued_at__lt=end)
    values = scoped.aggregate(
        total=Sum("paid_amount_paise"),
        sales=Count("invoice_id", filter=Q(paid_amount_paise__gt=0), distinct=True),
    )
    return {"amount": _money(values["total"]), "sales": values["sales"] or 0}


def _payout_totals(instructor):
    values = InstructorPayoutRequest.objects.filter(instructor=instructor).aggregate(
        paid=Sum("amount_paise", filter=Q(status=InstructorPayoutRequest.Status.PAID)),
        reserved=Sum("amount_paise", filter=Q(status__in=(
            InstructorPayoutRequest.Status.PENDING,
            InstructorPayoutRequest.Status.PROCESSING,
        ))),
    )
    return values["paid"] or 0, values["reserved"] or 0


def _revenue_series(query, months=12):
    today = timezone.localdate(timezone=BUSINESS_TIME_ZONE)
    first_month = today.replace(day=1)
    for _ in range(months - 1):
        first_month = (first_month - timedelta(days=1)).replace(day=1)
    start = timezone.make_aware(datetime.combine(first_month, time.min), BUSINESS_TIME_ZONE)
    aggregates = query.filter(issued_at__gte=start).annotate(
        month=TruncMonth("issued_at", tzinfo=BUSINESS_TIME_ZONE)
    ).values("month").annotate(
        revenue=Sum("paid_amount_paise"),
        sales=Count("invoice_id", filter=Q(paid_amount_paise__gt=0), distinct=True),
    )
    by_month = {row["month"].date().replace(day=1): row for row in aggregates if row["month"]}
    result = []
    cursor = first_month
    for _ in range(months):
        row = by_month.get(cursor, {})
        result.append({
            "label": cursor.strftime("%b %Y"),
            "gross": int(row.get("revenue") or 0) / 100,
            "sales": row.get("sales") or 0,
        })
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return result


def _summary(query, instructor=None):
    today, start_today, start_week, start_month, start_year = _period_bounds()
    lifetime = _invoice_metrics(query)
    result = {
        "currency": "INR",
        "today": _invoice_metrics(query, start_today),
        "week": _invoice_metrics(query, start_week),
        "month": _invoice_metrics(query, start_month),
        "year": _invoice_metrics(query, start_year),
        "lifetime": lifetime,
        "total_sales": lifetime["sales"],
        "total_revenue": lifetime["amount"],
        "series": _revenue_series(query),
        "as_of": timezone.now(),
    }
    if instructor is not None:
        paid_out, reserved = _payout_totals(instructor)
        earned = int(Decimal(lifetime["amount"]) * 100)
        available = max(0, earned - paid_out - reserved)
        result["balance"] = {
            "lifetime_earned": _money(earned),
            "paid_out": _money(paid_out),
            "pending_withdrawal": _money(reserved),
            "available": _money(available),
            "minimum_withdrawal": _money(MINIMUM_WITHDRAWAL_PAISE),
        }
    return result


def _engagement_summary(instructor=None):
    enrollments = CourseEnrollment.objects.all()
    if instructor is not None:
        enrollments = enrollments.filter(course__instructor=instructor)
    today, start_today, start_week, start_month, start_year = _period_bounds()
    return {
        "total_enrollments": enrollments.count(),
        "unique_students": enrollments.values("user_id").distinct().count(),
        "today_enrollments": enrollments.filter(created_at__gte=start_today).count(),
        "week_enrollments": enrollments.filter(created_at__gte=start_week).count(),
        "month_enrollments": enrollments.filter(created_at__gte=start_month).count(),
        "year_enrollments": enrollments.filter(created_at__gte=start_year).count(),
    }


def _course_performance_page(request, instructor=None):
    try:
        limit = min(max(int(request.query_params.get("course_limit", 25)), 1), 100)
        offset = max(int(request.query_params.get("course_offset", 0)), 0)
    except (TypeError, ValueError):
        return None, Response({"detail": "course_limit and course_offset must be whole numbers."}, status=400)

    queryset = Course.objects.select_related("instructor", "instructor__profile").annotate(
        enrollment_count=Count("enrollments", distinct=True)
    )
    if instructor is not None:
        queryset = queryset.filter(instructor=instructor, archived_at__isnull=True)
    queryset = queryset.order_by("-enrollment_count", "-created_at", "title")
    total = queryset.count()
    courses = list(queryset[offset:offset + limit])
    course_ids = [course.course_id for course in courses]
    revenue_rows = CourseInvoice.objects.filter(
        order__course_id__in=course_ids, order__status=CoursePaymentOrder.Status.PAID
    ).values("order__course_id").annotate(
        revenue=Sum("paid_amount_paise"),
        sales=Count("invoice_id", filter=Q(paid_amount_paise__gt=0), distinct=True),
    )
    revenue_by_course = {row["order__course_id"]: row for row in revenue_rows}
    review_rows = CourseReview.objects.filter(
        enrollment__course_id__in=course_ids
    ).values("enrollment__course_id").annotate(
        count=Count("review_id"), average=Avg("rating")
    )
    reviews_by_course = {row["enrollment__course_id"]: row for row in review_rows}
    results = []
    for course in courses:
        revenue = revenue_by_course.get(course.course_id, {})
        review = reviews_by_course.get(course.course_id, {})
        profile = getattr(course.instructor, "profile", None)
        results.append({
            "course_id": str(course.course_id),
            "title": course.title,
            "status": course.status,
            "instructor_id": str(course.instructor_id),
            "instructor_name": profile.full_name if profile else course.instructor.email,
            "instructor_email": course.instructor.email,
            "enrollments": course.enrollment_count,
            "paid_sales": revenue.get("sales", 0) or 0,
            "revenue": _money(revenue.get("revenue")),
            "review_count": review.get("count", 0) or 0,
            "average_rating": round(float(review["average"]), 2) if review.get("average") is not None else 0,
        })
    return {
        "count": total,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
        "results": results,
    }, None


def _admin_course_summary(instructor=None):
    courses = Course.objects.all()
    reviews = CourseReview.objects.all()
    if instructor is not None:
        courses = courses.filter(instructor=instructor)
        reviews = reviews.filter(enrollment__course__instructor=instructor)
    review_stats = reviews.aggregate(count=Count("review_id"), average=Avg("rating"))
    return {
        "total_courses": courses.count(),
        "published_courses": courses.filter(status=Course.Status.PUBLISHED).count(),
        "in_review_courses": courses.filter(status=Course.Status.IN_REVIEW).count(),
        "total_reviews": review_stats["count"] or 0,
        "average_rating": round(float(review_stats["average"]), 2) if review_stats["average"] is not None else 0,
    }


def _instructor_course_summary(instructor):
    courses = Course.objects.filter(instructor=instructor, archived_at__isnull=True)
    reviews = CourseReview.objects.filter(enrollment__course__instructor=instructor)
    review_stats = reviews.aggregate(count=Count("review_id"), average=Avg("rating"))
    return {
        "total_courses": courses.count(),
        "published_courses": courses.filter(status=Course.Status.PUBLISHED).count(),
        "in_review_courses": courses.filter(status=Course.Status.IN_REVIEW).count(),
        "draft_courses": courses.filter(status=Course.Status.DRAFT).count(),
        "total_reviews": review_stats["count"] or 0,
        "average_rating": round(float(review_stats["average"]), 2) if review_stats["average"] is not None else 0,
    }


def _recent_course_reviews(instructor=None, limit=25):
    reviews = CourseReview.objects.select_related("enrollment__user", "enrollment__course")
    if instructor is not None:
        reviews = reviews.filter(enrollment__course__instructor=instructor)
    reviews = reviews.order_by("-created_at")[:limit]
    return [{
        "review_id": str(review.review_id),
        "course_id": str(review.enrollment.course_id),
        "course_title": review.enrollment.course.title,
        "student_name": review.enrollment.user.full_name or review.enrollment.user.email,
        "student_email": review.enrollment.user.email,
        "rating": review.rating,
        "comment": review.comment,
        "created_at": review.created_at,
    } for review in reviews]


def _enrollment_series(instructor, months=12):
    today = timezone.localdate(timezone=BUSINESS_TIME_ZONE)
    first_month = today.replace(day=1)
    for _ in range(months - 1):
        first_month = (first_month - timedelta(days=1)).replace(day=1)
    start = timezone.make_aware(datetime.combine(first_month, time.min), BUSINESS_TIME_ZONE)
    aggregates = CourseEnrollment.objects.filter(
        course__instructor=instructor, created_at__gte=start
    ).annotate(month=TruncMonth("created_at", tzinfo=BUSINESS_TIME_ZONE)).values("month").annotate(
        enrollments=Count("enrollment_id")
    )
    by_month = {row["month"].date().replace(day=1): row["enrollments"] for row in aggregates if row["month"]}
    series = []
    cursor = first_month
    for _ in range(months):
        series.append({"label": cursor.strftime("%b %Y"), "enrollments": by_month.get(cursor, 0)})
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return series


def _instructor_performance_page(request):
    try:
        limit = min(max(int(request.query_params.get("instructor_limit", 100)), 1), 100)
        offset = max(int(request.query_params.get("instructor_offset", 0)), 0)
    except (TypeError, ValueError):
        return None, Response({"detail": "instructor_limit and instructor_offset must be whole numbers."}, status=400)
    instructors = Instructor.objects.select_related("profile").annotate(
        course_count=Count("courses", distinct=True),
        published_count=Count("courses", filter=Q(courses__status=Course.Status.PUBLISHED), distinct=True),
    ).order_by("email")
    total = instructors.count()
    page = list(instructors[offset:offset + limit])
    instructor_ids = [item.instructor_id for item in page]
    paid_rows = CourseInvoice.objects.filter(
        order__status=CoursePaymentOrder.Status.PAID,
        order__course__instructor_id__in=instructor_ids,
    ).values("order__course__instructor_id").annotate(
        revenue=Sum("paid_amount_paise"),
        sales=Count("invoice_id", filter=Q(paid_amount_paise__gt=0), distinct=True),
    )
    paid_by_instructor = {row["order__course__instructor_id"]: row for row in paid_rows}
    enrollment_rows = CourseEnrollment.objects.filter(
        course__instructor_id__in=instructor_ids
    ).values("course__instructor_id").annotate(
        enrollments=Count("enrollment_id", distinct=True),
        students=Count("user_id", distinct=True),
    )
    enrollment_by_instructor = {row["course__instructor_id"]: row for row in enrollment_rows}
    review_rows = CourseReview.objects.filter(
        enrollment__course__instructor_id__in=instructor_ids
    ).values("enrollment__course__instructor_id").annotate(
        count=Count("review_id"), average=Avg("rating"),
    )
    reviews_by_instructor = {row["enrollment__course__instructor_id"]: row for row in review_rows}
    results = []
    for instructor in page:
        paid = paid_by_instructor.get(instructor.instructor_id, {})
        enrolled = enrollment_by_instructor.get(instructor.instructor_id, {})
        reviewed = reviews_by_instructor.get(instructor.instructor_id, {})
        profile = getattr(instructor, "profile", None)
        results.append({
            "instructor_id": str(instructor.instructor_id),
            "name": profile.full_name if profile else instructor.email,
            "email": instructor.email,
            "status": instructor.status,
            "courses": instructor.course_count,
            "published_courses": instructor.published_count,
            "enrollments": enrolled.get("enrollments", 0) or 0,
            "unique_students": enrolled.get("students", 0) or 0,
            "paid_sales": paid.get("sales", 0) or 0,
            "revenue": _money(paid.get("revenue")),
            "reviews": reviewed.get("count", 0) or 0,
            "average_rating": round(float(reviewed["average"]), 2) if reviewed.get("average") is not None else 0,
        })
    return {
        "count": total,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
        "results": results,
    }, None


def _page(request, query, build_item, page_size=25):
    try:
        limit = min(max(int(request.query_params.get("limit", page_size)), 1), 100)
        offset = max(int(request.query_params.get("offset", 0)), 0)
    except (TypeError, ValueError):
        return None, Response({"detail": "limit and offset must be whole numbers."}, status=400)
    total = query.count()
    rows = query[offset:offset + limit]
    return {
        "count": total,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
        "results": [build_item(row) for row in rows],
    }, None


def _invoice_payload(invoice, enrollment=None, *, include_instructor=False, progress=0):
    order = invoice.order
    user = order.user
    course = order.course
    payload = {
        "invoice_id": str(invoice.invoice_id),
        "invoice_number": invoice.invoice_number,
        "issued_at": invoice.issued_at,
        "enrollment_id": str(enrollment.enrollment_id) if enrollment else None,
        "enrolled_at": enrollment.created_at if enrollment else None,
        "student_name": user.full_name or user.email,
        "student_email": user.email,
        "course_id": str(course.course_id),
        "course_title": course.title,
        "list_amount": _money(invoice.list_amount_paise),
        "discount_amount": _money(invoice.discount_amount_paise),
        "paid_amount": _money(invoice.paid_amount_paise),
        "payment_id": order.payment_id,
        "billing_address": invoice.billing_address,
    }
    if enrollment:
        payload["progress"] = progress
    else:
        payload["progress"] = 0
    if include_instructor:
        profile = getattr(course.instructor, "profile", None)
        payload["instructor_id"] = str(course.instructor_id)
        payload["instructor_name"] = profile.full_name if profile else course.instructor.email
        payload["instructor_email"] = course.instructor.email
    return payload


def _invoice_rows_for_request(request, instructor=None):
    query = _paid_invoices(instructor).order_by("-issued_at", "-invoice_id")
    course_id = request.query_params.get("course_id")
    if course_id:
        query = query.filter(order__course_id=course_id)
    instructor_id = request.query_params.get("instructor_id")
    if instructor_id and instructor is None:
        query = query.filter(order__course__instructor_id=instructor_id)
    from_value = request.query_params.get("from")
    to_value = request.query_params.get("to")
    try:
        if from_value:
            start_date = date.fromisoformat(from_value)
            query = query.filter(issued_at__gte=timezone.make_aware(
                datetime.combine(start_date, time.min), BUSINESS_TIME_ZONE
            ))
        if to_value:
            end_date = date.fromisoformat(to_value) + timedelta(days=1)
            query = query.filter(issued_at__lt=timezone.make_aware(
                datetime.combine(end_date, time.min), BUSINESS_TIME_ZONE
            ))
    except ValueError:
        return None, Response({"detail": "from and to must use YYYY-MM-DD dates."}, status=400)
    return query, None


def _attach_enrollments(invoices):
    pairs = {(invoice.order.user_id, invoice.order.course_id) for invoice in invoices}
    if not pairs:
        return {}
    users = {user_id for user_id, _ in pairs}
    courses = {course_id for _, course_id in pairs}
    enrollments = CourseEnrollment.objects.filter(user_id__in=users, course_id__in=courses)
    return {(row.user_id, row.course_id): row for row in enrollments}


def _invoice_page(request, query, *, include_instructor=False):
    try:
        limit = min(max(int(request.query_params.get("limit", 25)), 1), 100)
        offset = max(int(request.query_params.get("offset", 0)), 0)
    except (TypeError, ValueError):
        return None, Response({"detail": "limit and offset must be whole numbers."}, status=400)
    total = query.count()
    invoices = list(query[offset:offset + limit])
    enrollment_map = _attach_enrollments(invoices)
    enrollments = list(enrollment_map.values())
    course_ids = {invoice.order.course_id for invoice in invoices}
    lesson_counts = {
        row["section__course_id"]: row["total"]
        for row in CourseLesson.objects.filter(section__course_id__in=course_ids)
        .values("section__course_id").annotate(total=Count("lesson_id"))
    }
    completed_counts = {
        row["enrollment_id"]: row["completed"]
        for row in CourseLessonProgress.objects.filter(
            enrollment_id__in=[item.enrollment_id for item in enrollments], completed_at__isnull=False
        ).values("enrollment_id").annotate(completed=Count("progress_id"))
    }
    results = []
    for invoice in invoices:
        enrollment = enrollment_map.get((invoice.order.user_id, invoice.order.course_id))
        total_lessons = lesson_counts.get(invoice.order.course_id, 0)
        completed = completed_counts.get(enrollment.enrollment_id, 0) if enrollment else 0
        progress = round(completed * 100 / total_lessons) if total_lessons else 0
        results.append(_invoice_payload(invoice, enrollment, include_instructor=include_instructor, progress=progress))
    return {
        "count": total,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
        "results": results,
    }, None


def _masked_destination(payout):
    detail = payout.destination_details or {}
    value = str(detail.get("upi_id", ""))
    if "@" in value:
        name, provider = value.split("@", 1)
        masked = (name[:1] + "***") if len(name) > 1 else "*"
        return {"upi_id": f"{masked}@{provider}"}
    return {"upi_id": "***"}


def _payout_payload(payout, admin=False):
    result = {
        "request_id": str(payout.request_id),
        "instructor_id": str(payout.instructor_id),
        "instructor_email": payout.instructor.email,
        "instructor_name": getattr(getattr(payout.instructor, "profile", None), "full_name", "") or payout.instructor.email,
        "amount": _money(payout.amount_paise),
        "amount_paise": payout.amount_paise,
        "method": payout.method,
        "beneficiary_name": payout.beneficiary_name,
        "destination": payout.destination_details if admin else _masked_destination(payout),
        "status": payout.status,
        "admin_note": payout.admin_note,
        "payment_reference": payout.payment_reference,
        "processed_at": payout.processed_at,
        "created_at": payout.created_at,
        "deleted_at": payout.deleted_at,
    }
    return result


class InstructorEarningsView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        instructor = get_instructor(request)
        query = _paid_invoices(instructor)
        page_query, error = _invoice_rows_for_request(request, instructor)
        if error:
            return error
        payload, error = _invoice_page(request, page_query)
        if error:
            return error
        courses, error = _course_performance_page(request, instructor)
        if error:
            return error
        return Response({
            "summary": _summary(query, instructor),
            "engagement": _engagement_summary(instructor),
            "course_summary": _instructor_course_summary(instructor),
            "courses": courses,
            "enrollment_series": _enrollment_series(instructor),
            "recent_reviews": _recent_course_reviews(instructor, limit=5),
            "invoices": payload,
            "promotion_invoices": [
                {
                    "invoice_id": str(invoice.invoice_id),
                    "invoice_number": invoice.invoice_number,
                    "issued_at": invoice.issued_at,
                    "campaign_id": str(invoice.order.campaign_id),
                    "campaign_name": invoice.order.campaign.name,
                    "course_id": str(invoice.order.campaign.course_id),
                    "course_title": invoice.order.campaign.course.title,
                    "budget_amount": _money(invoice.budget_paise),
                    "discount_amount": _money(invoice.discount_paise),
                    "paid_amount": _money(invoice.paid_amount_paise),
                    "payment_id": invoice.order.razorpay_payment_id,
                    "coupon_code": invoice.order.coupon.code if invoice.order.coupon_id else "",
                    "billing_address": invoice.billing_address,
                    "cpc_amount": _money(invoice.order.campaign.cpc_paise),
                    "clicks": invoice.order.campaign.clicks,
                    "spent_amount": _money(invoice.order.campaign.spent_paise),
                    "remaining_amount": _money(max(0, invoice.order.campaign.budget_paise - invoice.order.campaign.spent_paise - invoice.order.campaign.refunded_paise)),
                }
                for invoice in CoursePromotionInvoice.objects.filter(
                    order__campaign__course__instructor=instructor
                ).select_related("order__campaign__course", "order__coupon").order_by("-issued_at")[:500]
            ],
        })

    def post(self, request):
        instructor = get_instructor(request)
        raw_amount = request.data.get("amount")
        try:
            amount = Decimal(str(raw_amount))
            if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
                raise InvalidOperation
            amount_paise = int(amount * 100)
        except (InvalidOperation, TypeError, ValueError):
            return Response({"amount": "Enter a valid amount in INR with up to two decimal places."}, status=400)
        if amount_paise < MINIMUM_WITHDRAWAL_PAISE:
            return Response({"amount": f"The minimum withdrawal is {_money(MINIMUM_WITHDRAWAL_PAISE)} INR."}, status=400)
        method = request.data.get("method")
        beneficiary = str(request.data.get("beneficiary_name", "")).strip()[:120]
        details = request.data.get("destination_details")
        if not beneficiary or not isinstance(details, dict):
            return Response({"detail": "Provide a beneficiary name and payout destination."}, status=400)
        if method != InstructorPayoutRequest.Method.UPI:
            return Response({"method": "UPI is the supported payout method."}, status=400)
        upi_id = str(details.get("upi_id", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,256}@[A-Za-z0-9.-]{2,64}", upi_id):
            return Response({"destination_details": {"upi_id": "Enter a valid UPI ID."}}, status=400)
        details = {"upi_id": upi_id}

        with transaction.atomic():
            instructor = Instructor.objects.select_for_update().get(instructor_id=instructor.instructor_id)
            query = _paid_invoices(instructor)
            lifetime = _invoice_metrics(query)["amount"]
            paid_out, reserved = _payout_totals(instructor)
            available = max(0, int(Decimal(lifetime) * 100) - paid_out - reserved)
            if amount_paise > available:
                return Response({"detail": "The requested amount exceeds your available earnings.", "available": _money(available)}, status=400)
            payout = InstructorPayoutRequest.objects.create(
                instructor=instructor, amount_paise=amount_paise, method=method,
                beneficiary_name=beneficiary, destination_details=details,
            )
            InstructorPayoutEvent.objects.create(
                payout_request=payout, action="requested", to_status=payout.status,
                note="Instructor submitted a withdrawal request.",
            )
        return Response({"request": _payout_payload(payout), "available": _money(available - amount_paise)}, status=201)


class InstructorPayoutListView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        instructor = get_instructor(request)
        requests = InstructorPayoutRequest.objects.filter(
            instructor=instructor, deleted_at__isnull=True
        ).select_related("instructor", "instructor__profile")
        payload, error = _page(request, requests, lambda item: _payout_payload(item))
        if error:
            return error
        return Response(payload)


class AdminEarningsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        selected_id = request.query_params.get("instructor_id", "").strip()
        instructor = None
        if selected_id:
            try:
                selected_id = UUID(selected_id)
            except (TypeError, ValueError):
                return Response({"detail": "instructor_id must be a valid UUID."}, status=400)
            instructor = get_object_or_404(Instructor.objects.select_related("profile"), instructor_id=selected_id)
        query = _paid_invoices(instructor)
        page_query, error = _invoice_rows_for_request(request, instructor)
        if error:
            return error
        payload, error = _invoice_page(request, page_query, include_instructor=True)
        if error:
            return error
        instructors = Instructor.objects.filter(courses__payment_orders__status=CoursePaymentOrder.Status.PAID).distinct().count()
        courses, error = _course_performance_page(request, instructor)
        if error:
            return error
        instructor_performance, error = _instructor_performance_page(request)
        if error:
            return error
        profile = getattr(instructor, "profile", None) if instructor else None
        selected_performance = ({
            "instructor_id": str(instructor.instructor_id),
            "name": profile.full_name if profile else instructor.email,
            "email": instructor.email,
            "status": instructor.status,
        } if instructor else None)
        promotion_invoice_query = CoursePromotionInvoice.objects.select_related(
            "order__campaign__course__instructor", "order__coupon"
        )
        promotion_campaign_query = CoursePromotionCampaign.objects.all()
        if instructor is not None:
            promotion_invoice_query = promotion_invoice_query.filter(order__campaign__course__instructor=instructor)
            promotion_campaign_query = promotion_campaign_query.filter(course__instructor=instructor)
        funded_campaign_query = promotion_campaign_query.annotate(
            has_invoice=Exists(CoursePromotionInvoice.objects.filter(order__campaign_id=OuterRef("pk")))
        ).filter(has_invoice=True)
        promotion_metrics = promotion_campaign_query.aggregate(campaigns=Count("campaign_id"))
        funded_metrics = funded_campaign_query.aggregate(
            impressions=Sum("impressions"),
            clicks=Sum("clicks"),
            budget_total_paise=Sum("budget_paise"),
            spent_total_paise=Sum("spent_paise"),
            remaining_paise=Sum("budget_paise") - Sum("spent_paise") - Sum("refunded_paise"),
        )
        promotion_invoices = []
        for invoice in promotion_invoice_query.order_by("-issued_at")[:500]:
            campaign = invoice.order.campaign
            promotion_invoices.append({
                "invoice_id": str(invoice.invoice_id),
                "invoice_number": invoice.invoice_number,
                "issued_at": invoice.issued_at,
                "campaign_id": str(campaign.campaign_id),
                "campaign_name": campaign.name,
                "course_id": str(campaign.course_id),
                "course_title": campaign.course.title,
                "instructor_id": str(campaign.course.instructor_id),
                "instructor_name": getattr(getattr(campaign.course.instructor, "profile", None), "full_name", "") or campaign.course.instructor.email,
                "instructor_email": campaign.course.instructor.email,
                "budget_amount": _money(invoice.budget_paise),
                "discount_amount": _money(invoice.discount_paise),
                "paid_amount": _money(invoice.paid_amount_paise),
                "payment_id": invoice.order.razorpay_payment_id,
                "coupon_code": invoice.order.coupon.code if invoice.order.coupon_id else "",
                "billing_address": invoice.billing_address,
            })
        return Response({
            "summary": _summary(query), "engagement": _engagement_summary(instructor),
            "course_summary": _admin_course_summary(instructor), "courses": courses,
            "recent_reviews": _recent_course_reviews(instructor),
            "instructor_count": instructors, "instructor_performance": instructor_performance,
            "selected_instructor": selected_performance, "invoices": payload,
            "promotion_summary": {
                "campaigns": promotion_metrics["campaigns"] or 0,
                "impressions": funded_metrics["impressions"] or 0,
                "clicks": funded_metrics["clicks"] or 0,
                "click_through_rate": round((funded_metrics["clicks"] or 0) * 100 / (funded_metrics["impressions"] or 1), 2),
                "budget_amount": _money(funded_metrics["budget_total_paise"]),
                "click_spend_amount": _money(funded_metrics["spent_total_paise"]),
                "remaining_amount": _money(funded_metrics["remaining_paise"]),
                "collected_amount": _money(promotion_invoice_query.aggregate(total=Sum("paid_amount_paise"))["total"]),
            },
            "promotion_invoices": promotion_invoices,
        })


class AdminPayoutListView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        query = InstructorPayoutRequest.objects.select_related("instructor", "instructor__profile")
        if request.query_params.get("include_deleted") != "1":
            query = query.filter(deleted_at__isnull=True)
        requested_status = request.query_params.get("status")
        if requested_status:
            if requested_status not in InstructorPayoutRequest.Status.values:
                return Response({"detail": "Invalid payout status."}, status=400)
            query = query.filter(status=requested_status)
        payload, error = _page(request, query, lambda row: _payout_payload(row, admin=True))
        if error:
            return error
        totals = InstructorPayoutRequest.objects.filter(deleted_at__isnull=True).aggregate(
            pending=Sum("amount_paise", filter=Q(status=InstructorPayoutRequest.Status.PENDING)),
            processing=Sum("amount_paise", filter=Q(status=InstructorPayoutRequest.Status.PROCESSING)),
            paid=Sum("amount_paise", filter=Q(status=InstructorPayoutRequest.Status.PAID)),
        )
        return Response({
            "summary": {key: _money(totals[key]) for key in ("pending", "processing", "paid")},
            **payload,
        })


class AdminPayoutDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def patch(self, request, request_id):
        with transaction.atomic():
            payout = get_object_or_404(
                InstructorPayoutRequest.objects.select_for_update().select_related("instructor", "instructor__profile"),
                request_id=request_id, deleted_at__isnull=True,
            )
            if payout.status in {InstructorPayoutRequest.Status.PAID, InstructorPayoutRequest.Status.REJECTED}:
                return Response({"detail": "This payout request has already been finalized."}, status=409)
            target = request.data.get("status")
            allowed = {InstructorPayoutRequest.Status.PROCESSING, InstructorPayoutRequest.Status.PAID, InstructorPayoutRequest.Status.REJECTED}
            if target not in allowed:
                return Response({"status": "Choose processing, paid, or rejected."}, status=400)
            reference = str(request.data.get("payment_reference", "")).strip()[:160]
            note = str(request.data.get("admin_note", "")).strip()[:2000]
            if target == InstructorPayoutRequest.Status.PAID and not reference:
                return Response({"payment_reference": "A payment reference is required when marking a payout as paid."}, status=400)
            if target == InstructorPayoutRequest.Status.REJECTED and not note:
                return Response({"admin_note": "Provide a reason for rejecting the withdrawal request."}, status=400)
            previous = payout.status
            payout.status = target
            payout.payment_reference = reference if target == InstructorPayoutRequest.Status.PAID else payout.payment_reference
            payout.admin_note = note
            payout.processed_by = request.user
            payout.processed_at = timezone.now()
            payout.save(update_fields=["status", "payment_reference", "admin_note", "processed_by", "processed_at", "updated_at"])
            InstructorPayoutEvent.objects.create(
                payout_request=payout, actor=request.user, action="status_changed",
                from_status=previous, to_status=target, note=note or reference,
            )
        return Response(_payout_payload(payout, admin=True))

    def delete(self, request, request_id):
        with transaction.atomic():
            payout = get_object_or_404(
                InstructorPayoutRequest.objects.select_for_update().select_related("instructor"),
                request_id=request_id, deleted_at__isnull=True,
            )
            payout.deleted_at = timezone.now()
            payout.deleted_by = request.user
            payout.save(update_fields=["deleted_at", "deleted_by", "updated_at"])
            InstructorPayoutEvent.objects.create(
                payout_request=payout, actor=request.user, action="history_hidden",
                from_status=payout.status, to_status=payout.status,
                note="Admin removed this record from the active payout history.",
            )
        return Response(status=204)
