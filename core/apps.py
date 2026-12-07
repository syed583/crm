from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'core'

    def ready(self):
        from . import lockout  # noqa: F401  connects the login signals
        from .scheduler import start_with_server
        start_with_server()
