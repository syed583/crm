"""Small helpers about the MT5 server as shown to clients."""

from django.conf import settings

from mt5.models import ImportRun


def server_name(kind: str = "") -> str:
    """The server name clients type into MT5. A demo account shows CRM_MT5_DEMO_SERVER_NAME when one is set."""
    if kind == "demo":
        demo = getattr(settings, "CRM_MT5_DEMO_SERVER_NAME", "").strip()
        if demo:
            return demo
    name = getattr(settings, "CRM_MT5_SERVER_NAME", "")
    if name:
        return name
    run = ImportRun.objects.filter(ok=True).exclude(server_name="").first()
    return run.server_name if run else "ask support for the server name"


def server_address() -> str:
    return getattr(settings, "CRM_MT5_SERVER_ADDRESS", "") or ""
