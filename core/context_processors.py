from .models import MONEY_ROLES, Setting, has_role, user_roles


def _role_title(user) -> str:
    """What the menu shows under a staff member's name."""
    if not (user and user.is_authenticated and user.is_staff):
        return ""
    roles = user_roles(user)
    if "Owner" in roles:
        return "Super admin"
    if "Admin" in set(user.groups.values_list("name", flat=True)):
        return "Admin"
    return ", ".join(sorted(roles)) or "Staff"


def crm(request):
    user = getattr(request, "user", None)
    vals = Setting.all_values()
    waiting, can_see, unread = 0, {}, 0
    if user and user.is_authenticated and user.is_staff:
        from support.waiting import waiting_count

        from .access import levels
        can_see = {area: have != "none" for area, have in levels(user).items()}
        waiting = waiting_count() if can_see["support"] else 0
        from .notifications import unread_count
        unread = unread_count(user)
    return {
        "brand": vals,
        "can_see": can_see,
        "support_waiting": waiting,
        "notif_unread": unread,
        "roles": user_roles(user) if user else set(),
        "role_title": _role_title(user),
        "can_money": has_role(user, *MONEY_ROLES) if user and user.is_authenticated else False,
        "is_owner": has_role(user, "Owner") if user and user.is_authenticated else False,
    }
