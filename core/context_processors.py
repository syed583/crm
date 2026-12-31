from .models import MONEY_ROLES, Setting, can_settle, has_role, user_roles


def _role_title(user) -> str:
    """What the menu shows under a staff member's name."""
    if not (user and user.is_authenticated and user.is_staff):
        return ""
    roles = user_roles(user)
    if "Owner" in roles:
        return "Super admin"
    if "Admin" in set(user.groups.values_list("name", flat=True)):
        return "Admin"
    return ", ".join(sorted(roles)) or ("Settlement" if can_settle(user) else "Staff")


def crm(request):
    user = getattr(request, "user", None)
    vals = Setting.all_values()
    waiting, can_see, unread = 0, {}, 0
    settles = bool(user and can_settle(user))
    only_settles = settles and not user_roles(user)        # nothing else in the menu, and no background checks
    if user and user.is_authenticated and user.is_staff and not only_settles:
        from support.waiting import waiting_count

        from .access import levels
        can_see = {area: have != "none" for area, have in levels(user).items()}
        waiting = waiting_count() if can_see["support"] else 0
        from .notifications import unread_count
        unread = unread_count(user)
    client_new = 0
    call_peer = call_ice = ""
    has_ib = False
    trdgo_on = False
    if user and user.is_authenticated and not user.is_staff and getattr(user, "client", None):
        from .notifications import client_unread
        client_new = client_unread(user.client, user)
        from clients import trdgo
        trdgo_on = trdgo.configured()
        from . import calls
        call_peer = calls.peer_id(user.pk) if calls.calls_enabled() else ""      # the client's own call address, for the incoming-call script
        call_ice = calls.ice_json(user.pk) if call_peer else ""
        has_ib = user.client.__class__.objects.filter(pk=user.client.pk, ib__isnull=False).exists()      # the Client | IB switch is only for someone who has an IB profile
    return {
        "brand": vals,
        "can_settle": settles,
        "settlement_only": only_settles,
        "can_see": can_see,
        "support_waiting": waiting,
        "notif_unread": unread,
        "client_unread": client_new,
        "has_ib": has_ib,
        "call_peer_id": call_peer,
        "call_ice": call_ice,
        "calls_on": Setting.get("calls_enabled") != "0",
        "trdgo_on": trdgo_on,
        "roles": user_roles(user) if user else set(),
        "role_title": _role_title(user),
        "can_money": has_role(user, *MONEY_ROLES) if user and user.is_authenticated else False,
        "is_owner": has_role(user, "Owner") if user and user.is_authenticated else False,
    }
