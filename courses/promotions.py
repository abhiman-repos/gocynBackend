import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.aws import presigned_thumbnail_url
from courses.models import (
    Course, CourseCoupon, CoursePromotionCampaign, CoursePromotionEvent,
    CoursePromotionInvoice, CoursePromotionPaymentOrder, CoursePromotionPricing,
)
from courses.permissions import IsApprovedInstructor, get_instructor
from instructors.authentication import InstructorTokenAuthentication
from superadmin.views import PartnerAdminTokenAuthentication

logger = logging.getLogger(__name__)
MIN_CPC_PAISE = 100
MAX_CPC_PAISE = 100_000
ABSOLUTE_MIN_BUDGET_PAISE = 9_900


def _pricing():
    pricing, _ = CoursePromotionPricing.objects.get_or_create(settings_id=1)
    return pricing


def _pricing_payload(pricing=None):
    pricing = pricing or _pricing()
    return {
        "cpc_paise": pricing.cpc_paise,
        "cpc_amount": str(Decimal(pricing.cpc_paise) / 100),
        "minimum_budget_paise": pricing.minimum_budget_paise,
        "minimum_budget": str(Decimal(pricing.minimum_budget_paise) / 100),
        "updated_at": pricing.updated_at,
    }


def _paid_order(campaign):
    return campaign.payment_orders.filter(status=CoursePromotionPaymentOrder.Status.PAID).select_related("invoice", "coupon").order_by("-created_at").first()


def _payload(campaign, *, include_billing=False):
    course = campaign.course
    try:
        profile = course.instructor.profile
    except ObjectDoesNotExist:
        profile = None
    instructor_name = (getattr(profile, "full_name", "") or course.instructor.email)
    remaining = max(0, campaign.budget_paise - campaign.spent_paise - campaign.refunded_paise)
    paid_order = _paid_order(campaign)
    last_order = paid_order or campaign.payment_orders.select_related("coupon").order_by("-created_at").first()
    latest_invoice = getattr(paid_order, "invoice", None) if paid_order else None
    return {
        "campaign_id": str(campaign.campaign_id), "name": campaign.name,
        "status": campaign.status, "starts_at": campaign.starts_at,
        "ends_at": campaign.ends_at, "created_at": campaign.created_at,
        "updated_at": campaign.updated_at, "admin_note": campaign.admin_note,
        "impressions": campaign.impressions, "clicks": campaign.clicks,
        "click_through_rate": round(campaign.clicks * 100 / campaign.impressions, 2) if campaign.impressions else 0,
        "budget_paise": campaign.budget_paise,
        "budget_amount": str(Decimal(campaign.budget_paise) / 100),
        "cpc_paise": campaign.cpc_paise,
        "cpc_amount": str(Decimal(campaign.cpc_paise) / 100),
        "spent_paise": campaign.spent_paise,
        "spent_amount": str(Decimal(campaign.spent_paise) / 100),
        "remaining_paise": remaining,
        "remaining_amount": str(Decimal(remaining) / 100),
        "course": {
            "course_id": str(course.course_id), "title": course.title,
            "category": course.category, "price": str(course.price),
            "thumbnail_url": presigned_thumbnail_url(course.thumbnail_key),
            "instructor_name": instructor_name, "instructor_email": course.instructor.email,
        },
        "payment": ({
            "payment_order_id": str(last_order.payment_order_id),
            "status": last_order.status,
            "razorpay_payment_id": last_order.razorpay_payment_id,
            "budget_paise": last_order.budget_paise,
            "discount_paise": last_order.discount_paise,
            "amount_paise": last_order.amount_paise,
            "coupon_code": last_order.coupon.code if last_order.coupon_id else "",
            "invoice_number": latest_invoice.invoice_number if latest_invoice else "",
            "issued_at": latest_invoice.issued_at if latest_invoice else None,
            "billing_address": last_order.billing_address if include_billing else None,
        } if last_order else None),
    }


def _campaigns():
    return CoursePromotionCampaign.objects.select_related(
        "course", "course__instructor", "course__instructor__profile", "reviewed_by"
    ).prefetch_related("payment_orders__coupon", "payment_orders__invoice")


def _billing_address(raw):
    if not isinstance(raw, dict):
        return None, {"billing_address": "Provide your billing address."}
    required = ("full_name", "address_line1", "city", "state", "postal_code", "country")
    address = {key: str(raw.get(key, "")).strip()[:180] for key in required}
    missing = [key for key, value in address.items() if not value]
    if missing:
        return None, {key: "This billing field is required." for key in missing}
    address["address_line2"] = str(raw.get("address_line2", "")).strip()[:180]
    address["phone"] = str(raw.get("phone", "")).strip()[:30]
    address["email"] = str(raw.get("email", "")).strip()[:254]
    return address, None


def _money_to_paise(value, field="budget_amount"):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
            raise InvalidOperation
        return int(amount * 100), None
    except (InvalidOperation, TypeError, ValueError):
        return None, {field: "Enter a valid INR amount with up to two decimal places."}


def _parse_schedule(data):
    try:
        starts_at = datetime.fromisoformat(str(data.get("starts_at", "")).replace("Z", "+00:00"))
        ends_at = datetime.fromisoformat(str(data.get("ends_at", "")).replace("Z", "+00:00"))
        if timezone.is_naive(starts_at):
            starts_at = timezone.make_aware(starts_at, timezone.get_current_timezone())
        if timezone.is_naive(ends_at):
            ends_at = timezone.make_aware(ends_at, timezone.get_current_timezone())
    except (TypeError, ValueError):
        return None, None, {"detail": "Provide valid campaign start and stop dates."}
    now = timezone.now()
    if starts_at <= now or ends_at <= starts_at:
        return None, None, {"detail": "Campaign start must be in the future and the stop time must be after the start."}
    if starts_at > now + timedelta(days=30):
        return None, None, {"detail": "Campaigns can be scheduled up to 30 days ahead."}
    if ends_at > starts_at + timedelta(days=90):
        return None, None, {"detail": "Campaigns can run for at most 90 days."}
    return starts_at, ends_at, None


def _coupon_for_campaign(course, code, budget_paise):
    code = str(code or "").strip().upper()
    if not code:
        return None, 0, None
    coupon = CourseCoupon.objects.filter(code=code, active=True).first()
    now = timezone.now()
    if not coupon:
        return None, 0, "Coupon code is invalid or inactive."
    if coupon.course_id and coupon.course_id != course.course_id:
        return None, 0, "This coupon is not valid for the selected course."
    if coupon.instructor_id and coupon.instructor_id != course.instructor_id:
        return None, 0, "This coupon is not valid for this instructor."
    if coupon.starts_at and coupon.starts_at > now:
        return None, 0, "This coupon is not active yet."
    if coupon.expires_at and coupon.expires_at <= now:
        return None, 0, "This coupon has expired."
    if coupon.max_redemptions is not None and coupon.redemption_count >= coupon.max_redemptions:
        return None, 0, "This coupon has reached its redemption limit."
    if coupon.discount_type == CourseCoupon.DiscountType.PERCENT:
        discount = int(Decimal(budget_paise) * min(coupon.discount_value, Decimal("100")) / 100)
    else:
        discount = min(budget_paise, int(coupon.discount_value * 100))
    if discount <= 0:
        return None, 0, "This coupon does not reduce the campaign budget."
    return coupon, min(discount, budget_paise), None


def _razorpay_order(amount_paise, campaign, course, instructor):
    key_id = getattr(settings, "RAZORPAY_KEY_ID", "")
    key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
    if not key_id or not key_secret:
        return None, None, Response({"detail": "Paid campaign checkout is not configured."}, status=503)
    try:
        response = requests.post(
            "https://api.razorpay.com/v1/orders", auth=(key_id, key_secret),
            json={"amount": amount_paise, "currency": "INR", "receipt": uuid.uuid4().hex[:40],
                  "notes": {"promotion_campaign_id": str(campaign.campaign_id),
                            "course_id": str(course.course_id), "instructor_id": str(instructor.instructor_id)}},
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError):
        logger.exception("Razorpay promotion order creation failed for campaign %s", campaign.campaign_id)
        return None, None, Response({"detail": "Payment provider could not start campaign checkout. Please retry."}, status=503)
    if data.get("amount") != amount_paise or data.get("currency") != "INR" or not data.get("id"):
        return None, None, Response({"detail": "Payment provider returned invalid campaign order details."}, status=502)
    return data, key_id, None


def _checkout_payload(order, key_id):
    campaign = order.campaign
    return {
        "campaign_id": str(campaign.campaign_id), "key_id": key_id,
        "order_id": order.razorpay_order_id, "amount": order.amount_paise,
        "currency": "INR", "campaign_name": campaign.name,
        "budget_paise": order.budget_paise, "discount_paise": order.discount_paise,
        "cpc_paise": campaign.cpc_paise,
    }


def grant_paid_promotion_order(order, payment_id):
    """Record a verified Razorpay payment exactly once and issue its invoice."""
    with transaction.atomic():
        order = CoursePromotionPaymentOrder.objects.select_for_update().select_related(
            "campaign", "coupon"
        ).get(pk=order.pk)
        campaign = CoursePromotionCampaign.objects.select_for_update().get(pk=order.campaign_id)
        if order.status == CoursePromotionPaymentOrder.Status.PAID:
            if order.razorpay_payment_id != payment_id:
                raise ValueError("This campaign order was already fulfilled with another payment.")
            return campaign
        if not payment_id:
            raise ValueError("A payment ID is required to fulfill this campaign order.")
        order.status = CoursePromotionPaymentOrder.Status.PAID
        order.razorpay_payment_id = payment_id
        order.save(update_fields=["status", "razorpay_payment_id", "updated_at"])
        if order.coupon_id:
            CourseCoupon.objects.filter(coupon_id=order.coupon_id).update(
                redemption_count=F("redemption_count") + 1
            )
        CoursePromotionInvoice.objects.get_or_create(
            order=order,
            defaults={
                "invoice_number": f"GOC-ADS-{timezone.now():%Y%m%d}-{str(order.payment_order_id).split('-')[0].upper()}",
                "billing_address": order.billing_address,
                "budget_paise": order.budget_paise,
                "discount_paise": order.discount_paise,
                "paid_amount_paise": order.amount_paise,
            },
        )
        campaign.status = CoursePromotionCampaign.Status.ACTIVE
        campaign.save(update_fields=["status", "updated_at"])
        return campaign


class InstructorPromotionPricingView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        return Response(_pricing_payload())


class InstructorPromotionQuoteView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request):
        instructor = get_instructor(request)
        course = get_object_or_404(Course, course_id=request.data.get("course_id"), instructor=instructor,
                                   status=Course.Status.PUBLISHED, archived_at__isnull=True)
        budget_paise, error = _money_to_paise(request.data.get("budget_amount"))
        if error:
            return Response(error, status=400)
        pricing = _pricing()
        if budget_paise < max(ABSOLUTE_MIN_BUDGET_PAISE, pricing.minimum_budget_paise):
            return Response({"budget_amount": f"Campaign budget must be at least ₹{pricing.minimum_budget_paise / 100:.2f}."}, status=400)
        coupon, discount, coupon_error = _coupon_for_campaign(course, request.data.get("coupon_code"), budget_paise)
        if coupon_error:
            return Response({"coupon_code": coupon_error}, status=400)
        amount = budget_paise - discount
        if amount < 100:
            return Response({"detail": "The discounted campaign payment must be at least ₹1.00."}, status=400)
        return Response({
            "budget_paise": budget_paise, "budget_amount": str(Decimal(budget_paise) / 100),
            "cpc_paise": pricing.cpc_paise, "cpc_amount": str(Decimal(pricing.cpc_paise) / 100),
            "estimated_clicks": budget_paise // pricing.cpc_paise,
            "coupon_code": coupon.code if coupon else "", "discount_paise": discount,
            "discount_amount": str(Decimal(discount) / 100),
            "payable_paise": amount, "payable_amount": str(Decimal(amount) / 100),
        })


class InstructorPromotionCampaignsView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def get(self, request):
        campaigns = _campaigns().filter(course__instructor=get_instructor(request))
        return Response([_payload(campaign, include_billing=True) for campaign in campaigns])

    def post(self, request):
        instructor = get_instructor(request)
        course = get_object_or_404(Course, course_id=request.data.get("course_id"), instructor=instructor,
                                   status=Course.Status.PUBLISHED, archived_at__isnull=True)
        name = str(request.data.get("name", "")).strip()
        if not name or len(name) > 180:
            return Response({"name": "Campaign name is required and must be 180 characters or fewer."}, status=400)
        starts_at, ends_at, schedule_error = _parse_schedule(request.data)
        if schedule_error:
            return Response(schedule_error, status=400)
        budget_paise, error = _money_to_paise(request.data.get("budget_amount"))
        if error:
            return Response(error, status=400)
        pricing = _pricing()
        if budget_paise < max(ABSOLUTE_MIN_BUDGET_PAISE, pricing.minimum_budget_paise):
            return Response({"budget_amount": f"Campaign budget must be at least ₹{pricing.minimum_budget_paise / 100:.2f}."}, status=400)
        address, address_error = _billing_address(request.data.get("billing_address"))
        if address_error:
            return Response(address_error, status=400)
        coupon, discount, coupon_error = _coupon_for_campaign(course, request.data.get("coupon_code"), budget_paise)
        if coupon_error:
            return Response({"coupon_code": coupon_error}, status=400)
        amount = budget_paise - discount
        if amount < 100:
            return Response({"detail": "The discounted campaign payment must be at least ₹1.00."}, status=400)

        campaign = CoursePromotionCampaign.objects.create(
            course=course, name=name, starts_at=starts_at, ends_at=ends_at,
            status=CoursePromotionCampaign.Status.PENDING_PAYMENT,
            budget_paise=budget_paise, cpc_paise=pricing.cpc_paise, billing_address=address,
        )
        gateway_order, key_id, failure = _razorpay_order(amount, campaign, course, instructor)
        if failure:
            campaign.delete()
            return failure
        order = CoursePromotionPaymentOrder.objects.create(
            campaign=campaign, razorpay_order_id=gateway_order["id"],
            budget_paise=budget_paise, discount_paise=discount, amount_paise=amount,
            coupon=coupon, billing_address=address,
        )
        return Response(_checkout_payload(order, key_id), status=201)


class InstructorPromotionCampaignDetailView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def patch(self, request, campaign_id):
        campaign = get_object_or_404(_campaigns(), campaign_id=campaign_id,
                                     course__instructor=get_instructor(request))
        if request.data.get("status") != CoursePromotionCampaign.Status.PAUSED:
            return Response({"detail": "Instructors can pause campaigns. Contact support to resume a campaign."}, status=400)
        if campaign.status != CoursePromotionCampaign.Status.ACTIVE:
            return Response({"detail": "Only an active campaign can be paused."}, status=409)
        campaign.status = CoursePromotionCampaign.Status.PAUSED
        campaign.save(update_fields=["status", "updated_at"])
        return Response(_payload(campaign, include_billing=True))


class InstructorPromotionRetryPaymentView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, campaign_id):
        campaign = get_object_or_404(
            _campaigns().filter(status=CoursePromotionCampaign.Status.PENDING_PAYMENT),
            campaign_id=campaign_id, course__instructor=get_instructor(request),
        )
        order = campaign.payment_orders.filter(status=CoursePromotionPaymentOrder.Status.CREATED).order_by("-created_at").first()
        if not order:
            return Response({"detail": "No retryable payment order exists for this campaign."}, status=409)
        return Response(_checkout_payload(order, settings.RAZORPAY_KEY_ID))


class InstructorPromotionPaymentVerifyView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [IsAuthenticated, IsApprovedInstructor]

    def post(self, request, campaign_id):
        instructor = get_instructor(request)
        order_id = str(request.data.get("razorpay_order_id", ""))
        payment_id = str(request.data.get("razorpay_payment_id", ""))
        signature = str(request.data.get("razorpay_signature", ""))
        order = get_object_or_404(
            CoursePromotionPaymentOrder.objects.select_related("campaign__course", "coupon"),
            razorpay_order_id=order_id, campaign_id=campaign_id,
            campaign__course__instructor=instructor,
        )
        if order.status == CoursePromotionPaymentOrder.Status.PAID:
            return Response(_payload(order.campaign, include_billing=True))
        secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
        expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest() if secret and payment_id else ""
        if not expected or not hmac.compare_digest(expected, signature):
            return Response({"detail": "Campaign payment signature could not be verified."}, status=400)
        try:
            response = requests.get(
                f"https://api.razorpay.com/v1/payments/{payment_id}",
                auth=(settings.RAZORPAY_KEY_ID, secret), timeout=20,
            )
            response.raise_for_status()
            payment = response.json()
            if (payment.get("order_id") != order_id or int(payment.get("amount", 0)) != order.amount_paise
                    or payment.get("currency") != "INR"):
                return Response({"detail": "Payment does not match this campaign and amount."}, status=402)
            if payment.get("status") == "authorized":
                captured = requests.post(
                    f"https://api.razorpay.com/v1/payments/{payment_id}/capture",
                    auth=(settings.RAZORPAY_KEY_ID, secret),
                    json={"amount": order.amount_paise, "currency": "INR"}, timeout=20,
                )
                captured.raise_for_status()
                payment = captured.json()
        except (requests.RequestException, ValueError, TypeError):
            logger.exception("Razorpay promotion payment verification failed for %s", payment_id)
            return Response({"detail": "Campaign payment verification is temporarily unavailable. Retry shortly."}, status=503)
        if payment.get("status") != "captured" or int(payment.get("amount", 0)) != order.amount_paise:
            return Response({"detail": "Campaign payment is not captured for the expected amount."}, status=402)
        try:
            campaign = grant_paid_promotion_order(order, payment_id)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response(_payload(campaign, include_billing=True))


class AdminPromotionPricingView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        return Response(_pricing_payload())

    def put(self, request):
        cpc_paise, cpc_error = _money_to_paise(request.data.get("cpc_amount"), "cpc_amount")
        minimum_paise, minimum_error = _money_to_paise(request.data.get("minimum_budget"), "minimum_budget")
        if cpc_error or minimum_error:
            return Response({**(cpc_error or {}), **(minimum_error or {})}, status=400)
        if not MIN_CPC_PAISE <= cpc_paise <= MAX_CPC_PAISE:
            return Response({"cpc_amount": "Cost per click must be between ₹1 and ₹1,000."}, status=400)
        if minimum_paise < ABSOLUTE_MIN_BUDGET_PAISE:
            return Response({"minimum_budget": "Minimum campaign budget cannot be lower than ₹99."}, status=400)
        pricing = _pricing()
        pricing.cpc_paise = cpc_paise
        pricing.minimum_budget_paise = minimum_paise
        pricing.save(update_fields=["cpc_paise", "minimum_budget_paise", "updated_at"])
        return Response(_pricing_payload(pricing))


class AdminPromotionCampaignsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        return Response([_payload(campaign, include_billing=True) for campaign in _campaigns()])


class AdminPromotionCampaignDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def patch(self, request, campaign_id):
        campaign = get_object_or_404(_campaigns(), campaign_id=campaign_id)
        next_status = request.data.get("status")
        allowed = {CoursePromotionCampaign.Status.ACTIVE, CoursePromotionCampaign.Status.PAUSED,
                   CoursePromotionCampaign.Status.REJECTED}
        if next_status not in allowed:
            return Response({"detail": "Choose active, paused, or rejected."}, status=400)
        if next_status == CoursePromotionCampaign.Status.ACTIVE:
            if campaign.course.status != Course.Status.PUBLISHED:
                return Response({"detail": "Only approved, published courses can be promoted."}, status=409)
            if not campaign.payment_orders.filter(status=CoursePromotionPaymentOrder.Status.PAID).exists():
                return Response({"detail": "A confirmed campaign payment is required before approval."}, status=409)
            if campaign.budget_paise - campaign.spent_paise - campaign.refunded_paise < campaign.cpc_paise:
                return Response({"detail": "Campaign does not have enough remaining budget for a click."}, status=409)
        note = str(request.data.get("admin_note", "")).strip()
        if len(note) > 500:
            return Response({"admin_note": "Admin note cannot exceed 500 characters."}, status=400)
        campaign.status = next_status
        campaign.admin_note = note
        campaign.reviewed_by = request.user
        campaign.reviewed_at = timezone.now()
        campaign.save(update_fields=["status", "admin_note", "reviewed_by", "reviewed_at", "updated_at"])
        return Response(_payload(campaign, include_billing=True))


class PublicPromotionCampaignsView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        campaigns = _campaigns().filter(
            status=CoursePromotionCampaign.Status.ACTIVE,
            starts_at__lte=now, ends_at__gt=now,
            course__status=Course.Status.PUBLISHED,
            course__archived_at__isnull=True,
            budget_paise__gte=F("spent_paise") + F("refunded_paise") + F("cpc_paise"),
        )[:24]
        return Response([_payload(campaign) for campaign in campaigns])


class PublicPromotionEventView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, campaign_id):
        kind = request.data.get("kind")
        if kind not in {CoursePromotionEvent.Kind.IMPRESSION, CoursePromotionEvent.Kind.CLICK}:
            return Response({"detail": "Event kind must be impression or click."}, status=400)
        try:
            event_id = uuid.UUID(str(request.data.get("event_id", "")))
        except (TypeError, ValueError, AttributeError):
            return Response({"detail": "A valid event_id is required."}, status=400)
        raw_visitor_id = str(request.data.get("visitor_id", "")).strip()[:128]
        # Hash the opaque browser identifier so raw visitor IDs are never retained.
        visitor_hash = hmac.new(
            str(settings.SECRET_KEY).encode(),
            f"course-promotion:{raw_visitor_id or event_id}".encode(),
            hashlib.sha256,
        ).hexdigest()
        with transaction.atomic():
            campaign = get_object_or_404(
                CoursePromotionCampaign.objects.select_for_update().select_related("course"),
                campaign_id=campaign_id, status=CoursePromotionCampaign.Status.ACTIVE,
                starts_at__lte=timezone.now(), ends_at__gt=timezone.now(),
                course__status=Course.Status.PUBLISHED, course__archived_at__isnull=True,
            )
            existing = CoursePromotionEvent.objects.filter(event_id=event_id).first()
            if existing:
                return Response({"tracked": True, "duplicate": True, "course_url": f"/course/{campaign.course_id}/"})
            deduplicated = kind == CoursePromotionEvent.Kind.CLICK and CoursePromotionEvent.objects.filter(
                campaign=campaign, kind=CoursePromotionEvent.Kind.CLICK,
                visitor_hash=visitor_hash, cost_paise__gt=0,
                created_at__gte=timezone.now() - timedelta(hours=24),
            ).exists()
            cost = campaign.cpc_paise if kind == CoursePromotionEvent.Kind.CLICK and not deduplicated else 0
            remaining = campaign.budget_paise - campaign.spent_paise - campaign.refunded_paise
            if cost and remaining < cost:
                return Response({"detail": "This campaign has reached its budget limit."}, status=409)
            try:
                with transaction.atomic():
                    CoursePromotionEvent.objects.create(
                        event_id=event_id, campaign=campaign, kind=kind,
                        cost_paise=cost, visitor_hash=visitor_hash,
                    )
            except IntegrityError:
                return Response({"tracked": True, "duplicate": True, "course_url": f"/course/{campaign.course_id}/"})
            if kind == CoursePromotionEvent.Kind.IMPRESSION:
                campaign.impressions = F("impressions") + 1
            elif cost:
                campaign.clicks = F("clicks") + 1
                campaign.spent_paise = F("spent_paise") + cost
            campaign.save(update_fields=["impressions", "clicks", "spent_paise", "updated_at"])
        return Response({"tracked": True, "duplicate_click": deduplicated, "cost_paise": cost,
                         "course_url": f"/course/{campaign.course_id}/"}, status=202)
