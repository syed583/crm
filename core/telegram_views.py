from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from clients.models import log

from . import telegram
from .models import MONEY_ROLES, TelegramLink, has_role


@login_required
def telegram_page(request):
    """Connect or disconnect this person's own Telegram."""
    user = request.user
    ready = bool(telegram.token())
    url = ""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "connect" and ready:
                url = telegram.connect_link(user)
            elif action == "disconnect":
                TelegramLink.objects.filter(user=user).delete()
                log("telegram_disconnected", actor=user, client=getattr(user, "client", None), request=request)
                messages.success(request, "Telegram alerts are switched off.")
                return redirect("telegram_page")
            elif action == "check" and ready:
                telegram.tick()
                return redirect("telegram_page")
            elif action == "test" and ready:
                link = TelegramLink.objects.filter(user=user).exclude(chat_id="").first()
                if link:
                    telegram.send(link.chat_id, "Test alert from your CRM.")
                    messages.success(request, "Test message sent.")
                return redirect("telegram_page")
        except telegram.TelegramError as exc:
            messages.error(request, str(exc))
    link = TelegramLink.objects.filter(user=user).exclude(chat_id="").first()
    return render(request, "core/telegram.html", {"ready": ready, "link": link, "url": url, "code": url.rpartition("start=")[2],
                                                  "gets_admin": user.is_staff and has_role(user, *MONEY_ROLES)})
