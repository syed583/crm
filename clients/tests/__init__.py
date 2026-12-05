def make_owner(user):
    """Test helper: staff user with the Owner role (sees money, MT5 and settings pages)."""
    from core.models import ensure_roles
    from django.contrib.auth.models import Group
    ensure_roles()
    user.groups.add(Group.objects.get(name="Owner"))
    return user
