"""Traces for OpenTelemetry. Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set in .env AND the opentelemetry packages are installed
(pip install opentelemetry-sdk opentelemetry-exporter-otlp opentelemetry-instrumentation-django). Never stops the server from starting."""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)


def setup() -> bool:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.django import DjangoInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        provider = TracerProvider(resource=Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "stg-crm")}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        DjangoInstrumentor().instrument()
        return True
    except Exception as exc:                      # a missing package or a wrong address must not take the CRM down
        log.warning("tracing is not on: %s", exc)
        return False
