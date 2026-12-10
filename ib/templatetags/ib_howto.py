from django import template

from ib.howto import BY_KEY

register = template.Library()


@register.inclusion_tag("ib/_howto.html")
def ib_howto(key, open_box=False):
    """The 'How this page works' box for one IB page."""
    title, purpose, steps = BY_KEY.get(key, ("", "", []))
    return {"title": title, "purpose": purpose, "steps": steps, "open_box": open_box, "staff_page": key != "partner_home"}
