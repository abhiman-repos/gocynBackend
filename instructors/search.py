import re
import unicodedata

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from courses.aws import presigned_thumbnail_url
from courses.models import Course
from instructors.models import Instructor, InstructorProfile


STOP_WORDS = {
    "a", "an", "and", "are", "for", "from", "i", "in", "is", "it", "learn",
    "me", "my", "of", "on", "or", "please", "the", "to", "with", "want",
}
CONCEPTS = (
    ("web development", "website", "web app", "frontend", "front end", "backend", "back end", "html", "css", "javascript", "react", "node"),
    ("frontend development", "ui", "user interface", "web design", "react", "javascript", "html", "css"),
    ("backend development", "server", "api", "database", "django", "python", "node", "cloud"),
    ("programming", "coding", "software development", "computer science", "python", "javascript", "java", "c++", "c#"),
    ("data science", "data analytics", "analytics", "machine learning", "artificial intelligence", "ai", "statistics", "pandas", "python"),
    ("machine learning", "artificial intelligence", "ai", "deep learning", "neural networks", "data science", "python"),
    ("cybersecurity", "cyber security", "ethical hacking", "penetration testing", "network security", "information security"),
    ("cloud computing", "aws", "azure", "devops", "docker", "kubernetes", "infrastructure"),
    ("product design", "ui ux", "ux design", "user experience", "figma", "prototyping", "visual design"),
    ("digital marketing", "seo", "social media", "content marketing", "google ads", "marketing strategy"),
    ("career coaching", "career coach", "interview", "interview preparation", "resume", "cv", "job search", "portfolio", "career guidance"),
    ("mentoring", "mentor", "coach", "coaching", "teacher", "instructor", "guidance", "career advice"),
    ("communication", "public speaking", "presentation skills", "writing", "leadership", "soft skills"),
)
TOKEN_RE = re.compile(r"[a-z0-9+#]+")


def _normalize(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(TOKEN_RE.findall(value.lower()))


def _tokens(value):
    tokens = set()
    for word in TOKEN_RE.findall(_normalize(value)):
        # Normalize common English plurals so natural queries such as
        # "build websites" and "practice interviews" match singular catalog text.
        if len(word) > 4 and word.endswith("ies"):
            word = f"{word[:-3]}y"
        elif len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if word not in STOP_WORDS:
            tokens.add(word)
    return tokens


def _weighted_query(query):
    normalized = _normalize(query)
    weights = {term: 1.0 for term in _tokens(query)}
    for concept in CONCEPTS:
        normalized_phrases = {_normalize(phrase) for phrase in concept}
        if any(phrase and (phrase in normalized or _tokens(phrase) & weights.keys()) for phrase in normalized_phrases):
            for phrase in concept:
                for term in _tokens(phrase):
                    weights[term] = max(weights.get(term, 0), 0.48)
    return normalized, weights


def _rank(query, fields):
    normalized_query, weighted_terms = _weighted_query(query)
    score = 0.0
    for text, field_weight in fields:
        normalized_text = _normalize(text)
        if not normalized_text:
            continue
        document_terms = _tokens(normalized_text)
        if normalized_query and normalized_query in normalized_text:
            score += field_weight * 2.5
        field_score = sum(weight * field_weight for term, weight in weighted_terms.items() if term in document_terms)
        if field_score:
            score += field_score / (len(document_terms) ** 0.25)
    return score


def _mentor_payload(instructor):
    profile = instructor.profile
    expertise_values = profile.expertise if isinstance(profile.expertise, list) else [profile.expertise]
    expertise = ", ".join(str(value).strip() for value in expertise_values if str(value).strip())
    try:
        image_url = profile.get_avatar_url()
    except Exception:
        image_url = None
    return {
        "_id": str(instructor.instructor_id),
        "name": profile.full_name,
        "email": instructor.email,
        "bio": profile.bio,
        "expertise": expertise,
        "skills": profile.skills,
        "company": profile.company,
        "currentRole": profile.current_role,
        "experience": profile.years_of_experience,
        "imageUrl": image_url,
        "status": "Active",
        "created_at": profile.created_at,
        "updated_at": profile.updated_at,
    }


def _search_courses(query, limit):
    ranked = []
    queryset = Course.objects.filter(
        status=Course.Status.PUBLISHED, archived_at__isnull=True
    ).select_related(
        "instructor", "instructor__profile"
    ).prefetch_related("sections__lessons")
    for course in queryset:
        profile = getattr(course.instructor, "profile", None)
        outcomes = " ".join(course.learning_outcomes or []) if isinstance(course.learning_outcomes, list) else str(course.learning_outcomes)
        fields = [
            (course.title, 4.0), (course.category, 3.0), (course.level, 1.0),
            (course.description, 1.25), (outcomes, 1.8), (course.prerequisites, 0.8),
            (profile.full_name if profile else "", 1.4),
        ]
        score = _rank(query, fields)
        if score <= 0:
            continue
        payload = {
            "_id": str(course.course_id), "id": str(course.course_id),
            "title": course.title, "description": course.description,
            "category": course.category, "level": course.level,
            "duration": course.duration,
            "instructor": profile.full_name if profile else course.instructor.email,
            "price": "Free" if course.price <= 0 else str(course.price),
            "imageUrl": presigned_thumbnail_url(course.thumbnail_key),
            "thumbnail_url": presigned_thumbnail_url(course.thumbnail_key),
            "lessons": sum(len(section.lessons.all()) for section in course.sections.all()),
            "learning_outcomes": course.learning_outcomes,
            "search_score": round(score, 4),
        }
        ranked.append((score, payload))
    ranked.sort(key=lambda row: (-row[0], row[1]["title"].casefold()))
    return [payload for _, payload in ranked[:limit]]


def _search_mentors(query, limit):
    ranked = []
    queryset = Instructor.objects.filter(status=Instructor.Status.APPROVED).select_related("profile")
    for instructor in queryset:
        try:
            profile = instructor.profile
        except InstructorProfile.DoesNotExist:
            continue
        expertise = profile.expertise if isinstance(profile.expertise, list) else [profile.expertise]
        fields = [
            (profile.full_name, 3.0), (" ".join(str(item) for item in expertise), 4.0),
            (profile.skills, 3.2), (profile.current_role, 2.0), (profile.company, 1.2),
            (profile.bio, 1.2), (profile.teaching_style, 1.3), (profile.target_audience, 1.2),
            (profile.past_mentoring_exp, 1.0),
        ]
        score = _rank(query, fields)
        if score > 0:
            ranked.append((score, _mentor_payload(instructor)))
    ranked.sort(key=lambda row: (-row[0], row[1]["name"].casefold()))
    return [payload for _, payload in ranked[:limit]]


class PublicMentorListView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        instructors = Instructor.objects.filter(status=Instructor.Status.APPROVED).select_related("profile")
        results = []
        for instructor in instructors:
            try:
                results.append(_mentor_payload(instructor))
            except InstructorProfile.DoesNotExist:
                continue
        return Response(results)


class PublicInstructorDetailView(APIView):
    """Public instructor profile with their approved, published course catalog."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, instructor_id):
        from courses.views import _public_course_payload, _course_queryset

        try:
            instructor = Instructor.objects.select_related("profile").get(
                instructor_id=instructor_id,
                status=Instructor.Status.APPROVED,
            )
            profile = instructor.profile
        except (Instructor.DoesNotExist, InstructorProfile.DoesNotExist):
            from rest_framework.exceptions import NotFound
            raise NotFound("Instructor not found.")

        courses = _course_queryset().filter(
            instructor=instructor,
            status=Course.Status.PUBLISHED,
            archived_at__isnull=True,
        ).order_by("-updated_at")
        profile_data = _mentor_payload(instructor)
        profile_data.update({
            "currentRole": profile.current_role,
            "yearsOfExperience": profile.years_of_experience,
            "socialProfile": profile.social_profile,
            "offeringType": profile.offering_type,
            "teachingStyle": profile.teaching_style,
            "targetAudience": profile.target_audience,
            "preferredLanguages": profile.preferred_language,
            "achievements": profile.achievements,
            "courses": [_public_course_payload(course, include_lessons=False) for course in courses],
        })
        return Response(profile_data)


class SemanticCatalogSearchView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        query = str(request.query_params.get("q", "")).strip()
        target = request.query_params.get("type", "all").strip().lower()
        if len(query) < 2:
            return Response({"detail": "Enter at least two characters to search."}, status=400)
        if len(query) > 160:
            return Response({"detail": "Search queries must be 160 characters or fewer."}, status=400)
        if target not in {"all", "course", "mentor"}:
            return Response({"detail": "type must be all, course, or mentor."}, status=400)
        try:
            limit = min(max(int(request.query_params.get("limit", 12)), 1), 30)
        except (TypeError, ValueError):
            return Response({"detail": "limit must be an integer from 1 to 30."}, status=400)
        courses = _search_courses(query, limit) if target in {"all", "course"} else []
        mentors = _search_mentors(query, limit) if target in {"all", "mentor"} else []
        return Response({
            "query": query,
            "search_mode": "meaning-aware",
            "courses": courses,
            "mentors": mentors,
            "count": len(courses) + len(mentors),
        })
