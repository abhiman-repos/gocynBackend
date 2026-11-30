from django.apps import AppConfig


class InstructorsConfig(AppConfig):
    name = "instructors"
    def ready(self):
        from instructors import signals  # noqa: F401
