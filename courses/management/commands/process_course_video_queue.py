import json
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from courses.aws import ensure_moderation_queue, sqs_client
from courses.models import CourseVideo
from courses.moderation import _update_course_review_state, process_video_moderation


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Consume Floci/AWS SQS course-video moderation jobs."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process at most one message, then exit.")

    def handle(self, *args, **options):
        try:
            client = sqs_client()
            queue_url = ensure_moderation_queue()
        except Exception as exc:
            raise CommandError(f"Could not connect to course moderation queue: {exc}") from exc

        self.stdout.write(f"Listening for video moderation jobs on {queue_url}")
        while True:
            response = client.receive_message(
                QueueUrl=queue_url,
                MaxNumberOfMessages=1,
                WaitTimeSeconds=20,
                VisibilityTimeout=300,
                MessageSystemAttributeNames=["ApproximateReceiveCount"],
            )
            messages = response.get("Messages", [])
            if not messages:
                if options["once"]:
                    return
                continue
            message = messages[0]
            receipt = message["ReceiptHandle"]
            last_visibility_refresh = time.monotonic()

            def heartbeat():
                nonlocal last_visibility_refresh
                if time.monotonic() - last_visibility_refresh >= 120:
                    client.change_message_visibility(
                        QueueUrl=queue_url, ReceiptHandle=receipt, VisibilityTimeout=300
                    )
                    last_visibility_refresh = time.monotonic()

            try:
                payload = json.loads(message.get("Body", "{}"))
                video_id = payload.get("video_id")
                if not video_id:
                    raise ValueError("Queue message does not contain video_id.")
                process_video_moderation(video_id, heartbeat=heartbeat)
            except Exception as exc:
                logger.exception("Course video moderation job failed")
                video_id = None
                try:
                    video_id = json.loads(message.get("Body", "{}")).get("video_id")
                    video = CourseVideo.objects.select_related("lesson__section").get(video_id=video_id)
                    video.scan_status = CourseVideo.ScanStatus.FAILED
                    video.scan_error = str(exc)[:2000]
                    video.scanned_at = timezone.now()
                    video.save(update_fields=["scan_status", "scan_error", "scanned_at", "updated_at"])
                    _update_course_review_state(video.lesson.section.course_id)
                except Exception:
                    logger.exception("Could not record failed moderation job")
            finally:
                client.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt)
            if options["once"]:
                return
