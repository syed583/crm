"""Payment gateways the Owner can switch on and off. A gateway that is off, or not fully set up, is not shown to clients and cannot be used."""

from __future__ import annotations

from dataclasses import dataclass

from . import rates
from .models import Setting

PREFIX = "gateway_"


@dataclass(frozen=True)
class Gateway:
    key: str
    name: str
    country: str
    currency: str
    method: str          # the value of Transaction.method a client picks
    note: str = ""


GATEWAYS = (
    Gateway("rameepay", "RameePay", "India", "INR", "rameepay", "UPI and bank in rupees"),
    Gateway("xlink_vnd", "X-Link", "Vietnam", "VND", "xlink_vnd", "QR code, in dong"),
    Gateway("xlink_idr", "X-Link", "Indonesia", "IDR", "xlink_idr", "QRIS, in rupiah"),
    Gateway("xlink_myr", "X-Link", "Malaysia", "MYR", "xlink_myr", "Online banking, in ringgit"),
)
BY_KEY = {g.key: g for g in GATEWAYS}
METHODS = {g.method for g in GATEWAYS}


def is_on(key: str) -> bool:
    return Setting.get(PREFIX + key + "_on") == "1"


def set_on(key: str, on: bool) -> None:
    Setting.set(PREFIX + key + "_on", "1" if on else "0")


def problem(gw: Gateway) -> str:
    """Why this gateway cannot be used yet, in plain words. Empty when everything it needs is in place."""
    from clients import rameepay, xlink
    if gw.key == "rameepay":
        if not rameepay.configured():
            return "The agent code, Encryption Key and Signing Key are not in .env yet."
    elif not xlink.configured(gw.currency):
        return f"The {gw.currency} shop id, API key and payment method id are not all in .env yet."
    if rates.rate_for(gw.currency) is None:
        return f"Set the USD to {gw.currency} rate first."
    return ""


def available(gw: Gateway) -> bool:
    return is_on(gw.key) and not problem(gw)


def available_methods() -> set[str]:
    """The payment methods clients may see and use now."""
    return {g.method for g in GATEWAYS if available(g)}
