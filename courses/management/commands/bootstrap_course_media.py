from botocore.exceptions import ClientError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from courses.aws import ensure_moderation_queue, s3_client


class Command(BaseCommand):
    help = "Create private media and default-storage buckets and configure course uploads."

    def _ensure_bucket(self, client, bucket):
        try:
            client.head_bucket(Bucket=bucket)
            return
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in {"404", "NoSuchBucket", "NotFound"}:
                raise CommandError(f"Could not inspect storage bucket {bucket}: {exc}") from exc
        try:
            if settings.AWS_S3_REGION_NAME == "us-east-1":
                client.create_bucket(Bucket=bucket)
            else:
                client.create_bucket(
                    Bucket=bucket,
                    CreateBucketConfiguration={"LocationConstraint": settings.AWS_S3_REGION_NAME},
                )
        except ClientError as exc:
            raise CommandError(f"Could not create storage bucket {bucket}: {exc}") from exc

        client.put_public_access_block(
            Bucket=bucket,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        client.put_bucket_encryption(
            Bucket=bucket,
            ServerSideEncryptionConfiguration={"Rules": [{
                "ApplyServerSideEncryptionByDefault": {
                    "SSEAlgorithm": settings.COURSE_S3_SERVER_SIDE_ENCRYPTION,
                },
            }]},
        )

    def handle(self, *args, **options):
        if not settings.COURSE_MEDIA_BUCKET:
            raise CommandError("Set COURSE_MEDIA_BUCKET before bootstrapping media storage.")
        client = s3_client()
        bucket = settings.COURSE_MEDIA_BUCKET
        storage_buckets = {bucket, settings.AWS_STORAGE_BUCKET_NAME}
        for storage_bucket in storage_buckets:
            if storage_bucket:
                self._ensure_bucket(client, storage_bucket)

        origins = settings.COURSE_UPLOAD_ALLOWED_ORIGINS
        client.put_bucket_cors(
            Bucket=bucket,
            CORSConfiguration={"CORSRules": [{
                "AllowedOrigins": origins,
                "AllowedMethods": ["GET", "PUT", "POST", "HEAD"],
                "AllowedHeaders": ["*"],
                "ExposeHeaders": ["ETag"],
                "MaxAgeSeconds": 3600,
            }]},
        )
        client.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration={"Rules": [{
                "ID": "abort-incomplete-course-video-uploads",
                "Status": "Enabled",
                "Filter": {"Prefix": "course-media/"},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 2},
            }]},
        )
        queue_url = ensure_moderation_queue()
        self.stdout.write(self.style.SUCCESS(
            f"Ready: private media bucket {bucket}, multipart CORS for {', '.join(origins)}, queue {queue_url}."
        ))
