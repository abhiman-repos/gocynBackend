
from django.db.models.signals import post_delete
from django.dispatch import receiver
import logging
from instructors.models import InstructorProfile

logger = logging.getLogger(__name__)


@receiver(post_delete, sender=InstructorProfile)
def _cleanup_avatar_on_profile_delete(sender, instance, **kwargs):
    if not instance.profile_photo:
        return
    try:
        instance.profile_photo.storage.delete(instance.profile_photo.name)
    except Exception:
        logger.exception("Failed to delete instructor avatar after profile deletion")
