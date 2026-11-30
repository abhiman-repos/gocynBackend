from django.db.models import CharField
from django.db.models.functions import Cast

from users.models import UserProfile
from .models import Notification, NotificationPreference


def notify_course_approved(course):
    """Create in-app approval and category-interest notifications."""
    approved_key = course.reviewed_at.isoformat() if course.reviewed_at else course.updated_at.isoformat()
    instructor_preference = NotificationPreference.objects.filter(instructor=course.instructor).only("in_app_enabled").first()
    if instructor_preference is None or instructor_preference.in_app_enabled:
        Notification.objects.get_or_create(
            instructor=course.instructor,
            dedupe_key=f"course-approved:{course.course_id}:{approved_key}",
            defaults={
                "title": "Your course is approved",
                "message": f'"{course.title}" is approved and now visible to learners.',
                "notification_type": "course_approved",
                "redirect_url": f"/instructors/dashboard/programs/course/edit/{course.course_id}",
            },
        )

    category = (course.category or "").strip()
    if not category:
        return
    # The database narrows candidates first; casefold comparison handles category casing consistently.
    profiles = (
        UserProfile.objects
        .annotate(interests_text=Cast("career_interests", output_field=CharField()))
        .filter(interests_text__icontains=category)
        .only("user_id", "career_interests")
    )
    user_ids = []
    wanted = category.casefold()
    for profile in profiles.iterator(chunk_size=500):
        interests = profile.career_interests or []
        if isinstance(interests, list) and any(
            isinstance(interest, str) and interest.strip().casefold() == wanted
            for interest in interests
        ):
            user_ids.append(profile.user_id)
    if user_ids:
        disabled_user_ids = set(NotificationPreference.objects.filter(
            user_id__in=user_ids, in_app_enabled=False
        ).values_list("user_id", flat=True))
        recipient_ids = set(user_ids) - disabled_user_ids
    else:
        recipient_ids = set()
    if recipient_ids:
        Notification.objects.bulk_create(
            [Notification(
                user_id=user_id,
                title=f"New course in {category}",
                message=f'"{course.title}" is now available. Explore the course and start learning.',
                notification_type="course_recommendation",
                redirect_url=f"/courses/{course.course_id}",
                dedupe_key=f"course-category:{course.course_id}:{approved_key}",
            ) for user_id in recipient_ids],
            batch_size=500,
            ignore_conflicts=True,
        )
