import time
from datetime import timedelta

import boto3
from botocore.config import Config
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from courses.aws import _credentials
from courses.models import Course, CourseVideo


FLOCI_MANUAL_MESSAGE = (
    "Floci's Rekognition emulator returns stub image results and does not emulate video moderation. "
    "This video was not automatically cleared; an administrator must inspect it manually."
)


def rekognition_client():
    return boto3.client(
        "rekognition",
        endpoint_url=getattr(settings, "COURSE_REKOGNITION_ENDPOINT_URL", None) or None,
        region_name=settings.AWS_S3_REGION_NAME,
        **_credentials(),
        config=Config(retries={"max_attempts": 8, "mode": "standard"}),
    )


def _risk_score(detections):
    score = 0.0
    for item in detections:
        label = item.get("label", "").lower()
        parent = item.get("parent_label", "").lower()
        confidence = float(item.get("confidence", 0))
        if "explicit" in label or "explicit" in parent:
            severity = 1.0
        elif any(word in label or word in parent for word in ("suggestive", "non-explicit", "intimate")):
            severity = 0.65
        else:
            continue
        score = max(score, confidence * severity)
    return round(min(100, max(0, score)))


def _store_results(video, detections, model_version="", media_metadata=None):
    threshold = settings.COURSE_MODERATION_REVIEW_THRESHOLD
    has_flags = any(float(item.get("confidence", 0)) >= threshold for item in detections)
    video.findings = detections
    video.risk_score = _risk_score(detections)
    video.moderation_model_version = model_version or "unknown"
    video.media_metadata = media_metadata or {}
    duration_millis = video.media_metadata.get("DurationMillis")
    if duration_millis is not None:
        video.duration_seconds = max(0, round(float(duration_millis) / 1000))
    video.scan_provider = "amazon-rekognition-video"
    video.scan_status = CourseVideo.ScanStatus.FLAGGED if has_flags else CourseVideo.ScanStatus.CLEAN
    video.scan_error = ""
    video.scanned_at = timezone.now()
    video.save(update_fields=[
        "findings", "risk_score", "moderation_model_version", "scan_provider",
        "media_metadata", "duration_seconds", "scan_status", "scan_error", "scanned_at", "updated_at",
    ])
    _update_course_review_state(video.lesson.section.course_id)


def _update_course_review_state(course_id):
    with transaction.atomic():
        course = Course.objects.select_for_update().get(course_id=course_id)
        videos = CourseVideo.objects.filter(lesson__section__course=course)
        if not videos.exists():
            return
        pending = videos.exclude(scan_status__in=[
            CourseVideo.ScanStatus.CLEAN,
            CourseVideo.ScanStatus.FLAGGED,
            CourseVideo.ScanStatus.MANUAL_REVIEW,
            CourseVideo.ScanStatus.FAILED,
        ]).exists()
        if not pending and course.status == Course.Status.PROCESSING:
            course.status = Course.Status.IN_REVIEW
            course.save(update_fields=["status", "updated_at"])


def _run_floci_manual(video):
    video.scan_provider = "floci-manual-review"
    video.scan_status = CourseVideo.ScanStatus.MANUAL_REVIEW
    video.scan_error = FLOCI_MANUAL_MESSAGE
    video.scanned_at = timezone.now()
    video.risk_score = None
    video.findings = []
    video.save(update_fields=[
        "scan_provider", "scan_status", "scan_error", "scanned_at", "risk_score",
        "findings", "updated_at",
    ])
    _update_course_review_state(video.lesson.section.course_id)


def _start_or_resume_rekognition(video):
    client = rekognition_client()
    if video.moderation_job_id:
        return video.moderation_job_id
    response = client.start_content_moderation(
        Video={"S3Object": {"Bucket": settings.COURSE_MEDIA_BUCKET, "Name": video.object_key}},
        MinConfidence=settings.COURSE_MODERATION_MIN_CONFIDENCE,
        ClientRequestToken=str(video.video_id),
        JobTag=str(video.video_id),
    )
    video.moderation_job_id = response["JobId"]
    video.scan_provider = "amazon-rekognition-video"
    video.save(update_fields=["moderation_job_id", "scan_provider", "updated_at"])
    return video.moderation_job_id


def _wait_for_rekognition(video, job_id, heartbeat=None):
    client = rekognition_client()
    deadline = time.monotonic() + 6 * 60 * 60
    while True:
        page = client.get_content_moderation(JobId=job_id, MaxResults=1000, SortBy="TIMESTAMP")
        job_status = page.get("JobStatus")
        if job_status == "SUCCEEDED":
            detections = []
            model_version = page.get("ModerationModelVersion", "")
            media_metadata = (page.get("VideoMetadata") or [{}])[0]
            while True:
                for detection in page.get("ModerationLabels", []):
                    label = detection.get("ModerationLabel", {})
                    timestamp_ms = detection.get("Timestamp", 0)
                    detections.append({
                        "timestamp_ms": timestamp_ms,
                        "timestamp_seconds": round(timestamp_ms / 1000, 3),
                        "label": label.get("Name", "Unknown"),
                        "parent_label": label.get("ParentName", ""),
                        "confidence": round(float(label.get("Confidence", 0)), 3),
                    })
                token = page.get("NextToken")
                if not token:
                    break
                page = client.get_content_moderation(
                    JobId=job_id, MaxResults=1000, SortBy="TIMESTAMP", NextToken=token
                )
                model_version = page.get("ModerationModelVersion", model_version)
            _store_results(video, detections, model_version, media_metadata)
            return
        if job_status == "FAILED":
            raise RuntimeError(page.get("StatusMessage") or "Rekognition video moderation failed.")
        if time.monotonic() >= deadline:
            raise TimeoutError("Rekognition moderation exceeded the six-hour processing limit.")
        if heartbeat:
            heartbeat()
        time.sleep(20)


def process_video_moderation(video_id, heartbeat=None):
    video = CourseVideo.objects.select_related("lesson__section__course").get(video_id=video_id)
    if video.scan_status in {
        CourseVideo.ScanStatus.CLEAN,
        CourseVideo.ScanStatus.FLAGGED,
        CourseVideo.ScanStatus.MANUAL_REVIEW,
    }:
        return
    video.scan_status = CourseVideo.ScanStatus.SCANNING
    video.scan_error = ""
    video.save(update_fields=["scan_status", "scan_error", "updated_at"])
    mode = settings.COURSE_MODERATION_MODE
    if mode == "floci_manual":
        _run_floci_manual(video)
        return
    if mode != "aws_rekognition_video":
        raise ValueError(f"Unsupported COURSE_MODERATION_MODE: {mode}")
    job_id = _start_or_resume_rekognition(video)
    _wait_for_rekognition(video, job_id, heartbeat=heartbeat)
