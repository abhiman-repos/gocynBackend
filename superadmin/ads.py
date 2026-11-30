import re
import uuid
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db.models import F
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.aws import presigned_thumbnail_url, s3_client
from superadmin.models import AdCampaign
from superadmin.views import PartnerAdminTokenAuthentication


MAX_AD_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {
    "image/jpeg": ("jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/png": ("png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": ("webp", lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP"),
    "image/gif": ("gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
}
DIMENSION_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:px|rem|vw|vh)|\d+(?:\.\d+)?%)$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _ad_payload(ad):
    return {
        "_id": str(ad.ad_id),
        "image": presigned_thumbnail_url(ad.image_key),
        "placement": ad.placement,
        "height": ad.height,
        "width": ad.width,
        "buttonText": ad.button_text,
        "buttonLink": ad.button_link,
        "buttonColor": ad.button_color,
        "buttonBg": ad.button_bg,
        "buttonSize": ad.button_size,
        "buttonBorderRadius": ad.button_border_radius,
        "autoCloseSeconds": ad.auto_close_seconds,
        "active": ad.active,
        "order": ad.order,
        "views": ad.views,
        "clicks": ad.clicks,
        "createdAt": ad.created_at,
        "updatedAt": ad.updated_at,
    }


def _parse_fields(data, instance=None):
    fields = {
        "placement": ("placement", "placement"),
        "height": ("height", "dimension"),
        "width": ("width", "dimension"),
        "buttonText": ("button_text", "text"),
        "buttonLink": ("button_link", "link"),
        "buttonColor": ("button_color", "color"),
        "buttonBg": ("button_bg", "color"),
        "buttonSize": ("button_size", "size"),
        "buttonBorderRadius": ("button_border_radius", "radius"),
        "autoCloseSeconds": ("auto_close_seconds", "seconds"),
        "active": ("active", "bool"),
        "order": ("order", "order"),
    }
    result = {}
    for api_name, (field, kind) in fields.items():
        if api_name not in data:
            continue
        value = data.get(api_name)
        if kind == "placement":
            value = str(value or AdCampaign.Placement.MODAL).strip().lower()
            if value not in AdCampaign.Placement.values:
                raise ValueError("placement must be hero or modal.")
        elif kind == "dimension":
            value = str(value or "").strip()
            if value and not DIMENSION_RE.fullmatch(value):
                raise ValueError(f"{api_name} must use px, %, rem, vw, or vh units.")
        elif kind == "text":
            value = str(value or "").strip()
            if len(value) > 120:
                raise ValueError("Button text cannot exceed 120 characters.")
        elif kind == "link":
            value = str(value or "").strip()
            if value:
                parsed = urlparse(value)
                if value.startswith("//") or (parsed.scheme and parsed.scheme not in {"http", "https"}):
                    raise ValueError("Button link must be a relative path or an HTTP(S) URL.")
        elif kind == "color":
            value = str(value or "").strip()
            if not COLOR_RE.fullmatch(value):
                raise ValueError(f"{api_name} must be a six-digit hex color.")
        elif kind == "size":
            value = str(value or "")
            if value not in {"small", "medium", "large"}:
                raise ValueError("buttonSize must be small, medium, or large.")
        elif kind == "radius":
            value = str(value or "").strip()
            if not re.fullmatch(r"\d{1,2}px", value):
                raise ValueError("buttonBorderRadius must be a pixel value between 0px and 99px.")
        elif kind in {"seconds", "order"}:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{api_name} must be a non-negative integer.")
            if value < 0 or (kind == "seconds" and value > 3600):
                raise ValueError(f"{api_name} is outside the allowed range.")
        elif kind == "bool":
            if isinstance(value, bool):
                pass
            elif str(value).lower() in {"true", "1"}:
                value = True
            elif str(value).lower() in {"false", "0"}:
                value = False
            else:
                raise ValueError("active must be true or false.")
        result[field] = value
    if instance is None and (not data.get("buttonColor") or not data.get("buttonBg")):
        result.setdefault("button_color", "#ffffff")
        result.setdefault("button_bg", "#0f172a")
    return result


def _upload_ad_image(upload):
    if not upload or upload.size == 0:
        raise ValueError("Choose an image to upload.")
    if upload.size > MAX_AD_IMAGE_BYTES:
        raise ValueError("Ad image must be 10 MB or smaller.")
    mime = upload.content_type or ""
    signature = IMAGE_TYPES.get(mime)
    if signature is None:
        raise ValueError("Upload a JPEG, PNG, WebP, or GIF image.")
    header = upload.read(16)
    upload.seek(0)
    if not signature[1](header):
        raise ValueError("The uploaded file does not match its image type.")
    key = f"ads/{uuid.uuid4().hex}.{signature[0]}"
    s3_client().put_object(
        Bucket=settings.COURSE_MEDIA_BUCKET,
        Key=key,
        Body=upload,
        ContentType=mime,
        CacheControl="public, max-age=3600",
        ServerSideEncryption=settings.COURSE_S3_SERVER_SIDE_ENCRYPTION,
    )
    return key


class AdminAdsListCreateView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        return Response([_ad_payload(ad) for ad in AdCampaign.objects.all()])

    def post(self, request):
        try:
            fields = _parse_fields(request.data)
            key = _upload_ad_image(request.FILES.get("image_file"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except (BotoCoreError, ClientError):
            return Response({"detail": "Could not store the campaign image."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        ad = AdCampaign.objects.create(image_key=key, created_by=request.user, **fields)
        return Response(_ad_payload(ad), status=status.HTTP_201_CREATED)


class AdminAdDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def put(self, request, ad_id):
        ad = get_object_or_404(AdCampaign, ad_id=ad_id)
        try:
            fields = _parse_fields(request.data, ad)
            new_key = _upload_ad_image(request.FILES["image_file"]) if request.FILES.get("image_file") else None
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except (BotoCoreError, ClientError):
            return Response({"detail": "Could not store the campaign image."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        old_key = ad.image_key
        for field, value in fields.items():
            setattr(ad, field, value)
        if new_key:
            ad.image_key = new_key
        try:
            ad.save()
        except Exception:
            if new_key:
                try:
                    s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=new_key)
                except (BotoCoreError, ClientError):
                    pass
            raise
        if new_key:
            try:
                s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=old_key)
            except (BotoCoreError, ClientError):
                pass
        return Response(_ad_payload(ad))

    def delete(self, request, ad_id):
        ad = get_object_or_404(AdCampaign, ad_id=ad_id)
        try:
            s3_client().delete_object(Bucket=settings.COURSE_MEDIA_BUCKET, Key=ad.image_key)
        except (BotoCoreError, ClientError):
            return Response({"detail": "Could not remove the campaign image. The ad was kept."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        ad.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PublicActiveAdsView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        ads = AdCampaign.objects.filter(active=True)
        placement = request.query_params.get("placement")
        if placement in AdCampaign.Placement.values:
            ads = ads.filter(placement=placement)
        return Response([_ad_payload(ad) for ad in ads])


class AdEventTrackView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, ad_id):
        kind = request.data.get("kind")
        if kind not in {"view", "click"}:
            return Response({"detail": "Event kind must be view or click."}, status=status.HTTP_400_BAD_REQUEST)
        field = "views" if kind == "view" else "clicks"
        updated = AdCampaign.objects.filter(ad_id=ad_id, active=True).update(**{field: F(field) + 1})
        if not updated:
            return Response({"detail": "Active ad campaign not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"tracked": True}, status=status.HTTP_202_ACCEPTED)
