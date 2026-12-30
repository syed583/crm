"""Start-up checks that say out loud when a production setting is unsafe (they never stop the server from starting)."""
from django.conf import settings
from django.core.checks import Warning, register


@register()
def staff_2fa_check(app_configs, **kwargs):
    if not settings.DEBUG and not getattr(settings, "CRM_REQUIRE_2FA", True):
        return [Warning("Staff two-factor login is switched off (CRM_REQUIRE_2FA is not 1) while DEBUG is off.",
                        hint="Set CRM_REQUIRE_2FA=1 in .env so every staff login needs its second step.", id="core.W001")]
    return []


@register()
def redis_check(app_configs, **kwargs):
    if getattr(settings, "CRM_REDIS_URL", "") and not getattr(settings, "CRM_REDIS_ACTIVE", False):
        return [Warning("CRM_REDIS_URL is set but the redis package is not installed, so the built-in memory is used.",
                        hint=r"Run: .venv\Scripts\pip install redis, then restart STG-CRM.", id="core.W002")]
    return []
