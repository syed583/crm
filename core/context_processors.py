from .models import MONEY_ROLES, Setting, has_role, user_roles


def crm(request):
    user = getattr(request, "user", None)
    vals = Setting.all_values()
    waiting = 0
    if user and user.is_authenticated and user.is_staff:
        from support.waiting import waiting_count
        waiting = waiting_count()
    return {
        "brand": vals,
        "support_waiting": waiting,
        "roles": user_roles(user) if user else set(),
        "can_money": has_role(user, *MONEY_ROLES) if user and user.is_authenticated else False,
        "is_owner": has_role(user, "Owner") if user and user.is_authenticated else False,
    }
