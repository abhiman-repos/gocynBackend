import uuid
import zipfile
from datetime import date

from botocore.exceptions import ClientError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated, IsAdminUser, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from courses.aws import s3_client
from notifications.models import Notification
from superadmin.views import PartnerAdminTokenAuthentication
from users.models import UserProfile

from .models import Opportunity, OpportunityApplication


MAX_RESUME_SIZE = 10 * 1024 * 1024
ALLOWED_RESUME_EXTENSIONS = {".pdf", ".doc", ".docx"}
APPLICATION_STATUSES = {value for value, _ in OpportunityApplication.Status.choices}


def _opportunity_payload(opportunity, *, include_counts=False):
    payload = {
        "opportunity_id": str(opportunity.opportunity_id),
        "kind": opportunity.kind,
        "title": opportunity.title,
        "company": opportunity.company,
        "company_website_url": opportunity.company_website_url,
        "company_logo_url": opportunity.company_logo_url,
        "description": opportunity.description,
        "responsibilities": opportunity.responsibilities,
        "requirements": opportunity.requirements,
        "skills": opportunity.skills or [],
        "career_interest": opportunity.career_interest,
        "location": opportunity.location,
        "workplace_type": opportunity.workplace_type,
        "employment_type": opportunity.employment_type,
        "experience_level": opportunity.experience_level,
        "duration": opportunity.duration,
        "compensation_min": str(opportunity.compensation_min) if opportunity.compensation_min is not None else None,
        "compensation_max": str(opportunity.compensation_max) if opportunity.compensation_max is not None else None,
        "currency": opportunity.currency,
        "compensation_period": opportunity.compensation_period,
        "openings": opportunity.openings,
        "application_deadline": opportunity.application_deadline.isoformat() if opportunity.application_deadline else None,
        "status": opportunity.status,
        "created_at": opportunity.created_at,
        "updated_at": opportunity.updated_at,
    }
    if include_counts:
        payload["application_count"] = getattr(opportunity, "application_count", opportunity.applications.count())
        payload["status_counts"] = getattr(opportunity, "status_counts", None) or {
            row["status"]: row["count"] for row in opportunity.applications.values("status").annotate(count=Count("application_id"))
        }
    return payload


def _application_payload(application, *, include_private=False):
    payload = {
        "application_id": str(application.application_id),
        "opportunity_id": str(application.opportunity_id),
        "opportunity_title": application.opportunity.title,
        "opportunity_kind": application.opportunity.kind,
        "company": application.opportunity.company,
        "full_name": application.full_name,
        "email": application.email,
        "phone": application.phone,
        "city": application.city,
        "education": application.education,
        "graduation_year": application.graduation_year,
        "skills": application.skills or [],
        "linkedin_url": application.linkedin_url,
        "portfolio_url": application.portfolio_url,
        "experience_summary": application.experience_summary,
        "cover_letter": application.cover_letter,
        "resume_name": application.resume_name,
        "resume_size": application.resume_size,
        "status": application.status,
        "admin_note": application.admin_note,
        "submitted_at": application.submitted_at,
        "updated_at": application.updated_at,
    }
    if include_private:
        try:
            # The URL is opened by the admin's browser, so sign it against the
            # browser-reachable S3 endpoint (localhost:4566 in local Floci).
            payload["resume_url"] = s3_client(browser=True).generate_presigned_url(
                "get_object",
                Params={"Bucket": settings.COURSE_MEDIA_BUCKET, "Key": application.resume_key,
                        "ResponseContentDisposition": f'inline; filename="{application.resume_name.replace(chr(34), "")}"'},
                ExpiresIn=900,
            )
        except ClientError:
            payload["resume_url"] = ""
    return payload


def _validate_opportunity_data(data, *, partial=False):
    required = ("kind", "title", "company", "description", "requirements", "career_interest", "location")
    if not partial:
        missing = [field for field in required if not str(data.get(field, "")).strip()]
        if missing:
            return None, f"Please complete required fields: {', '.join(missing)}."
    values = {}
    text_fields = ("kind", "title", "company", "company_website_url", "company_logo_url", "description", "responsibilities", "requirements", "career_interest", "location", "workplace_type", "employment_type", "experience_level", "duration", "currency", "compensation_period", "status")
    for field in text_fields:
        if field in data:
            values[field] = str(data.get(field) or "").strip()
    choice_fields = {"kind": {v for v, _ in Opportunity.Kind.choices}, "status": {v for v, _ in Opportunity.Status.choices}, "workplace_type": {v for v, _ in Opportunity.Workplace.choices}, "employment_type": {v for v, _ in Opportunity.Employment.choices}}
    for field, choices in choice_fields.items():
        if field in values and values[field] not in choices:
            return None, f"Choose a valid {field.replace('_', ' ')}."
    for field, max_length in (("title", 180), ("company", 180), ("career_interest", 100), ("location", 180), ("experience_level", 32), ("duration", 80)):
        if field in values and len(values[field]) > max_length:
            return None, f"{field.replace('_', ' ').capitalize()} must be {max_length} characters or fewer."
    if "currency" in values:
        values["currency"] = values["currency"].upper()
        if len(values["currency"]) != 3 or not values["currency"].isalpha():
            return None, "Currency must be a three-letter code such as INR or USD."
    if "compensation_period" in values and values["compensation_period"] not in {"monthly", "yearly", "total"}:
        return None, "Choose monthly, yearly, or total compensation."
    for field, label in (("company_website_url", "Company website"), ("company_logo_url", "Company logo URL")):
        if field in values and values[field]:
            try:
                URLValidator(schemes=["https"])(values[field])
            except ValidationError:
                return None, f"{label} must use HTTPS."
    if "skills" in data:
        skills = data.get("skills")
        if isinstance(skills, str):
            skills = [part.strip() for part in skills.split(",") if part.strip()]
        if not isinstance(skills, list) or any(not isinstance(item, str) or len(item) > 80 for item in skills) or len(skills) > 40:
            return None, "Enter up to 40 skills as short text values."
        values["skills"] = list(dict.fromkeys(item.strip() for item in skills if item.strip()))
    for field in ("compensation_min", "compensation_max"):
        if field in data:
            raw = data.get(field)
            if raw in (None, ""):
                values[field] = None
            else:
                try:
                    amount = float(raw)
                    if amount < 0 or amount > 9999999999:
                        raise ValueError
                    values[field] = amount
                except (TypeError, ValueError):
                    return None, f"{field.replace('_', ' ').capitalize()} must be a non-negative amount."
    if values.get("compensation_min") is not None and values.get("compensation_max") is not None and values["compensation_max"] < values["compensation_min"]:
        return None, "Maximum compensation must be at least the minimum."
    if "openings" in data:
        try:
            openings = int(data["openings"])
            if not 1 <= openings <= 999:
                raise ValueError
            values["openings"] = openings
        except (ValueError, TypeError):
            return None, "Openings must be between 1 and 999."
    if "application_deadline" in data:
        raw = data.get("application_deadline")
        if not raw:
            values["application_deadline"] = None
        else:
            try:
                values["application_deadline"] = date.fromisoformat(str(raw))
            except ValueError:
                return None, "Enter the application deadline as a valid date."
    return values, ""


class PublicOpportunityListView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        queryset = Opportunity.objects.filter(status=Opportunity.Status.ACTIVE)
        kind = request.query_params.get("kind")
        if kind in {"internship", "job"}:
            queryset = queryset.filter(kind=kind)
        interest = request.query_params.get("interest", "").strip()
        if interest:
            queryset = queryset.filter(career_interest__iexact=interest)
        query = request.query_params.get("q", "").strip()
        if query:
            queryset = queryset.filter(Q(title__icontains=query) | Q(company__icontains=query) | Q(description__icontains=query) | Q(skills__icontains=query))
        queryset = queryset.annotate(application_count=Count("applications"))
        return Response({"count": queryset.count(), "results": [_opportunity_payload(row, include_counts=True) for row in queryset]})


class PublicOpportunityDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id, status=Opportunity.Status.ACTIVE)
        return Response(_opportunity_payload(opportunity, include_counts=True))


class OpportunityApplicationView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id)
        existing = OpportunityApplication.objects.filter(opportunity=opportunity, user=request.user).first()
        try:
            profile = request.user.profile
        except UserProfile.DoesNotExist:
            profile = None
        payload = {
            "has_applied": bool(existing),
            "application": _application_payload(existing) if existing else None,
            "profile": {
                "full_name": request.user.full_name or "",
                "email": request.user.email,
                "phone": profile.contact_no if profile else "",
                "city": profile.city if profile else "",
                "education": " · ".join(value for value in [profile.education, profile.course, profile.college] if value) if profile else "",
                "graduation_year": profile.graduation_year if profile else "",
                "skills": profile.skills if profile and isinstance(profile.skills, list) else [],
                "linkedin_url": profile.social_media if profile and "linkedin.com" in profile.social_media else "",
            },
        }
        return Response(payload)

    def post(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id, status=Opportunity.Status.ACTIVE)
        if opportunity.application_deadline and opportunity.application_deadline < timezone.localdate():
            return Response({"detail": "The application deadline has passed."}, status=400)
        eligibility_confirmed = request.data.get("eligibility_confirmed")
        if eligibility_confirmed not in (True, "true", "True", "1", 1):
            return Response({"detail": "Confirm that you have read the requirements and meet the eligibility criteria before applying."}, status=400)
        resume = request.FILES.get("resume")
        if not resume:
            return Response({"detail": "Upload your resume to apply."}, status=400)
        extension = "." + resume.name.rsplit(".", 1)[-1].lower() if "." in resume.name else ""
        if extension not in ALLOWED_RESUME_EXTENSIONS or resume.size < 1 or resume.size > MAX_RESUME_SIZE:
            return Response({"detail": "Upload a PDF, DOC, or DOCX resume up to 10 MB."}, status=400)
        header = resume.read(8)
        resume.seek(0)
        valid_header = (extension == ".pdf" and header.startswith(b"%PDF-")) or (extension == ".doc" and header.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))) or (extension == ".docx" and header.startswith(b"PK"))
        if not valid_header:
            return Response({"detail": "The resume file does not match its file type."}, status=400)
        if extension == ".docx":
            try:
                with zipfile.ZipFile(resume) as document:
                    names = set(document.namelist())
                    if "[Content_Types].xml" not in names or "word/document.xml" not in names or document.testzip():
                        raise zipfile.BadZipFile("Missing or corrupt Word document content")
            except (zipfile.BadZipFile, OSError):
                return Response({"detail": "The DOCX resume is damaged or is not a valid Word document."}, status=400)
            finally:
                resume.seek(0)
        values = {field: str(request.data.get(field, "")).strip() for field in ("full_name", "email", "phone", "education")}
        if any(not values[field] for field in values):
            return Response({"detail": "Name, email, phone, and education are required."}, status=400)
        if len(values["full_name"]) > 150 or len(values["phone"]) > 24:
            return Response({"detail": "Please check the name and phone number length."}, status=400)
        try:
            validate_email(values["email"])
        except ValidationError:
            return Response({"detail": "Enter a valid email address."}, status=400)
        for field in ("linkedin_url", "portfolio_url"):
            value = str(request.data.get(field, "")).strip()
            if value:
                try:
                    URLValidator(schemes=["https"])(value)
                except ValidationError:
                    return Response({"detail": f"{field.replace('_', ' ').capitalize()} must be a valid HTTPS URL."}, status=400)
        skills = request.data.get("skills", [])
        if isinstance(skills, str):
            skills = [part.strip() for part in skills.split(",") if part.strip()]
        if not isinstance(skills, list) or any(not isinstance(item, str) for item in skills):
            return Response({"detail": "Skills must be provided as text values."}, status=400)
        key = f"opportunity-applications/{opportunity.opportunity_id}/{uuid.uuid4().hex}{extension}"
        try:
            s3_client().put_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=key, Body=resume, ContentType=resume.content_type or "application/octet-stream", ContentDisposition="attachment")
        except ClientError:
            return Response({"detail": "We could not securely store your resume. Please try again."}, status=503)
        try:
            with transaction.atomic():
                application = OpportunityApplication.objects.create(
                    opportunity=opportunity, user=request.user,
                    full_name=values["full_name"], email=values["email"], phone=values["phone"], education=values["education"],
                    city=str(request.data.get("city", "")).strip()[:120], graduation_year=str(request.data.get("graduation_year", "")).strip()[:4],
                    skills=skills[:40], linkedin_url=str(request.data.get("linkedin_url", "")).strip()[:500], portfolio_url=str(request.data.get("portfolio_url", "")).strip()[:500],
                    experience_summary=str(request.data.get("experience_summary", "")).strip()[:5000], cover_letter=str(request.data.get("cover_letter", "")).strip()[:5000],
                    resume_key=key, resume_name=resume.name[:255], resume_type=resume.content_type or "application/octet-stream", resume_size=resume.size,
                )
        except IntegrityError:
            s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=key)
            return Response({"detail": "You have already applied to this opportunity."}, status=409)
        return Response({"detail": "Application submitted successfully.", "application": _application_payload(application)}, status=201)


class AdminOpportunityListCreateView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [JSONParser]

    def get(self, request):
        queryset = Opportunity.objects.annotate(application_count=Count("applications")).order_by("-created_at")
        kind = request.query_params.get("kind")
        if kind in {"internship", "job"}:
            queryset = queryset.filter(kind=kind)
        return Response({"count": queryset.count(), "results": [_opportunity_payload(item, include_counts=True) for item in queryset]})

    def post(self, request):
        values, error = _validate_opportunity_data(request.data)
        if error:
            return Response({"detail": error}, status=400)
        opportunity = Opportunity.objects.create(created_by=request.user, **values)
        return Response(_opportunity_payload(opportunity, include_counts=True), status=201)


class AdminOpportunityDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [JSONParser]

    def get(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity.objects.annotate(application_count=Count("applications")), opportunity_id=opportunity_id)
        return Response(_opportunity_payload(opportunity, include_counts=True))

    def patch(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id)
        values, error = _validate_opportunity_data(request.data, partial=True)
        if error:
            return Response({"detail": error}, status=400)
        for key, value in values.items():
            setattr(opportunity, key, value)
        opportunity.save()
        return Response(_opportunity_payload(opportunity, include_counts=True))

    def delete(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id)
        keys = list(opportunity.applications.values_list("resume_key", flat=True))
        try:
            client = s3_client()
            for key in keys:
                client.delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=key)
        except ClientError:
            return Response({"detail": "Applications could not be fully removed from private storage. Try again."}, status=503)
        opportunity.delete()
        return Response(status=204)


class AdminOpportunityApplicationsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id)
        queryset = opportunity.applications.select_related("user").order_by("-submitted_at")
        status_filter = request.query_params.get("status")
        if status_filter in APPLICATION_STATUSES:
            queryset = queryset.filter(status=status_filter)
        return Response({"count": queryset.count(), "results": [_application_payload(application, include_private=True) for application in queryset]})


class AdminOpportunityApplicationDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [JSONParser]

    def patch(self, request, opportunity_id, application_id):
        application = get_object_or_404(OpportunityApplication.objects.select_related("opportunity"), opportunity_id=opportunity_id, application_id=application_id)
        new_status = str(request.data.get("status", application.status)).strip()
        if new_status not in APPLICATION_STATUSES:
            return Response({"detail": "Choose a valid application status."}, status=400)
        application.status = new_status
        application.admin_note = str(request.data.get("admin_note", application.admin_note)).strip()[:4000]
        application.save(update_fields=["status", "admin_note", "updated_at"])
        return Response(_application_payload(application, include_private=True))


def _matched_user_ids(interests):
    wanted = {str(value).strip().casefold() for value in interests if str(value).strip()}
    if not wanted:
        return []
    User = get_user_model()
    profiles = UserProfile.objects.filter(user__is_active=True).exclude(user__notification_preference__in_app_enabled=False).only("user_id", "career_interests")
    matched = []
    for profile in profiles.iterator(chunk_size=500):
        values = profile.career_interests if isinstance(profile.career_interests, list) else []
        if any(isinstance(value, str) and value.strip().casefold() in wanted for value in values):
            matched.append(profile.user_id)
    return matched


class AdminOpportunityAudienceView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        counts = {}
        profiles = UserProfile.objects.filter(user__is_active=True).exclude(user__notification_preference__in_app_enabled=False).only("career_interests")
        for profile in profiles.iterator(chunk_size=500):
            values = profile.career_interests if isinstance(profile.career_interests, list) else []
            for value in set(v.strip() for v in values if isinstance(v, str) and v.strip()):
                counts[value] = counts.get(value, 0) + 1
        selected = request.query_params.getlist("interest")
        return Response({"interests": [{"name": name, "users": count} for name, count in sorted(counts.items(), key=lambda item: item[0].casefold())], "recipient_count": len(_matched_user_ids(selected)) if selected else 0})

    def post(self, request, opportunity_id):
        opportunity = get_object_or_404(Opportunity, opportunity_id=opportunity_id)
        interests = request.data.get("interests", [])
        if not isinstance(interests, list) or not interests:
            return Response({"detail": "Select at least one career interest group."}, status=400)
        recipients = _matched_user_ids(interests)
        if not recipients:
            return Response({"detail": "No active users with notifications enabled match those career interests."}, status=400)
        title = str(request.data.get("title", "")).strip() or f"{opportunity.kind.title()} opportunity: {opportunity.title}"
        message = str(request.data.get("message", "")).strip() or f"{opportunity.company} is accepting applications for {opportunity.title}. Open the opportunity to review details and apply."
        if len(title) > 180 or not message or len(message) > 1000:
            return Response({"detail": "Notification title must be at most 180 characters and message at most 1,000 characters."}, status=400)
        campaign_key = uuid.uuid4().hex
        notifications = [Notification(
            user_id=user_id,
            title=title,
            message=message,
            notification_type="opportunity",
            icon="bell",
            redirect_url=f"/internships?opportunity={opportunity.opportunity_id}#opportunity-{opportunity.opportunity_id}",
            dedupe_key=f"opportunity:{opportunity.opportunity_id}:{campaign_key}",
        ) for user_id in recipients]
        Notification.objects.bulk_create(notifications, batch_size=500, ignore_conflicts=True)
        return Response({"sent": len(recipients), "interests": interests, "redirect_url": f"/internships?opportunity={opportunity.opportunity_id}#opportunity-{opportunity.opportunity_id}"}, status=201)


class AdminOpportunityAnalyticsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        totals = Opportunity.objects.aggregate(total=Count("opportunity_id"), active=Count("opportunity_id", filter=Q(status=Opportunity.Status.ACTIVE)), internships=Count("opportunity_id", filter=Q(kind=Opportunity.Kind.INTERNSHIP)), jobs=Count("opportunity_id", filter=Q(kind=Opportunity.Kind.JOB)))
        app_totals = OpportunityApplication.objects.aggregate(total=Count("application_id"), shortlisted=Count("application_id", filter=Q(status__in=[OpportunityApplication.Status.SHORTLISTED, OpportunityApplication.Status.INTERVIEW, OpportunityApplication.Status.ACCEPTED])))
        monthly = OpportunityApplication.objects.annotate(month=TruncMonth("submitted_at")).values("month").annotate(applications=Count("application_id")).order_by("month")
        by_opportunity = Opportunity.objects.annotate(application_count=Count("applications")).order_by("-application_count", "title")
        notification_rows = Notification.objects.filter(notification_type="opportunity", dedupe_key__startswith="opportunity:").aggregate(sent=Count("id"), clicks=Count("id", filter=Q(click_count__gt=0)))
        return Response({
            "overall": {**totals, **app_totals, "notification_sent": notification_rows["sent"], "notification_clicked": notification_rows["clicks"]},
            "monthly": [{"month": row["month"].strftime("%Y-%m"), "applications": row["applications"]} for row in monthly],
            "by_opportunity": [{**_opportunity_payload(item), "application_count": item.application_count} for item in by_opportunity],
            "application_statuses": [{"status": row["status"], "count": row["count"]} for row in OpportunityApplication.objects.values("status").annotate(count=Count("application_id")).order_by("status")],
        })
