import json

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _credentials():
    access_key = settings.AWS_ACCESS_KEY_ID
    secret_key = settings.AWS_SECRET_ACCESS_KEY
    if access_key and secret_key:
        return {"aws_access_key_id": access_key, "aws_secret_access_key": secret_key}
    if access_key or secret_key:
        raise ImproperlyConfigured("Set both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or use an AWS IAM role.")
    if settings.DEBUG:
        return {"aws_access_key_id": "test", "aws_secret_access_key": "test"}
    # In production, let boto3 use the configured IAM role/credential provider chain.
    return {}


def s3_client(browser=False):
    endpoint = settings.COURSE_S3_BROWSER_ENDPOINT_URL if browser else settings.AWS_S3_ENDPOINT_URL
    return boto3.client(
        "s3",
        endpoint_url=endpoint or None,
        region_name=settings.AWS_S3_REGION_NAME,
        **_credentials(),
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
    )


def sqs_client():
    endpoint = settings.COURSE_SQS_ENDPOINT_URL or settings.AWS_S3_ENDPOINT_URL
    return boto3.client(
        "sqs",
        endpoint_url=endpoint or None,
        region_name=settings.AWS_S3_REGION_NAME,
        **_credentials(),
    )


def ensure_moderation_queue():
    client = sqs_client()
    try:
        return client.get_queue_url(QueueName=settings.COURSE_MODERATION_QUEUE_NAME)["QueueUrl"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {
            "AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist"
        }:
            raise
        return client.create_queue(
            QueueName=settings.COURSE_MODERATION_QUEUE_NAME,
            Attributes={"VisibilityTimeout": "21600", "ReceiveMessageWaitTimeSeconds": "20"},
        )["QueueUrl"]


def queue_video_scan(video_id):
    client = sqs_client()
    queue_url = ensure_moderation_queue()
    client.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps({"video_id": str(video_id)}),
    )


def presigned_video_url(video, *, expires=900):
    return s3_client(browser=True).generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.COURSE_MEDIA_BUCKET, "Key": video.object_key},
        ExpiresIn=expires,
    )


def abort_multipart(video):
    if not video.multipart_upload_id:
        return
    try:
        s3_client().abort_multipart_upload(
            Bucket=settings.COURSE_MEDIA_BUCKET,
            Key=video.object_key,
            UploadId=video.multipart_upload_id,
        )
    except ClientError:
        pass


def presigned_thumbnail_url(object_key, *, expires=3600):
    if not object_key:
        return ""
    return s3_client(browser=True).generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.COURSE_MEDIA_BUCKET, "Key": object_key},
        ExpiresIn=expires,
    )


def presigned_material_url(object_key, *, expires=900):
    return s3_client(browser=True).generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.COURSE_MEDIA_BUCKET, "Key": object_key},
        ExpiresIn=expires,
    )
