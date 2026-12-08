from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect, render

from clients.models import log

from . import telegram
from .models import MONEY_ROLES, ROLES, TelegramLink, has_role


@login_required
def telegram_page(request):
    """Connect or disconnect this person's own Telegram: staff on the admin bot, clients on the client bot."""
    user = request.user
    bot = telegram.bot_of(user)
    ready = telegram.ready(bot)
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
            elif action == "claim" and ready:
                if telegram.claim(user, request.POST.get("chat", "")):
                    log("telegram_connected", actor=user, request=request)
                    messages.success(request, "Telegram connected.")
                return redirect("telegram_page")
            elif action == "check" and ready:
                telegram.tick()
                return redirect("telegram_page")
            elif action == "test" and ready:
                link = TelegramLink.objects.filter(user=user).exclude(chat_id="").first()
                if link:
                    telegram.send(link.chat_id, "Test alert from your CRM.", bot)
                    messages.success(request, "Test message sent.")
                return redirect("telegram_page")
        except telegram.TelegramError as exc:
            messages.error(request, str(exc))
    link = TelegramLink.objects.filter(user=user).exclude(chat_id="").first()
    gets_admin = user.is_staff and has_role(user, *ROLES)
    gets_credit = user.is_staff and has_role(user, *MONEY_ROLES)
    return render(request, "core/telegram.html", {
        "ready": ready, "link": link, "url": url, "app_url": telegram.app_link(url) if url else "", "code": url.rpartition("start=")[2], "gets_admin": gets_admin, "gets_credit": gets_credit,
        "events": [title for title, roles in telegram.STAFF_EVENTS.values() if user.is_staff and has_role(user, *roles)],
        "waiting": telegram.waiting() if gets_admin and not link else [],
        "client_bot_ready": telegram.ready(telegram.CLIENT) if user.is_staff else False,
        "client_bot_connected": TelegramLink.objects.filter(user__is_staff=False).exclude(chat_id="").count() if user.is_staff else 0,
    })


@login_required
def telegram_status(request):
    """Asked by the Connect page every few seconds: has this person pressed Start yet?"""
    mine = TelegramLink.objects.filter(user=request.user).exclude(chat_id="")
    bot = telegram.bot_of(request.user)
    if not mine.exists() and telegram.ready(bot):
        try:
            telegram.read_replies(bot)
        except telegram.TelegramError:
            pass
    return JsonResponse({"connected": mine.exists()})
