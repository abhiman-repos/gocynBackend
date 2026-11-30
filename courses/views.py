import hashlib
import io
import hmac
import json
import logging
import math
import os
import requests
import uuid
from decimal import Decimal
from pathlib import Path

from botocore.exceptions import ClientError
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.mail import EmailMessage
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Max
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.certificates.generate_certificate import make_certificate, verification_qr_uri
from courses.aws import abort_multipart, presigned_material_url, presigned_thumbnail_url, presigned_video_url, queue_video_scan, s3_client
from courses.models import Course, CourseCertificate, CourseCoupon, CourseEnrollment, CourseInvoice, CourseLesson, CourseLessonProgress, CourseMaterial, CoursePaymentOrder, CoursePromotionPaymentOrder, CourseReview, CourseReviewEvent, CourseSection, CourseVideo
from courses.promotions import grant_paid_promotion_order
from notifications.services import notify_course_approved
from courses.permissions import IsApprovedInstructor, get_instructor
from courses.serializers import (
    CourseReadSerializer,
    CourseWriteSerializer,
    LessonCreateSerializer,
    SectionCreateSerializer,
    CourseMaterialReadSerializer,
)
from instructors.authentication import InstructorTokenAuthentication
from superadmin.views import PartnerAdminTokenAuthentication


VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
}
MAX_S3_PARTS = 10_000
LEARNER_ACCESS_STATUSES = {
    Course.Status.PUBLISHED,
    Course.Status.DRAFT,
    Course.Status.PROCESSING,
    Course.Status.IN_REVIEW,
}
logger = logging.getLogger(__name__)


def _instructor_auth():
    return [InstructorTokenAuthentication]


def _require_course_review_after_edit(course, request, note):
    """Unpublish a live course when instructor changes content requiring review."""
    if course.status != Course.Status.PUBLISHED:
        return
    previous_status = course.status
    course.status = Course.Status.DRAFT
    course.review_note = ""
    course.reviewed_by = None
    course.reviewed_at = None
    course.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
    CourseReviewEvent.objects.create(
        course=course,
        instructor_actor=get_instructor(request),
        from_status=previous_status,
        to_status=course.status,
        note=note,
    )


def _course_queryset():
    return Course.objects.select_related("instructor", "instructor__profile", "reviewed_by").prefetch_related(
        "sections__lessons__video", "materials"
    )


class InstructorCourseListCreateView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        instructor = get_instructor(request)
        courses = _course_queryset().filter(
            instructor=instructor, archived_at__isnull=True
        ).annotate(enrollment_count=Count("enrollments", distinct=True))
        return Response(CourseReadSerializer(courses, many=True).data)

    def post(self, request):
        serializer = CourseWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        course = serializer.save(instructor=get_instructor(request), status=Course.Status.DRAFT)
        return Response(CourseReadSerializer(course).data, status=status.HTTP_201_CREATED)


class PublicCourseListView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        courses = _course_queryset().filter(status=Course.Status.PUBLISHED, archived_at__isnull=True)
        return Response([_public_course_payload(course, include_lessons=False) for course in courses])


class RecommendedCoursesView(APIView):
    """Personalized published courses, ranked from a learner's saved interests."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            interests = request.user.profile.career_interests or []
        except ObjectDoesNotExist:
            interests = []
        interests = [str(value).strip().casefold() for value in interests if str(value).strip()]
        enrolled_ids = CourseEnrollment.objects.filter(user=request.user).values_list("course_id", flat=True)
        courses = _course_queryset().filter(
            status=Course.Status.PUBLISHED, archived_at__isnull=True
        ).exclude(
            course_id__in=enrolled_ids
        ).annotate(enrollment_count=Count("enrollments", distinct=True))

        ranked = []
        for course in courses:
            outcomes = [str(value) for value in (course.learning_outcomes or [])]
            searchable = " ".join((course.title, course.description, course.category,
                                   course.level, " ".join(outcomes))).casefold()
            matched = [interest for interest in interests if interest in searchable]
            # Match category/title more strongly than broad description text.
            score = sum(
                5 if interest in course.category.casefold() else
                4 if interest in course.title.casefold() else
                2 if any(interest in outcome.casefold() for outcome in outcomes) else 1
                for interest in matched
            )
            ranked.append((score, course.enrollment_count, course, matched))

        ranked.sort(key=lambda item: (item[0], item[1], item[2].updated_at), reverse=True)
        results = []
        for score, _, course, matched in ranked[:20]:
            payload = _public_course_payload(course, include_lessons=False)
            payload["recommendation_reason"] = (
                f"Matches your interest in {', '.join(matched)}" if matched
                else "Popular with learners" if not interests
                else "Recommended for you"
            )
            payload["recommendation_score"] = score
            results.append(payload)
        return Response({"results": results, "interests": interests})


class PublicCourseDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, course_id):
        course = get_object_or_404(
            _course_queryset(), course_id=course_id, status=Course.Status.PUBLISHED
        )
        if course.archived_at and not (
            request.user.is_authenticated
            and CourseEnrollment.objects.filter(user=request.user, course=course).exists()
        ):
            raise Http404
        return Response(_public_course_payload(course, include_lessons=True))


class CourseReviewsView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, status=Course.Status.PUBLISHED)
        reviews = CourseReview.objects.filter(
            enrollment__course=course,
        ).select_related("enrollment__user")
        return Response({
            "count": reviews.count(),
            "average_rating": reviews.aggregate(value=Avg("rating"))["value"] or 0,
            "results": [{
                "id": str(review.review_id),
                "rating": review.rating,
                "comment": review.comment,
                "created_at": review.created_at,
                "updated_at": review.updated_at,
                "user_name": review.enrollment.user.full_name or "Learner",
            } for review in reviews[:100]],
        })

    def post(self, request, course_id):
        if not request.user or not request.user.is_authenticated:
            return Response({"detail": "Sign in to review this course."}, status=401)
        course = get_object_or_404(Course, course_id=course_id, status=Course.Status.PUBLISHED)
        enrollment = CourseEnrollment.objects.filter(user=request.user, course=course).first()
        if enrollment is None:
            return Response({"detail": "You must be enrolled in this course to leave a review."}, status=403)
        try:
            rating = int(request.data.get("rating"))
        except (TypeError, ValueError):
            return Response({"rating": "Provide a whole-number rating from 1 to 5."}, status=400)
        if rating < 1 or rating > 5:
            return Response({"rating": "Rating must be between 1 and 5."}, status=400)
        comment = str(request.data.get("comment", "")).strip()
        if len(comment) > 3000:
            return Response({"comment": "Reviews must be 3000 characters or fewer."}, status=400)
        review, created = CourseReview.objects.get_or_create(
            enrollment=enrollment,
            defaults={"rating": rating, "comment": comment},
        )
        if not created:
            return Response({"detail": "You have already reviewed this course."}, status=409)
        return Response({
            "id": str(review.review_id), "rating": review.rating,
            "comment": review.comment, "created_at": review.created_at,
            "updated_at": review.updated_at,
            "user_name": request.user.full_name or "Learner",
        }, status=201)



def _course_progress_payload(enrollment):
    lesson_ids = list(CourseLesson.objects.filter(section__course=enrollment.course).values_list("lesson_id", flat=True))
    completed_ids = set(enrollment.lesson_progress.filter(completed_at__isnull=False).values_list("lesson_id", flat=True))
    total = len(lesson_ids)
    return {"total_lessons": total, "completed_lessons": len(completed_ids), "progress": round(len(completed_ids) * 100 / total) if total else 0}


def _grant_paid_course_access(order, payment_id, amount_paise, currency):
    if not payment_id or currency != "INR" or int(amount_paise) != order.amount_paise:
        raise ValueError("Payment amount or currency does not match the course order.")
    with transaction.atomic():
        order = CoursePaymentOrder.objects.select_for_update().select_related("user", "course").get(
            payment_order_id=order.payment_order_id
        )
        if order.status == CoursePaymentOrder.Status.PAID and order.payment_id != payment_id:
            raise ValueError("This order was already fulfilled with a different payment.")
        if CoursePaymentOrder.objects.filter(payment_id=payment_id, status=CoursePaymentOrder.Status.PAID).exclude(
            payment_order_id=order.payment_order_id
        ).exists():
            raise ValueError("This payment has already been applied to another order.")
        enrollment, created = CourseEnrollment.objects.get_or_create(
            user=order.user,
            course=order.course,
            defaults={
                "payment_id": payment_id,
                "amount_paid": Decimal(order.amount_paise) / Decimal(100),
            },
        )
        if not created and not enrollment.payment_id:
            enrollment.payment_id = payment_id
            enrollment.amount_paid = Decimal(order.amount_paise) / Decimal(100)
            enrollment.save(update_fields=["payment_id", "amount_paid"])
        order.status = CoursePaymentOrder.Status.PAID
        order.payment_id = payment_id
        order.save(update_fields=["status", "payment_id", "updated_at"])
        invoice, created_invoice = CourseInvoice.objects.get_or_create(
            order=order,
            defaults={
                "invoice_number": f"GOC-{timezone.now():%Y%m%d}-{str(order.payment_order_id).split('-')[0].upper()}",
                "billing_address": order.billing_address,
                "list_amount_paise": order.list_amount_paise or order.amount_paise,
                "discount_amount_paise": order.discount_amount_paise,
                "paid_amount_paise": order.amount_paise,
            },
        )
        if created_invoice and order.coupon_id:
            CourseCoupon.objects.filter(coupon_id=order.coupon_id).update(redemption_count=F("redemption_count") + 1)
        return enrollment


class CourseEnrollmentView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, status=Course.Status.PUBLISHED)
        enrollment = CourseEnrollment.objects.filter(user=request.user, course=course).first()
        if course.archived_at and enrollment is None:
            return Response({"enrolled": False, "course_id": str(course.course_id)})
        if not enrollment:
            return Response({"enrolled": False, "course_id": str(course.course_id)})
        return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id), **_course_progress_payload(enrollment)})

    def post(self, request):
        course = get_object_or_404(
            Course, course_id=request.data.get("course_id"),
            status=Course.Status.PUBLISHED, archived_at__isnull=True,
        )
        enrollment = CourseEnrollment.objects.filter(user=request.user, course=course).first()
        if enrollment:
            return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id), **_course_progress_payload(enrollment)})
        if course.price > 0:
            return Response({"detail": "Payment is required to enroll in this course.", "code": "payment_required"}, status=402)
        enrollment, _ = CourseEnrollment.objects.get_or_create(user=request.user, course=course, defaults={"amount_paid": 0})
        return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id), **_course_progress_payload(enrollment)}, status=201)


def _billing_address(raw):
    if not isinstance(raw, dict):
        return None, {"billing_address": "Provide your billing address."}
    fields = ("full_name", "address_line1", "city", "state", "postal_code", "country")
    address = {key: str(raw.get(key, "")).strip()[:180] for key in fields}
    missing = [key for key, value in address.items() if not value]
    if missing:
        return None, {key: "This billing field is required." for key in missing}
    address["address_line2"] = str(raw.get("address_line2", "")).strip()[:180]
    address["phone"] = str(raw.get("phone", "")).strip()[:30]
    address["email"] = str(raw.get("email", "")).strip()[:254]
    return address, None


def _course_coupon_discount(course, code):
    if not code:
        return None, 0, None
    coupon = CourseCoupon.objects.filter(code=code.strip().upper(), active=True).first()
    now = timezone.now()
    if not coupon:
        return None, 0, "Coupon code is invalid or inactive."
    if coupon.course_id and coupon.course_id != course.course_id:
        return None, 0, "This coupon is not valid for this course."
    if coupon.instructor_id and coupon.instructor_id != course.instructor_id:
        return None, 0, "This coupon is not valid for this instructor's courses."
    if coupon.starts_at and coupon.starts_at > now:
        return None, 0, "This coupon is not active yet."
    if coupon.expires_at and coupon.expires_at <= now:
        return None, 0, "This coupon has expired."
    if coupon.max_redemptions is not None and coupon.redemption_count >= coupon.max_redemptions:
        return None, 0, "This coupon has reached its redemption limit."
    if coupon.discount_type == CourseCoupon.DiscountType.PERCENT:
        discount = int(course.price * min(coupon.discount_value, Decimal("100")) * 100 / Decimal("100"))
    else:
        discount = int(min(course.price, coupon.discount_value) * 100)
    if discount <= 0:
        return None, 0, "This coupon does not reduce the course price."
    discount = min(discount, int(course.price * 100))
    return coupon, discount, None


def _complete_zero_cost_coupon_enrollment(user, course, coupon, billing_address, list_amount_paise):
    """Grant a full-discount enrollment and record its coupon redemption atomically."""
    with transaction.atomic():
        course = Course.objects.select_for_update().get(course_id=course.course_id)
        current_list_amount_paise = int(course.price * 100)
        if course.status != Course.Status.PUBLISHED or current_list_amount_paise != list_amount_paise:
            return None, "The course changed during checkout. Refresh the page and try again."
        existing = CourseEnrollment.objects.filter(user=user, course=course).first()
        if existing:
            return existing, None

        coupon = CourseCoupon.objects.select_for_update().get(coupon_id=coupon.coupon_id)
        valid_coupon, discount_paise, error = _course_coupon_discount(course, coupon.code)
        if error:
            return None, error
        if not valid_coupon or discount_paise != current_list_amount_paise:
            return None, "The coupon no longer covers the full course price. Please apply it again."

        payment_order_id = uuid.uuid4()
        coupon_payment_id = f"COUPON-{payment_order_id.hex}"
        enrollment, created = CourseEnrollment.objects.get_or_create(
            user=user,
            course=course,
            defaults={
                "payment_id": coupon_payment_id,
                "amount_paid": Decimal("0"),
            },
        )
        if not created:
            return enrollment, None

        order = CoursePaymentOrder.objects.create(
            user=user,
            course=course,
            order_id=f"COUPON-{payment_order_id.hex}",
            payment_id=coupon_payment_id,
            amount_paise=0,
            list_amount_paise=list_amount_paise,
            discount_amount_paise=discount_paise,
            billing_address=billing_address,
            coupon=coupon,
            status=CoursePaymentOrder.Status.PAID,
        )
        CourseInvoice.objects.create(
            order=order,
            invoice_number=f"GOC-{timezone.now():%Y%m%d}-{str(order.payment_order_id).split('-')[0].upper()}",
            billing_address=billing_address,
            list_amount_paise=list_amount_paise,
            discount_amount_paise=discount_paise,
            paid_amount_paise=0,
        )
        CourseCoupon.objects.filter(coupon_id=coupon.coupon_id).update(
            redemption_count=F("redemption_count") + 1
        )
        return enrollment, None


class CoursePaymentOrderView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, course_id):
        course = get_object_or_404(
            Course, course_id=course_id, status=Course.Status.PUBLISHED,
            archived_at__isnull=True,
        )
        enrollment = CourseEnrollment.objects.filter(user=request.user, course=course).first()
        if enrollment:
            return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id)})
        if course.price <= 0:
            return Response({"detail": "This course is free. Enroll directly."}, status=400)
        billing_address, billing_errors = _billing_address(request.data.get("billing_address"))
        if billing_errors:
            return Response(billing_errors, status=400)
        coupon, discount_paise, coupon_error = _course_coupon_discount(course, request.data.get("coupon_code", ""))
        if coupon_error:
            return Response({"coupon_code": coupon_error}, status=400)
        list_amount_paise = int(course.price * 100)
        amount_paise = list_amount_paise - discount_paise
        if amount_paise == 0:
            enrollment, coupon_error = _complete_zero_cost_coupon_enrollment(
                request.user, course, coupon, billing_address, list_amount_paise
            )
            if coupon_error:
                return Response({"coupon_code": coupon_error}, status=400)
            return Response({
                "enrolled": True,
                "enrollment_id": str(enrollment.enrollment_id),
                "coupon_code": coupon.code,
                "list_amount": list_amount_paise,
                "discount_amount": discount_paise,
                "amount": 0,
            })
        if amount_paise < 100:
            return Response({"detail": "The discounted amount must be at least ₹1.00. Use a full-discount coupon or adjust the coupon value."}, status=400)
        key_id = getattr(settings, "RAZORPAY_KEY_ID", "")
        key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
        if not key_id or not key_secret:
            return Response({"detail": "Paid checkout is not configured. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET."}, status=503)
        try:
            response = requests.post(
                "https://api.razorpay.com/v1/orders",
                auth=(key_id, key_secret),
                json={
                    "amount": amount_paise, "currency": "INR",
                    "receipt": uuid.uuid4().hex[:40],
                    "notes": {"course_id": str(course.course_id), "user_id": str(request.user.pk)},
                },
                timeout=20,
            )
            response.raise_for_status()
            order_data = response.json()
        except (requests.RequestException, ValueError, KeyError):
            logger.exception("Razorpay order creation failed for course %s", course.course_id)
            return Response({"detail": "Payment provider could not start checkout. Please try again."}, status=503)
        if order_data.get("amount") != amount_paise or order_data.get("currency") != "INR" or not order_data.get("id"):
            logger.error("Razorpay returned unexpected order data for course %s", course.course_id)
            return Response({"detail": "Payment provider returned invalid order details."}, status=502)
        CoursePaymentOrder.objects.create(
            user=request.user, course=course, order_id=order_data["id"], amount_paise=amount_paise,
            list_amount_paise=list_amount_paise, discount_amount_paise=discount_paise,
            billing_address=billing_address, coupon=coupon,
        )
        return Response({
            "key_id": key_id, "order_id": order_data["id"], "amount": amount_paise,
            "currency": "INR", "course_name": course.title,
            "list_amount": list_amount_paise, "discount_amount": discount_paise,
            "coupon_code": coupon.code if coupon else "", "billing_address": billing_address,
        }, status=201)


class CourseCouponQuoteView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, course_id):
        course = get_object_or_404(
            Course, course_id=course_id, status=Course.Status.PUBLISHED,
            archived_at__isnull=True,
        )
        if course.price <= 0:
            return Response({"detail": "Coupons apply to paid courses only."}, status=400)
        coupon, discount, error = _course_coupon_discount(course, request.data.get("coupon_code", ""))
        if error:
            return Response({"coupon_code": error}, status=400)
        return Response({"code": coupon.code, "discount_amount": discount,
                         "list_amount": int(course.price * 100),
                         "payable_amount": int(course.price * 100) - discount})


class MyCourseInvoicesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        invoices = CourseInvoice.objects.filter(order__user=request.user).select_related("order__course")
        return Response({"results": [{
            "invoice_id": str(invoice.invoice_id), "invoice_number": invoice.invoice_number,
            "course_id": str(invoice.order.course_id), "course_title": invoice.order.course.title,
            "billing_address": invoice.billing_address,
            "list_amount_paise": invoice.list_amount_paise,
            "discount_amount_paise": invoice.discount_amount_paise,
            "paid_amount_paise": invoice.paid_amount_paise,
            "issued_at": invoice.issued_at,
        } for invoice in invoices]})


def _coupon_payload(coupon):
    return {"coupon_id": str(coupon.coupon_id), "code": coupon.code,
            "discount_type": coupon.discount_type, "discount_value": str(coupon.discount_value),
            "course_id": str(coupon.course_id) if coupon.course_id else None,
            "instructor_id": str(coupon.instructor_id) if coupon.instructor_id else None,
            "active": coupon.active, "starts_at": coupon.starts_at, "expires_at": coupon.expires_at,
            "max_redemptions": coupon.max_redemptions, "redemption_count": coupon.redemption_count}


def _create_course_coupon(request, *, instructor=None):
    data = request.data
    code = str(data.get("code", "")).strip().upper()
    discount_type = data.get("discount_type")
    try:
        value = Decimal(str(data.get("discount_value")))
    except Exception:
        return None, {"discount_value": "Enter a valid discount amount."}
    if not code or len(code) > 40 or not code.replace("-", "").replace("_", "").isalnum():
        return None, {"code": "Use 1–40 letters, numbers, hyphens, or underscores."}
    if discount_type not in {CourseCoupon.DiscountType.PERCENT, CourseCoupon.DiscountType.FIXED}:
        return None, {"discount_type": "Choose percent or fixed."}
    if value <= 0 or (discount_type == CourseCoupon.DiscountType.PERCENT and value > 100):
        return None, {"discount_value": "Discount must be positive; percentage cannot exceed 100."}
    course = None
    course_id = data.get("course_id")
    if course_id:
        course = get_object_or_404(Course, course_id=course_id, instructor=instructor) if instructor else get_object_or_404(Course, course_id=course_id)
    try:
        coupon = CourseCoupon.objects.create(
            code=code, discount_type=discount_type, discount_value=value,
            course=course, instructor=instructor,
            created_by=None if instructor else request.user,
            expires_at=data.get("expires_at") or None,
            max_redemptions=data.get("max_redemptions") or None,
            active=data.get("active", True) is not False,
        )
    except IntegrityError:
        return None, {"code": "That coupon code already exists."}
    return coupon, None


class InstructorCourseCouponsView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        coupons = CourseCoupon.objects.filter(instructor=get_instructor(request)).select_related("course")
        return Response({"results": [_coupon_payload(coupon) for coupon in coupons]})

    def post(self, request):
        coupon, errors = _create_course_coupon(request, instructor=get_instructor(request))
        if errors:
            return Response(errors, status=400)
        return Response(_coupon_payload(coupon), status=201)


class InstructorCourseCouponDetailView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def patch(self, request, coupon_id):
        coupon = get_object_or_404(
            CourseCoupon,
            coupon_id=coupon_id,
            instructor=get_instructor(request),
        )
        if "active" not in request.data or not isinstance(request.data["active"], bool):
            return Response({"active": "Provide a true or false value."}, status=400)
        coupon.active = request.data["active"]
        coupon.save(update_fields=["active"])
        return Response(_coupon_payload(coupon))

    def delete(self, request, coupon_id):
        coupon = get_object_or_404(
            CourseCoupon,
            coupon_id=coupon_id,
            instructor=get_instructor(request),
        )
        if coupon.redemption_count:
            return Response(
                {"detail": "A coupon with confirmed uses cannot be deleted. Deactivate it to preserve its usage history."},
                status=status.HTTP_409_CONFLICT,
            )
        coupon.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdminCourseCouponsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        coupons = CourseCoupon.objects.select_related("course", "instructor")
        return Response({"results": [_coupon_payload(coupon) for coupon in coupons]})

    def post(self, request):
        coupon, errors = _create_course_coupon(request)
        if errors:
            return Response(errors, status=400)
        return Response(_coupon_payload(coupon), status=201)


class AdminCourseCouponDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def patch(self, request, coupon_id):
        coupon = get_object_or_404(CourseCoupon, coupon_id=coupon_id)
        if "active" in request.data:
            if not isinstance(request.data["active"], bool):
                return Response({"active": "Provide a true or false value."}, status=400)
            coupon.active = request.data["active"]
            coupon.save(update_fields=["active"])
        return Response(_coupon_payload(coupon))

    def delete(self, request, coupon_id):
        coupon = get_object_or_404(CourseCoupon, coupon_id=coupon_id)
        if coupon.redemption_count:
            return Response(
                {"detail": "A coupon with confirmed uses cannot be deleted. Deactivate it to preserve its usage history."},
                status=status.HTTP_409_CONFLICT,
            )
        coupon.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CoursePaymentVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, course_id):
        order_id = str(request.data.get("razorpay_order_id", ""))
        payment_id = str(request.data.get("razorpay_payment_id", ""))
        signature = str(request.data.get("razorpay_signature", ""))
        order = get_object_or_404(
            CoursePaymentOrder.objects.select_related("course"),
            order_id=order_id, course_id=course_id, user=request.user,
        )
        if order.status == CoursePaymentOrder.Status.PAID:
            enrollment = get_object_or_404(CourseEnrollment, user=request.user, course_id=course_id)
            return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id), **_course_progress_payload(enrollment)})
        if order.course.status != Course.Status.PUBLISHED:
            return Response({"detail": "This course is no longer available for purchase."}, status=409)
        secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
        expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest() if secret and payment_id else ""
        if not expected or not hmac.compare_digest(expected, signature):
            return Response({"detail": "Payment signature could not be verified."}, status=400)
        try:
            payment_response = requests.get(
                f"https://api.razorpay.com/v1/payments/{payment_id}",
                auth=(settings.RAZORPAY_KEY_ID, secret), timeout=20,
            )
            payment_response.raise_for_status()
            payment = payment_response.json()
            try:
                payment_amount = int(payment.get("amount", 0))
            except (TypeError, ValueError):
                payment_amount = 0
            if (payment.get("order_id") != order_id or payment_amount != order.amount_paise
                    or payment.get("currency") != "INR"):
                return Response({"detail": "Payment does not match this order and course amount."}, status=402)
            if payment.get("status") == "authorized":
                capture_response = requests.post(
                    f"https://api.razorpay.com/v1/payments/{payment_id}/capture",
                    auth=(settings.RAZORPAY_KEY_ID, secret),
                    json={"amount": order.amount_paise, "currency": "INR"}, timeout=20,
                )
                capture_response.raise_for_status()
                payment = capture_response.json()
        except (requests.RequestException, ValueError):
            logger.exception("Razorpay payment verification failed for %s", payment_id)
            return Response({"detail": "Payment verification is temporarily unavailable. Please retry."}, status=503)
        try:
            payment_amount = int(payment.get("amount", 0))
        except (TypeError, ValueError):
            payment_amount = 0
        if (payment.get("order_id") != order_id or payment.get("status") != "captured"
                or payment_amount != order.amount_paise
                or payment.get("currency") != "INR"):
            return Response({"detail": "Payment is not captured for the expected amount."}, status=402)
        try:
            enrollment = _grant_paid_course_access(
                order, payment_id, payment.get("amount", -1), payment.get("currency", "")
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"enrolled": True, "enrollment_id": str(enrollment.enrollment_id), **_course_progress_payload(enrollment)})


class RazorpayCourseWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "")
        signature = request.headers.get("X-Razorpay-Signature", "")
        expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest() if secret else ""
        if not expected or not signature or not hmac.compare_digest(expected, signature):
            return Response({"detail": "Invalid webhook signature."}, status=400)
        try:
            event = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return Response({"detail": "Invalid webhook payload."}, status=400)
        if event.get("event") != "order.paid":
            return Response({"received": True})
        payload = event.get("payload", {})
        payment = payload.get("payment", {}).get("entity", {})
        gateway_order = payload.get("order", {}).get("entity", {})
        order_id = gateway_order.get("id") or payment.get("order_id")
        promotion_order = CoursePromotionPaymentOrder.objects.filter(razorpay_order_id=order_id).first()
        if promotion_order:
            if (payment.get("order_id") != promotion_order.razorpay_order_id
                    or gateway_order.get("amount_paid", payment.get("amount")) != promotion_order.amount_paise
                    or payment.get("amount") != promotion_order.amount_paise
                    or payment.get("currency") != "INR"):
                return Response({"detail": "Payment amount or currency does not match the campaign order."}, status=400)
            if payment.get("status") != "captured":
                return Response({"detail": "Webhook payment is not captured."}, status=400)
            try:
                grant_paid_promotion_order(promotion_order, payment.get("id", ""))
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=409)
            return Response({"received": True})
        order = CoursePaymentOrder.objects.filter(order_id=order_id).first()
        if not order:
            return Response({"detail": "Payment order not found."}, status=404)
        if gateway_order.get("amount_paid", payment.get("amount")) != order.amount_paise:
            return Response({"detail": "Payment amount does not match the course order."}, status=400)
        if payment.get("status") != "captured":
            return Response({"detail": "Webhook payment is not captured."}, status=400)
        try:
            _grant_paid_course_access(
                order, payment.get("id", ""), payment.get("amount", -1), payment.get("currency", "")
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"received": True})


class CourseLearningView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, course_id):
        enrollment = get_object_or_404(
            CourseEnrollment.objects.select_related("course", "course__instructor", "course__instructor__profile"),
            user=request.user, course_id=course_id, course__status__in=LEARNER_ACCESS_STATUSES,
        )
        course = enrollment.course
        lesson_progress = {
            str(row.lesson_id): row
            for row in enrollment.lesson_progress.all()
        }
        sections = []
        for section in course.sections.prefetch_related("lessons__video").all():
            lessons = []
            for lesson in section.lessons.all():
                video = getattr(lesson, "video", None)
                progress = lesson_progress.get(str(lesson.lesson_id))
                lessons.append({"lesson_id": str(lesson.lesson_id), "title": lesson.title, "description": lesson.description,
                    "duration_seconds": video.duration_seconds if video else None,
                    "video_url": presigned_video_url(video, expires=900) if video else "",
                    "completed": bool(progress and progress.completed_at),
                    "completed_at": progress.completed_at if progress else None,
                    "last_position_seconds": progress.last_position_seconds if progress else 0})
            sections.append({"section_id": str(section.section_id), "title": section.title, "lessons": lessons})
        materials = CourseMaterialReadSerializer(course.materials.all(), many=True).data
        instructor_profile = getattr(course.instructor, "profile", None)
        course_payload = {
            "course_id": str(course.course_id), "title": course.title,
            "description": course.description, "category": course.category,
            "level": course.level, "duration": course.duration,
            "price": "Free" if course.price <= 0 else str(course.price),
            "thumbnail_url": presigned_thumbnail_url(course.thumbnail_key),
            "imageUrl": presigned_thumbnail_url(course.thumbnail_key),
            "instructor": instructor_profile.full_name if instructor_profile else course.instructor.email,
            "status": course.status,
        }
        return Response({"course_id": str(course.course_id), "course": course_payload, "sections": sections, "materials": materials,
            "learning_outcomes": course.learning_outcomes, "prerequisites": course.prerequisites,
            **_course_progress_payload(enrollment)})


class MyCourseEnrollmentsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        enrollments = CourseEnrollment.objects.filter(
            user=request.user,
        ).select_related("course").prefetch_related("lesson_progress")
        results = []
        for enrollment in enrollments:
            course = enrollment.course
            results.append({
                "enrollment_id": str(enrollment.enrollment_id),
                "course_id": str(course.course_id),
                "title": course.title,
                "category": course.category,
                "level": course.level,
                "duration": course.duration,
                "price": "Free" if course.price <= 0 else str(course.price),
                "course_status": course.status,
                "access_available": course.status in LEARNER_ACCESS_STATUSES,
                "thumbnail_url": presigned_thumbnail_url(course.thumbnail_key),
                "enrolled_at": enrollment.created_at,
                **_course_progress_payload(enrollment),
            })
        return Response({"count": len(results), "enrollments": results})


class CourseLessonProgressView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, course_id, lesson_id):
        enrollment = get_object_or_404(CourseEnrollment, user=request.user, course_id=course_id, course__status__in=LEARNER_ACCESS_STATUSES)
        lesson = get_object_or_404(CourseLesson, lesson_id=lesson_id, section__course_id=course_id)
        progress, _ = CourseLessonProgress.objects.get_or_create(enrollment=enrollment, lesson=lesson)
        if progress.completed_at is None:
            progress.completed_at = timezone.now()
            progress.save(update_fields=["completed_at", "updated_at"])
        payload = _course_progress_payload(enrollment)
        if payload["progress"] == 100 and payload["total_lessons"] > 0 and enrollment.course.certificate_delivery == Course.CertificateDelivery.AUTOMATIC:
            try:
                certificate, _ = _issue_course_certificate(enrollment)
                payload.update({"certificate_issued": True, "certificate_id": str(certificate.certificate_id)})
            except Exception:
                logger.exception("Automatic certificate delivery failed for enrollment %s", enrollment.enrollment_id)
                payload["certificate_issued"] = False
                payload["certificate_delivery_error"] = "Automatic certificate delivery failed; please contact the instructor."
        return Response(payload)


class CourseLessonPlaybackView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, course_id, lesson_id):
        enrollment = get_object_or_404(
            CourseEnrollment.objects.select_related("course"),
            user=request.user, course_id=course_id, course__status__in=LEARNER_ACCESS_STATUSES,
        )
        lesson = get_object_or_404(CourseLesson.objects.select_related("video"), lesson_id=lesson_id, section__course_id=course_id)
        raw_position = request.data.get("position_seconds")
        if isinstance(raw_position, bool):
            return Response({"detail": "Playback position must be a whole number of seconds."}, status=400)
        try:
            position = int(raw_position)
        except (TypeError, ValueError):
            return Response({"detail": "Playback position must be a whole number of seconds."}, status=400)
        if position < 0 or position > 43_200:
            return Response({"detail": "Playback position is outside the allowed range."}, status=400)
        duration = getattr(getattr(lesson, "video", None), "duration_seconds", None)
        if duration:
            position = min(position, duration)
        progress, _ = CourseLessonProgress.objects.get_or_create(enrollment=enrollment, lesson=lesson)
        if progress.last_position_seconds != position:
            progress.last_position_seconds = position
            progress.save(update_fields=["last_position_seconds", "updated_at"])
        return Response({"lesson_id": str(lesson.lesson_id), "position_seconds": progress.last_position_seconds,
            "completed": progress.completed_at is not None})


class InstructorCourseEnrollmentsView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        instructor = get_instructor(request)
        queryset = CourseEnrollment.objects.filter(course__instructor=instructor).select_related("user", "course").prefetch_related("lesson_progress")
        total_count = queryset.count()
        try:
            has_pagination = "limit" in request.query_params or "offset" in request.query_params
            limit = min(max(int(request.query_params.get("limit", total_count or 1)), 1), 100) if has_pagination else total_count
            offset = max(int(request.query_params.get("offset", 0)), 0) if has_pagination else 0
        except (TypeError, ValueError):
            return Response({"detail": "limit and offset must be whole numbers."}, status=400)
        if has_pagination:
            queryset = queryset[offset:offset + limit]
        results = []
        for enrollment in queryset:
            progress = _course_progress_payload(enrollment)
            certificate = getattr(enrollment, "certificate", None)
            results.append({"id": str(enrollment.enrollment_id), "student": enrollment.user.full_name or enrollment.user.email,
                "email": enrollment.user.email, "course": enrollment.course.title, "course_id": str(enrollment.course_id),
                "date": enrollment.created_at, "status": "Completed" if progress["progress"] == 100 else "Active",
                "progress": progress["progress"], "completed_lessons": progress["completed_lessons"],
                "total_lessons": progress["total_lessons"], "amount_paid": str(enrollment.amount_paid),
                "certificate_issued": certificate is not None,
                "certificate_delivery": enrollment.course.certificate_delivery,
                "certificate_id": str(certificate.certificate_id) if certificate else None})
        return Response({
            "count": total_count,
            "limit": limit,
            "offset": offset,
            "next_offset": offset + limit if offset + limit < total_count else None,
            "results": results,
        })


class InstructorCourseEnrollmentDetailView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request, enrollment_id):
        enrollment = get_object_or_404(
            CourseEnrollment.objects.select_related("user", "course").prefetch_related(
                "lesson_progress__lesson__section"
            ),
            enrollment_id=enrollment_id,
            course__instructor=get_instructor(request),
        )
        progress = _course_progress_payload(enrollment)
        completed = {
            str(progress_row.lesson_id): progress_row.completed_at
            for progress_row in enrollment.lesson_progress.filter(completed_at__isnull=False)
        }
        sections = []
        for section in enrollment.course.sections.prefetch_related("lessons").all():
            sections.append({
                "section_id": str(section.section_id),
                "title": section.title,
                "lessons": [{
                    "lesson_id": str(lesson.lesson_id),
                    "title": lesson.title,
                    "completed": str(lesson.lesson_id) in completed,
                    "completed_at": completed.get(str(lesson.lesson_id)),
                } for lesson in section.lessons.all()],
            })
        certificate = getattr(enrollment, "certificate", None)
        return Response({
            "id": str(enrollment.enrollment_id),
            "student": enrollment.user.full_name or enrollment.user.email,
            "email": enrollment.user.email,
            "course": enrollment.course.title,
            "course_id": str(enrollment.course_id),
            "course_status": enrollment.course.status,
            "certificate_delivery": enrollment.course.certificate_delivery,
            "date": enrollment.created_at,
            "status": "Completed" if progress["progress"] == 100 else "Active",
            "amount_paid": str(enrollment.amount_paid),
            **progress,
            "sections": sections,
            "certificate_issued": certificate is not None,
            "certificate_id": str(certificate.certificate_id) if certificate else None,
            "certificate_issued_at": certificate.issued_at if certificate else None,
        })


def _issue_course_certificate(enrollment):
    """Create a certificate and email its PDF exactly once for a completed enrollment."""
    with transaction.atomic():
        enrollment = CourseEnrollment.objects.select_for_update().select_related(
            "user", "course"
        ).get(enrollment_id=enrollment.enrollment_id)
        progress = _course_progress_payload(enrollment)
        if progress["total_lessons"] == 0 or progress["progress"] < 100:
            raise ValueError("The student must complete every course lesson before a certificate can be issued.")
        existing = CourseCertificate.objects.filter(enrollment=enrollment).first()
        if existing:
            return existing, False
        completion_time = enrollment.lesson_progress.filter(
            completed_at__isnull=False,
        ).aggregate(value=Max("completed_at"))["value"]
        certificate = CourseCertificate.objects.create(enrollment=enrollment)
        pdf_buffer = io.BytesIO()
        make_certificate(
            enrollment.user.full_name or enrollment.user.email,
            enrollment.course.title,
            completed_on=timezone.localtime(completion_time).date(),
            started_on=timezone.localtime(enrollment.created_at).date(),
            out_path=pdf_buffer,
            description=f"Successfully completed all required lessons and outcomes of {enrollment.course.title}.",
            cert_id=str(certificate.certificate_id),
        )
        message = EmailMessage(
            subject=f"Your course certificate: {enrollment.course.title}",
            body=(
                f"Hello {enrollment.user.full_name or 'Learner'},\n\n"
                f"Congratulations on completing {enrollment.course.title}. "
                "Your certificate is attached and is also available in your Gocyn profile at https://www.gocyn.com/profile/certificates.\n\n"
                "Gocyn"
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[enrollment.user.email],
        )
        message.attach(
            f"Certificate-{certificate.certificate_id}.pdf",
            pdf_buffer.getvalue(),
            "application/pdf",
        )
        if message.send(fail_silently=False) != 1:
            raise RuntimeError("Certificate email was not accepted by the mail backend.")
        return certificate, True


class InstructorIssueCourseCertificateView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, enrollment_id):
        instructor = get_instructor(request)
        enrollment = get_object_or_404(
            CourseEnrollment.objects.select_related("course", "user"),
            enrollment_id=enrollment_id, course__instructor=instructor,
            course__status=Course.Status.PUBLISHED,
        )
        if enrollment.course.certificate_delivery != Course.CertificateDelivery.MANUAL:
            return Response({"detail": "This course is configured to send certificates automatically after completion."}, status=409)
        progress = _course_progress_payload(enrollment)
        if progress["total_lessons"] == 0 or progress["progress"] < 100:
            return Response({"detail": "The student must complete every course lesson before a certificate can be issued."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            certificate, created = _issue_course_certificate(enrollment)
        except Exception:
            logger.exception("Could not generate and send course certificate for enrollment %s", enrollment.enrollment_id)
            return Response({"detail": "Could not generate and email the certificate. Please retry."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"certificate_id": str(certificate.certificate_id), "issued_at": certificate.issued_at, "completed_at": completion_time}, status=status.HTTP_201_CREATED)


class MyCourseCertificatesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        certificates = CourseCertificate.objects.filter(enrollment__user=request.user).select_related("enrollment__course", "enrollment__user")
        return Response({"certificates": [{
            "id": str(c.certificate_id), "certificateId": str(c.certificate_id),
            "title": c.enrollment.course.title, "course": c.enrollment.course.title,
            "issuedDate": c.issued_at, "issued_at": c.issued_at,
        } for c in certificates]})


class CourseCertificateDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, certificate_id):
        certificate = get_object_or_404(CourseCertificate.objects.select_related("enrollment__course", "enrollment__user"), certificate_id=certificate_id, enrollment__user=request.user)
        enrollment = certificate.enrollment
        completed_at = enrollment.lesson_progress.filter(
            completed_at__isnull=False,
        ).aggregate(value=Max("completed_at"))["value"]
        return Response({"valid": True, "certificate_type": "course", "certificate_id": str(certificate.certificate_id),
            "user_name": enrollment.user.full_name or enrollment.user.email,
            "user_email": enrollment.user.email, "course_title": enrollment.course.title,
            "internship_title": enrollment.course.title, "start_date": enrollment.created_at,
            "description": "Successfully completed all required course lessons and outcomes.",
            "issued_at": certificate.issued_at, "completed_at": completed_at,
            "qr_code": verification_qr_uri(str(certificate.certificate_id))})


class PublicCourseCertificateVerificationView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, certificate_id):
        certificate = get_object_or_404(
            CourseCertificate.objects.select_related(
                "enrollment__course", "enrollment__user", "enrollment__course__instructor",
                "enrollment__course__instructor__profile",
            ),
            certificate_id=certificate_id,
        )
        enrollment = certificate.enrollment
        try:
            profile = enrollment.course.instructor.profile
        except ObjectDoesNotExist:
            profile = None
        completed_at = enrollment.lesson_progress.filter(
            completed_at__isnull=False,
        ).aggregate(value=Max("completed_at"))["value"]
        return Response({
            "valid": True,
            "certificate_type": "course",
            "certificate_id": str(certificate.certificate_id),
            "user_name": enrollment.user.full_name or "Learner",
            "course_title": enrollment.course.title,
            "internship_title": enrollment.course.title,
            "instructor_name": profile.full_name if profile else "Gocyn instructor",
            "issued_at": certificate.issued_at,
            "completed_at": completed_at,
        })


def _public_course_payload(course, include_lessons):
    instructor_profile = getattr(course.instructor, "profile", None)
    section_payload = [{
        "section_id": str(section.section_id),
        "title": section.title,
        "lessons": [{
            "lesson_id": str(lesson.lesson_id),
            "title": lesson.title,
            "description": lesson.description,
            "position": lesson.position,
            "is_preview": lesson.is_preview,
            "duration_seconds": lesson.video.duration_seconds if hasattr(lesson, "video") else None,
        } for lesson in section.lessons.all()],
    } for section in course.sections.all()] if include_lessons else []
    payload = {
        "_id": str(course.course_id),
        "id": str(course.course_id),
        "title": course.title,
        "description": course.description,
        "category": course.category,
        "level": course.level,
        "instructor": instructor_profile.full_name if instructor_profile else course.instructor.email,
        "price": "Free" if course.price <= 0 else str(course.price),
        "duration": course.duration,
        "published_at": course.reviewed_at if course.status == Course.Status.PUBLISHED else None,
        "updated_at": course.updated_at,
        "imageUrl": presigned_thumbnail_url(course.thumbnail_key),
        "thumbnail_url": presigned_thumbnail_url(course.thumbnail_key),
        "thumbnail": presigned_thumbnail_url(course.thumbnail_key),
        "learning_outcomes": course.learning_outcomes,
        "prerequisites": course.prerequisites,
        "requirements": course.prerequisites,
        "youtube": "",
        "sections": section_payload,
        "curriculum": section_payload,
        "materials": [{"material_id": str(item.material_id), "title": item.title, "original_name": item.original_name, "size_bytes": item.size_bytes} for item in course.materials.all()],
    }
    if include_lessons:
        review_qs = CourseReview.objects.filter(enrollment__course=course).select_related("enrollment__user")
        payload["reviews"] = [{
            "id": str(review.review_id), "rating": review.rating, "comment": review.comment,
            "created_at": review.created_at,
            "user_name": review.enrollment.user.full_name or "Learner",
        } for review in review_qs[:100]]
        payload["reviewsCount"] = review_qs.count()
        payload["avgRating"] = review_qs.aggregate(value=Avg("rating"))["value"] or 0
        suggested = Course.objects.filter(
            status=Course.Status.PUBLISHED, archived_at__isnull=True,
            category__iexact=course.category,
        ).exclude(course_id=course.course_id).select_related("instructor", "instructor__profile").order_by("-created_at")[:4]
        payload["relatedCourses"] = [{
            "_id": str(item.course_id), "id": str(item.course_id), "title": item.title,
            "description": item.description, "category": item.category, "level": item.level,
            "duration": item.duration,
            "instructor": item.instructor.profile.full_name if hasattr(item.instructor, "profile") else item.instructor.email,
            "price": "Free" if item.price <= 0 else str(item.price),
            "imageUrl": presigned_thumbnail_url(item.thumbnail_key),
            "thumbnail_url": presigned_thumbnail_url(item.thumbnail_key),
        } for item in suggested]
    return payload


class InstructorCourseDetailView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def _get_course(self, request, course_id):
        return get_object_or_404(
            _course_queryset(), course_id=course_id,
            instructor=get_instructor(request), archived_at__isnull=True,
        )

    def get(self, request, course_id):
        return Response(CourseReadSerializer(self._get_course(request, course_id)).data)

    def patch(self, request, course_id):
        course = self._get_course(request, course_id)
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course metadata cannot change while moderation or admin review is running."}, status=409)
        serializer = CourseWriteSerializer(course, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        previous_status = course.status
        course = serializer.save(
            status=Course.Status.DRAFT, review_note="", reviewed_by=None, reviewed_at=None
        )
        if previous_status == Course.Status.PUBLISHED:
            CourseReviewEvent.objects.create(
                course=course, instructor_actor=get_instructor(request),
                from_status=previous_status, to_status=course.status,
                note="Instructor edited published course details. Course returned to draft for review.",
            )
        return Response(CourseReadSerializer(course).data)

    def delete(self, request, course_id):
        course = self._get_course(request, course_id)
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course cannot be deleted while video moderation or admin review is in progress."}, status=409)
        # Retain purchased content and learner/payment records after catalog removal.
        if course.enrollments.exists() or course.payment_orders.exists():
            course.archived_at = timezone.now()
            course.save(update_fields=["archived_at", "updated_at"])
            return Response(status=status.HTTP_204_NO_CONTENT)
        videos = CourseVideo.objects.filter(lesson__section__course=course)
        client = s3_client()
        try:
            for video in videos:
                if video.multipart_upload_id:
                    abort_multipart(video)
                client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
                if video.thumbnail_key:
                    client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.thumbnail_key)
            for material in course.materials.all():
                client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=material.object_key)
            if course.thumbnail_key:
                client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=course.thumbnail_key)
        except ClientError:
            return Response({"detail": "Could not remove course video storage."}, status=503)
        course.delete()
        return Response(status=204)


class InstructorCourseSubmitView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, instructor=get_instructor(request), archived_at__isnull=True)
        videos = CourseVideo.objects.filter(lesson__section__course=course)
        if not videos.exists():
            return Response({"detail": "Add at least one lesson video before submitting the course."}, status=400)
        if videos.filter(scan_status=CourseVideo.ScanStatus.UPLOADING).exists():
            return Response({"detail": "Finish uploading all videos before submitting."}, status=409)
        with transaction.atomic():
            course = Course.objects.select_for_update().get(course_id=course_id)
            old_status = course.status
            pending = videos.exclude(scan_status__in=[
                CourseVideo.ScanStatus.CLEAN,
                CourseVideo.ScanStatus.FLAGGED,
                CourseVideo.ScanStatus.MANUAL_REVIEW,
                CourseVideo.ScanStatus.FAILED,
            ]).exists()
            course.status = Course.Status.PROCESSING if pending else Course.Status.IN_REVIEW
            course.review_note = ""
            course.reviewed_by = None
            course.reviewed_at = None
            course.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
            CourseReviewEvent.objects.create(
                course=course, instructor_actor=get_instructor(request), from_status=old_status,
                to_status=course.status, note="Instructor submitted course for review.",
            )
        return Response(CourseReadSerializer(_course_queryset().get(course_id=course_id)).data, status=202)


class InstructorSectionCreateView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, instructor=get_instructor(request), archived_at__isnull=True)
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course is under review and cannot be edited."}, status=409)
        serializer = SectionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            course = Course.objects.select_for_update().get(course_id=course.course_id)
            if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
                return Response({"detail": "Course is under review and cannot be edited."}, status=409)
            existing_sections = list(course.sections.order_by("position", "section_id"))
            for index, item in enumerate(existing_sections):
                if item.position != index:
                    item.position = index
            CourseSection.objects.bulk_update(existing_sections, ["position"])
            section = serializer.save(course=course, position=len(existing_sections))
        _require_course_review_after_edit(course, request, f"Instructor added module '{section.title}'. Course returned to draft for review.")
        return Response({"section_id": str(section.section_id), "title": section.title, "position": section.position}, status=201)


class InstructorCourseModulesView(InstructorSectionCreateView):
    """Module-named API alias for the course curriculum's section records."""

    def post(self, request, course_id):
        response = super().post(request, course_id)
        if response.status_code == status.HTTP_201_CREATED:
            response.data["module_id"] = response.data["section_id"]
        return response


class InstructorCourseModuleDetailView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def patch(self, request, section_id):
        section = get_object_or_404(
            CourseSection.objects.select_related("course"),
            section_id=section_id,
            course__instructor=get_instructor(request),
            course__archived_at__isnull=True,
        )
        with transaction.atomic():
            course = Course.objects.select_for_update().get(course_id=section.course_id)
            if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
                return Response({"detail": "Course modules cannot change while moderation or admin review is running."}, status=409)

            section = CourseSection.objects.select_for_update().get(
                section_id=section_id, course=course
            )
            serializer = SectionCreateSerializer(section, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            old_position = section.position
            section = serializer.save(position=old_position)

            ordered_sections = list(course.sections.order_by("position", "section_id"))
            target_position = serializer.validated_data.get("position", old_position)
            ordered_sections.remove(section)
            insert_at = max(0, min(int(target_position), len(ordered_sections)))
            ordered_sections.insert(insert_at, section)
            for index, item in enumerate(ordered_sections):
                if item.position != index:
                    item.position = index
            CourseSection.objects.bulk_update(ordered_sections, ["position"])
            section.position = insert_at

            previous_status = course.status
            if previous_status == Course.Status.PUBLISHED:
                course.status = Course.Status.DRAFT
                course.review_note = ""
                course.reviewed_by = None
                course.reviewed_at = None
                course.save(update_fields=[
                    "status", "review_note", "reviewed_by", "reviewed_at", "updated_at"
                ])
                CourseReviewEvent.objects.create(
                    course=course,
                    instructor_actor=get_instructor(request),
                    from_status=previous_status,
                    to_status=course.status,
                    note=f"Instructor updated module '{section.title}'. Course returned to draft for review.",
                )

        return Response({
            "section_id": str(section.section_id),
            "module_id": str(section.section_id),
            "title": section.title,
            "position": section.position,
            "course_status": course.status,
        })

    def delete(self, request, section_id):
        section = get_object_or_404(
            CourseSection.objects.select_related("course"),
            section_id=section_id,
            course__instructor=get_instructor(request),
            course__archived_at__isnull=True,
        )
        course = section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course under review cannot be edited."}, status=409)

        videos = list(CourseVideo.objects.filter(lesson__section=section))
        try:
            client = s3_client()
            for video in videos:
                if video.multipart_upload_id:
                    abort_multipart(video)
                else:
                    client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
                if video.thumbnail_key:
                    client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.thumbnail_key)
        except ClientError:
            logger.exception("Failed to remove storage for module %s", section.section_id)
            return Response({"detail": "Could not remove one or more lesson videos. The module was kept; retry removal."}, status=503)

        module_title = section.title
        with transaction.atomic():
            section.delete()
            remaining = list(course.sections.order_by("position", "section_id"))
            for index, item in enumerate(remaining):
                if item.position != index:
                    item.position = index
            CourseSection.objects.bulk_update(remaining, ["position"])
        _require_course_review_after_edit(course, request, f"Instructor removed module '{module_title}' and its lessons. Course returned to draft for review.")
        return Response(status=204)


class InstructorLessonCreateView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, section_id):
        section = get_object_or_404(
            CourseSection.objects.select_related("course"),
            section_id=section_id, course__instructor=get_instructor(request),
            course__archived_at__isnull=True,
        )
        if section.course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course is under review and cannot be edited."}, status=409)
        serializer = LessonCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lesson = serializer.save(section=section)
        _require_course_review_after_edit(section.course, request, f"Instructor added lesson '{lesson.title}'. Course returned to draft for review.")
        return Response({"lesson_id": str(lesson.lesson_id), "title": lesson.title, "position": lesson.position}, status=201)


class InstructorLessonDetailView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def patch(self, request, lesson_id):
        lesson = get_object_or_404(
            CourseLesson.objects.select_related("section__course"),
            lesson_id=lesson_id,
            section__course__instructor=get_instructor(request),
            section__course__archived_at__isnull=True,
        )
        course = lesson.section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course is under review and cannot be edited."}, status=409)
        module_id = request.data.get("module_id", request.data.get("section_id"))
        destination_section = lesson.section
        if module_id:
            destination_section = get_object_or_404(
                CourseSection, section_id=module_id, course=course,
            )
        serializer_data = request.data.copy()
        serializer_data.pop("module_id", None)
        serializer_data.pop("section_id", None)
        serializer = LessonCreateSerializer(lesson, data=serializer_data, partial=True)
        serializer.is_valid(raise_exception=True)
        lesson = serializer.save(section=destination_section)
        _require_course_review_after_edit(course, request, "Instructor edited a lesson. Course returned to draft for review.")
        return Response({"lesson_id": str(lesson.lesson_id), "title": lesson.title,
                         "position": lesson.position, "is_preview": lesson.is_preview,
                         "section_id": str(lesson.section_id), "module_id": str(lesson.section_id)})

    def delete(self, request, lesson_id):
        lesson = get_object_or_404(
            CourseLesson.objects.select_related("section__course"),
            lesson_id=lesson_id,
            section__course__instructor=get_instructor(request),
            section__course__archived_at__isnull=True,
        )
        course = lesson.section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course under review cannot be edited."}, status=409)
        video = CourseVideo.objects.filter(lesson=lesson).first()
        if video:
            try:
                if video.multipart_upload_id:
                    abort_multipart(video)
                else:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
                if video.thumbnail_key:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.thumbnail_key)
            except ClientError:
                return Response({"detail": "Could not cancel and remove this lesson video upload."}, status=503)
        lesson.delete()
        _require_course_review_after_edit(course, request, "Instructor removed a lesson. Course returned to draft for review.")
        return Response(status=204)


class CourseLessonPreviewView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, course_id, lesson_id):
        lesson = get_object_or_404(
            CourseLesson.objects.select_related("section__course", "video"),
            lesson_id=lesson_id, section__course_id=course_id,
            section__course__status=Course.Status.PUBLISHED,
            section__course__archived_at__isnull=True,
            is_preview=True,
        )
        video = getattr(lesson, "video", None)
        if not video or video.scan_status != CourseVideo.ScanStatus.CLEAN:
            return Response({"detail": "This preview is not available yet."}, status=404)
        return Response({"lesson_id": str(lesson.lesson_id), "title": lesson.title,
                         "video_url": presigned_video_url(video, expires=600),
                         "duration_seconds": video.duration_seconds})


class InstructorVideoInitiateView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(
            CourseLesson.objects.select_related("section__course"),
            lesson_id=lesson_id, section__course__instructor=get_instructor(request),
            section__course__archived_at__isnull=True,
        )
        course = lesson.section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course is under review and cannot be edited."}, status=409)
        try:
            size_bytes = int(request.data.get("size_bytes", 0))
        except (TypeError, ValueError):
            return Response({"size_bytes": "Enter a valid file size."}, status=400)
        try:
            duration_seconds = int(request.data.get("duration_seconds", 0))
        except (TypeError, ValueError):
            return Response({"duration_seconds": "Enter a valid video duration."}, status=400)
        media_metadata = request.data.get("media_metadata", {})
        if isinstance(media_metadata, str):
            try:
                media_metadata = json.loads(media_metadata)
            except (TypeError, ValueError):
                return Response({"media_metadata": "Provide valid video metadata."}, status=400)
        if not isinstance(media_metadata, dict):
            return Response({"media_metadata": "Provide video metadata as an object."}, status=400)
        media_metadata = {
            key: value for key, value in media_metadata.items()
            if key in {"width", "height"} and isinstance(value, int) and 0 < value <= 32768
        }
        original_name = Path(str(request.data.get("file_name", ""))).name[:255]
        extension = Path(original_name).suffix.lower()
        content_type = VIDEO_TYPES.get(extension)
        if not content_type or size_bytes < 1:
            return Response({"detail": "Upload an MP4, MOV, or AVI video with a valid size."}, status=400)
        if size_bytes > settings.COURSE_VIDEO_MAX_BYTES:
            return Response({"detail": f"Video exceeds the {settings.COURSE_VIDEO_MAX_BYTES} byte upload limit."}, status=413)
        if not settings.COURSE_MEDIA_BUCKET:
            return Response({"detail": "Course media storage is not configured."}, status=503)
        part_size = max(5 * 1024 * 1024, settings.COURSE_VIDEO_PART_SIZE_BYTES)
        part_count = math.ceil(size_bytes / part_size)
        if part_count > MAX_S3_PARTS:
            return Response({"detail": "Video is too large for multipart upload configuration."}, status=413)
        instructor = get_instructor(request)
        old_video = CourseVideo.objects.filter(lesson=lesson).first()
        if old_video:
            try:
                if old_video.multipart_upload_id:
                    s3_client().abort_multipart_upload(
                        Bucket=settings.COURSE_MEDIA_BUCKET,
                        Key=old_video.object_key,
                        UploadId=old_video.multipart_upload_id,
                    )
                else:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=old_video.object_key)
                if old_video.thumbnail_key:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=old_video.thumbnail_key)
            except ClientError:
                return Response({"detail": "Could not replace the existing lesson video."}, status=503)
            old_video.delete()
        video_id = __import__("uuid").uuid4()
        object_key = f"course-media/{instructor.instructor_id}/{course.course_id}/{video_id}/{original_name}"
        try:
            response = s3_client().create_multipart_upload(
                Bucket=settings.COURSE_MEDIA_BUCKET,
                Key=object_key,
                ContentType=content_type,
                ServerSideEncryption=settings.COURSE_S3_SERVER_SIDE_ENCRYPTION,
                Metadata={
                    "instructor-id": str(instructor.instructor_id),
                    "course-id": str(course.course_id),
                    "video-id": str(video_id),
                },
            )
        except ClientError:
            logger.exception("Failed to start course video multipart upload for lesson %s", lesson.lesson_id)
            return Response({"detail": "Could not start the private S3 upload."}, status=503)
        video = CourseVideo.objects.create(
            video_id=video_id, lesson=lesson, original_name=original_name,
            object_key=object_key, content_type=content_type,
            size_bytes=size_bytes, multipart_upload_id=response["UploadId"],
            duration_seconds=duration_seconds or None,
            media_metadata=media_metadata,
            scan_status=CourseVideo.ScanStatus.UPLOADING,
        )
        _require_course_review_after_edit(course, request, f"Instructor added video '{original_name}'. Course returned to draft for review.")
        return Response({
            "video_id": str(video.video_id),
            "upload_id": response["UploadId"],
            "part_size": part_size,
            "part_count": part_count,
        }, status=201)


class InstructorVideoPartUrlView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request, video_id, part_number):
        video = get_object_or_404(
            CourseVideo.objects.select_related("lesson__section__course"),
            video_id=video_id, lesson__section__course__instructor=get_instructor(request),
            lesson__section__course__archived_at__isnull=True,
        )
        if video.scan_status != CourseVideo.ScanStatus.UPLOADING or not video.multipart_upload_id:
            return Response({"detail": "This upload is no longer active."}, status=409)
        part_count = math.ceil(video.size_bytes / max(5 * 1024 * 1024, settings.COURSE_VIDEO_PART_SIZE_BYTES))
        if part_number < 1 or part_number > part_count:
            return Response({"detail": "Invalid multipart part number."}, status=400)
        try:
            url = s3_client(browser=True).generate_presigned_url(
                "upload_part",
                Params={
                    "Bucket": settings.COURSE_MEDIA_BUCKET,
                    "Key": video.object_key,
                    "UploadId": video.multipart_upload_id,
                    "PartNumber": part_number,
                },
                ExpiresIn=900,
            )
        except ClientError:
            logger.exception("Failed to create a signed upload URL for video %s part %s", video.video_id, part_number)
            return Response({"detail": "Could not create an upload URL."}, status=503)
        return Response({"url": url, "expires_in": 900})


class InstructorVideoCompleteView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, video_id):
        video = get_object_or_404(
            CourseVideo.objects.select_related("lesson__section__course"),
            video_id=video_id, lesson__section__course__instructor=get_instructor(request),
            lesson__section__course__archived_at__isnull=True,
        )
        if video.scan_status != CourseVideo.ScanStatus.UPLOADING or not video.multipart_upload_id:
            return Response({"detail": "This upload is not active."}, status=409)
        supplied_parts = request.data.get("parts")
        if not isinstance(supplied_parts, list) or not supplied_parts:
            return Response({"parts": "Upload parts are required."}, status=400)
        parts = []
        try:
            for part in supplied_parts:
                number = int(part["part_number"])
                etag = str(part["etag"]).strip().strip('"')
                if number < 1 or not etag:
                    raise ValueError
                parts.append({"PartNumber": number, "ETag": f'"{etag}"'})
            parts.sort(key=lambda item: item["PartNumber"])
            if [part["PartNumber"] for part in parts] != list(range(1, len(parts) + 1)):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return Response({"parts": "Provide every part number and ETag in order."}, status=400)
        try:
            s3_client().complete_multipart_upload(
                Bucket=settings.COURSE_MEDIA_BUCKET,
                Key=video.object_key,
                UploadId=video.multipart_upload_id,
                MultipartUpload={"Parts": parts},
            )
            head = s3_client().head_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
            if int(head.get("ContentLength", -1)) != video.size_bytes:
                s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
                return Response({"detail": "Uploaded object size did not match the declared size."}, status=400)
            video.multipart_upload_id = ""
            video.scan_status = CourseVideo.ScanStatus.QUEUED
            video.scan_error = ""
            video.save(update_fields=["multipart_upload_id", "scan_status", "scan_error", "updated_at"])
            queue_video_scan(video.video_id)
        except ClientError:
            logger.exception("Failed to complete course video upload %s", video.video_id)
            video.scan_status = CourseVideo.ScanStatus.FAILED
            video.scan_error = "The upload or moderation queue could not be finalized. Retry moderation from the instructor dashboard."
            video.save(update_fields=["scan_status", "scan_error", "updated_at"])
            return Response({"detail": video.scan_error}, status=503)
        return Response({"video_id": str(video.video_id), "scan_status": video.scan_status}, status=202)



class _ThumbnailUploadView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]
    max_bytes = 5 * 1024 * 1024
    allowed_types = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}

    def _store(self, request, key_prefix):
        image = request.FILES.get("thumbnail")
        if not image or image.content_type not in self.allowed_types:
            return None, Response({"detail": "Upload a JPEG, PNG, or WebP thumbnail."}, status=400)
        if image.size < 1 or image.size > self.max_bytes:
            return None, Response({"detail": "Thumbnail must be 5 MB or smaller."}, status=413)
        key = f"{key_prefix}/thumbnail{self.allowed_types[image.content_type]}"
        try:
            s3_client().put_object(
                Bucket=settings.COURSE_MEDIA_BUCKET, Key=key, Body=image.read(),
                ContentType=image.content_type, ServerSideEncryption=settings.COURSE_S3_SERVER_SIDE_ENCRYPTION,
            )
        except ClientError:
            return None, Response({"detail": "Could not save thumbnail to private media storage."}, status=503)
        return key, None



class InstructorCourseMaterialView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]
    parser_classes = [MultiPartParser, FormParser]
    allowed = {
        ".pdf": "application/pdf", ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".ppt": "application/vnd.ms-powerpoint",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".txt": "text/plain", ".zip": "application/zip",
    }
    max_bytes = 25 * 1024 * 1024

    def post(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, instructor=get_instructor(request), archived_at__isnull=True)
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course materials cannot be changed while this course is under review."}, status=409)
        file = request.FILES.get("file")
        if not file:
            return Response({"detail": "Choose a course resource file."}, status=400)
        original_name = Path(file.name).name[:255]
        extension = Path(original_name).suffix.lower()
        content_type = self.allowed.get(extension)
        if not content_type:
            return Response({"detail": "Use PDF, Word, PowerPoint, Excel, TXT, or ZIP course materials."}, status=400)
        if file.size < 1 or file.size > self.max_bytes:
            return Response({"detail": "Each course material must be 25 MB or smaller."}, status=413)
        material_id = uuid.uuid4()
        object_key = f"course-media/{course.instructor_id}/{course.course_id}/materials/{material_id}-{original_name}"
        try:
            s3_client().put_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=object_key, Body=file.read(), ContentType=content_type, ServerSideEncryption=settings.COURSE_S3_SERVER_SIDE_ENCRYPTION)
        except ClientError:
            logger.exception("Failed to store course material for course %s", course.course_id)
            return Response({"detail": "Could not save course material."}, status=503)
        material = CourseMaterial.objects.create(material_id=material_id, course=course, title=str(request.data.get("title", "")).strip()[:180] or original_name, original_name=original_name, object_key=object_key, content_type=content_type, size_bytes=file.size)
        _require_course_review_after_edit(course, request, "Instructor changed course resources. Course returned to draft for review.")
        response_data = CourseMaterialReadSerializer(material).data
        response_data["course_status"] = course.status
        return Response(response_data, status=201)


class InstructorCourseMaterialDeleteView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def patch(self, request, course_id, material_id):
        material = get_object_or_404(CourseMaterial.objects.select_related("course"), material_id=material_id, course_id=course_id, course__instructor=get_instructor(request), course__archived_at__isnull=True)
        course = material.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course materials cannot be changed while this course is under review."}, status=409)
        title = str(request.data.get("title", "")).strip()
        if not title or len(title) > 180:
            return Response({"title": "Enter a title between 1 and 180 characters."}, status=400)
        material.title = title
        material.save(update_fields=["title"])
        _require_course_review_after_edit(course, request, "Instructor edited a course resource title. Course returned to draft for review.")
        return Response({**CourseMaterialReadSerializer(material).data, "course_status": course.status})

    def delete(self, request, course_id, material_id):
        material = get_object_or_404(CourseMaterial.objects.select_related("course"), material_id=material_id, course_id=course_id, course__instructor=get_instructor(request), course__archived_at__isnull=True)
        if material.course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "Course materials cannot be changed while this course is under review."}, status=409)
        try:
            s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=material.object_key)
        except ClientError:
            return Response({"detail": "Could not remove course material."}, status=503)
        material.delete()
        _require_course_review_after_edit(material.course, request, "Instructor removed a course resource. Course returned to draft for review.")
        return Response(status=204)


class InstructorCourseThumbnailView(_ThumbnailUploadView):
    def post(self, request, course_id):
        course = get_object_or_404(Course, course_id=course_id, instructor=get_instructor(request), archived_at__isnull=True)
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course under review cannot be edited."}, status=409)
        key, error = self._store(request, f"course-media/{course.instructor_id}/{course.course_id}")
        if error:
            return error
        old_key = course.thumbnail_key
        course.thumbnail_key = key
        course.save(update_fields=["thumbnail_key", "updated_at"])
        _require_course_review_after_edit(course, request, "Instructor changed the course thumbnail. Course returned to draft for review.")
        if old_key and old_key != key:
            try:
                s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=old_key)
            except ClientError:
                pass
        return Response({"thumbnail_url": presigned_thumbnail_url(key), "course_status": course.status})


class InstructorVideoThumbnailView(_ThumbnailUploadView):
    def post(self, request, video_id):
        video = get_object_or_404(
            CourseVideo.objects.select_related("lesson__section__course"),
            video_id=video_id, lesson__section__course__instructor=get_instructor(request),
            lesson__section__course__archived_at__isnull=True,
        )
        course = video.lesson.section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course under review cannot be edited."}, status=409)
        key, error = self._store(request, f"course-media/{course.instructor_id}/{course.course_id}/{video.video_id}")
        if error:
            return error
        old_key = video.thumbnail_key
        video.thumbnail_key = key
        video.save(update_fields=["thumbnail_key", "updated_at"])
        _require_course_review_after_edit(course, request, "Instructor changed a lesson thumbnail. Course returned to draft for review.")
        if old_key and old_key != key:
            try:
                s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=old_key)
            except ClientError:
                pass
        return Response({"thumbnail_url": presigned_thumbnail_url(key), "course_status": course.status})


class InstructorVideoRetryModerationView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, video_id):
        video = get_object_or_404(
            CourseVideo.objects.select_related("lesson__section__course"),
            video_id=video_id, lesson__section__course__instructor=get_instructor(request),
            lesson__section__course__archived_at__isnull=True,
        )
        if video.scan_status not in {CourseVideo.ScanStatus.FAILED, CourseVideo.ScanStatus.MANUAL_REVIEW}:
            return Response({"detail": "Only failed or manual-review scans can be retried."}, status=409)
        video.scan_status = CourseVideo.ScanStatus.QUEUED
        video.scan_error = ""
        video.moderation_job_id = ""
        video.save(update_fields=["scan_status", "scan_error", "moderation_job_id", "updated_at"])
        course = video.lesson.section.course
        old_status = course.status
        course.status = Course.Status.PROCESSING
        course.review_note = ""
        course.reviewed_by = None
        course.reviewed_at = None
        course.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
        CourseReviewEvent.objects.create(
            course=course, instructor_actor=get_instructor(request),
            from_status=old_status, to_status=course.status,
            note="Instructor requested a new moderation scan.",
        )
        try:
            queue_video_scan(video.video_id)
        except ClientError:
            video.scan_status = CourseVideo.ScanStatus.FAILED
            video.scan_error = "Moderation queue is unavailable. Retry the scan later."
            video.save(update_fields=["scan_status", "scan_error", "updated_at"])
            course.status = Course.Status.IN_REVIEW
            course.save(update_fields=["status", "updated_at"])
            return Response({"detail": video.scan_error}, status=503)
        return Response({"video_id": str(video.video_id), "scan_status": video.scan_status}, status=202)


class InstructorVideoDeleteView(APIView):
    authentication_classes = _instructor_auth()
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def delete(self, request, video_id):
        video = get_object_or_404(
            CourseVideo.objects.select_related("lesson__section__course"),
            video_id=video_id, lesson__section__course__instructor=get_instructor(request),
            lesson__section__course__archived_at__isnull=True,
        )
        course = video.lesson.section.course
        if course.status in {Course.Status.PROCESSING, Course.Status.IN_REVIEW}:
            return Response({"detail": "A course under review cannot be edited."}, status=409)
        try:
            if video.multipart_upload_id:
                abort_multipart(video)
            s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.object_key)
            if video.thumbnail_key:
                s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=video.thumbnail_key)
        except ClientError:
            return Response({"detail": "Could not remove video from storage."}, status=503)
        video.delete()
        course.status = Course.Status.DRAFT
        course.review_note = ""
        course.reviewed_at = None
        course.reviewed_by = None
        course.save(update_fields=["status", "review_note", "reviewed_at", "reviewed_by", "updated_at"])
        return Response(status=204)


class AdminCourseListView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        requested_status = request.query_params.get("status", "in_review")
        queryset = _course_queryset()
        if requested_status != "all":
            valid = {choice for choice, _ in Course.Status.choices}
            if requested_status not in valid:
                return Response({"detail": "Invalid course status."}, status=400)
            queryset = queryset.filter(status=requested_status)
        data = CourseReadSerializer(queryset, many=True).data
        return Response({"count": len(data), "results": data})


class AdminCourseReviewHistoryView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        events = CourseReviewEvent.objects.select_related(
            "course", "course__instructor", "course__instructor__profile",
            "actor", "instructor_actor",
        ).filter(
            course__archived_at__isnull=True,
            to_status__in=[Course.Status.PUBLISHED, Course.Status.REJECTED, Course.Status.SUSPENDED],
        ).order_by("-created_at")[:250]
        results = [{
            "event_id": str(event.event_id),
            "course_id": str(event.course_id),
            "course_title": event.course.title,
            "thumbnail_url": presigned_thumbnail_url(event.course.thumbnail_key),
            "instructor_name": getattr(getattr(event.course.instructor, "profile", None), "full_name", ""),
            "instructor_email": event.course.instructor.email,
            "from_status": event.from_status,
            "to_status": event.to_status,
            "note": event.note,
            "reviewed_by": event.actor.email if event.actor_id else "Unknown",
            "created_at": event.created_at,
        } for event in events]
        return Response({"count": len(results), "results": results})


class AdminCourseEnrollmentListView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", 100))
        except (TypeError, ValueError):
            return Response({"detail": "limit must be a positive integer."}, status=400)
        if limit < 1:
            return Response({"detail": "limit must be a positive integer."}, status=400)
        limit = min(limit, 500)

        enrollments = CourseEnrollment.objects.select_related(
            "user", "course", "course__instructor", "course__instructor__profile"
        ).order_by("-created_at")
        results = []
        for enrollment in enrollments[:limit]:
            profile = getattr(enrollment.course.instructor, "profile", None)
            results.append({
                "enrollment_id": str(enrollment.enrollment_id),
                "user": {
                    "name": enrollment.user.full_name or enrollment.user.email,
                    "email": enrollment.user.email,
                },
                "course": {"title": enrollment.course.title},
                "instructor": {
                    "name": profile.full_name if profile else enrollment.course.instructor.email,
                },
                "created_at": enrollment.created_at,
                "amount_paid": str(enrollment.amount_paid),
            })
        return Response({"count": CourseEnrollment.objects.count(), "results": results})


class AdminCourseDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, course_id):
        course = get_object_or_404(_course_queryset(), course_id=course_id)
        data = CourseReadSerializer(course).data
        if course.reviewed_by_id:
            data["reviewed_by_email"] = course.reviewed_by.email
        data["review_history"] = [{
            "from_status": event.from_status,
            "to_status": event.to_status,
            "note": event.note,
            "actor_email": event.actor.email if event.actor_id else (
                event.instructor_actor.email if event.instructor_actor_id else "Unknown"
            ),
            "created_at": event.created_at,
        } for event in course.review_events.select_related("actor", "instructor_actor").all()]
        for section in data["sections"]:
            for lesson in section["lessons"]:
                video = lesson.get("video")
                if video:
                    video["playback_url"] = presigned_video_url(
                        CourseVideo.objects.get(video_id=video["video_id"]), expires=900
                    )
        return Response(data)


class AdminCourseActionView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request, course_id):
        action = request.data.get("action")
        note = str(request.data.get("note", "")).strip()[:4000]
        target_status = {
            "approve": Course.Status.PUBLISHED,
            "reject": Course.Status.REJECTED,
            "suspend": Course.Status.SUSPENDED,
        }.get(action)
        if target_status is None:
            return Response({"detail": "Action must be approve, reject, or suspend."}, status=400)
        manual_checks = request.data.get("manual_checks", {})
        required_checks = ("visual", "audio", "harmful", "rights")
        if action == "approve" and (
            not isinstance(manual_checks, dict)
            or any(manual_checks.get(check) is not True for check in required_checks)
        ):
            return Response({"detail": "Complete each visual, audio, harmful-content, and copyright review before approving this course."}, status=400)
        with transaction.atomic():
            course = get_object_or_404(Course.objects.select_for_update(), course_id=course_id)
            if action == "approve" and course.status == Course.Status.PROCESSING:
                return Response({"detail": "Video moderation is still processing."}, status=409)
            if action == "approve":
                videos = CourseVideo.objects.filter(lesson__section__course=course)
                if not videos.exists():
                    return Response({"detail": "A course needs at least one video before approval."}, status=409)
                if videos.exclude(scan_status__in=[
                    CourseVideo.ScanStatus.CLEAN,
                    CourseVideo.ScanStatus.FLAGGED,
                    CourseVideo.ScanStatus.MANUAL_REVIEW,
                    CourseVideo.ScanStatus.FAILED,
                ]).exists():
                    return Response({"detail": "All videos must finish automated processing before approval."}, status=409)
                needs_manual_note = videos.exclude(scan_status=CourseVideo.ScanStatus.CLEAN).exists()
                if needs_manual_note and not note:
                    return Response({"detail": "A review note is required when approving videos that were flagged or could not be automatically scanned."}, status=400)
            old_status = course.status
            course.status = target_status
            course.review_note = note
            course.reviewed_by = request.user
            course.reviewed_at = timezone.now()
            course.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
            event_note = note
            if action == "approve":
                checklist_note = "Human review checklist confirmed: visual content, spoken audio, harmful content, and copyright/licensing."
                event_note = f"{note}\n{checklist_note}".strip()
            CourseReviewEvent.objects.create(
                course=course, actor=request.user, from_status=old_status,
                to_status=target_status, note=event_note,
            )
            if action == "approve":
                transaction.on_commit(lambda: notify_course_approved(course), robust=True)
        return Response(CourseReadSerializer(_course_queryset().get(course_id=course_id)).data)
