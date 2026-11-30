import time
from storages.backends.s3 import S3Storage


class InstructorAvatarStorage(S3Storage):
    """
    Inherits EVERYTHING from settings:
        AWS_QUERYSTRING_AUTH = True   → .url returns a presigned URL
        AWS_DEFAULT_ACL      = None   → private object, no ACL header
        AWS_S3_FILE_OVERWRITE= False  → keeps old object until we delete it
        path-style addressing, endpoint, region, etc.
    Only overrides the folder prefix so instructor avatars are namespaced.
    """
    location = "instructors/avatars"


def instructor_avatar_path(instance, filename):
    """
    Unique per upload (timestamp) so:
      - replacing never collides with an old S3 object
      - CDN/browser can't serve a stale cached image
    """
    ext = filename.rsplit(".", 1)[-1].lower() or "jpg"
    instructor_id = instance.instructor.instructor_id
    return f"{instructor_id}/avatar-{int(time.time())}.{ext}"