"""
WSGI config for crm project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'crm.settings')

application = get_wsgi_application()

from core import tracing  # noqa: E402
tracing.setup()      # only does something when OTEL_EXPORTER_OTLP_ENDPOINT is set and the opentelemetry packages are installed
