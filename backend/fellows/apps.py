from django.apps import AppConfig


class FellowsConfig(AppConfig):
    name = 'fellows'

    def ready(self):
        from . import signals  # noqa: F401
