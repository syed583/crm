"""What people are told about copy trading. Each line is one audit record; the bells and the Telegram bots read them from there."""

from __future__ import annotations

from clients.models import log


def notice(client, text: str, account=None) -> None:
    """A message for a client: their bell and, when connected, their Telegram."""
    log("copy_notice", client=client, account=account, detail=text)


def trade(client, text: str, account=None) -> None:
    """A copied trade, for the client's bell only: Telegram already announces every trade from MT5."""
    log("copy_trade", client=client, account=account, detail=text)


def failed(sub, text: str) -> None:
    """For the Owner and Finance: a trade could not be copied or closed."""
    log("copy_trade_failed", client=sub.client, account=sub.account, detail=text)
