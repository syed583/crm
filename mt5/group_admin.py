"""Rules for creating, editing and removing MT5 groups and for moving an account between groups.

Every change is checked first, done on the MT5 server, mirrored into the CRM's tables and written to the audit log.
"""

from __future__ import annotations

import re

from clients.models import TradingAccount, log

from .admin_service import BS, CONNECT_FLAG, get_admin_service, manageable
from .manager_service import get_manager_service
from .models import GroupMapping, MT5Group

NAME_PART = re.compile(r"^[A-Za-z0-9 ._\-]+$")


class GroupRuleError(Exception):
    pass


def kind_of(name: str) -> str:
    return "demo" if name.split(BS)[0].lower().startswith("demo") else "real"


def validate_new_name(name: str) -> str:
    name = (name or "").strip().replace("/", BS)
    if not manageable(name):
        raise GroupRuleError(f"The name must start with real{BS} or demo{BS}CRM{BS}")
    parts = name.split(BS)
    if len(name) > 64 or any(not p.strip() or p != p.strip() or not NAME_PART.match(p) for p in parts):
        raise GroupRuleError("Use letters, numbers, spaces, dots, dashes and underscores between the backslashes, 64 characters at most.")
    return name


def _mirror(cfg) -> MT5Group:
    """Write one group's server configuration into the CRM's tables."""
    group, _ = MT5Group.objects.update_or_create(name=cfg.name, defaults={
        "currency": cfg.currency, "company": cfg.company, "margin_call": cfg.margin_call, "margin_stop_out": cfg.stop_out,
        "permissions_flags": cfg.permissions_flags, "present_in_last_import": True})
    GroupMapping.objects.get_or_create(group=group, defaults={"kind": GroupMapping.suggest_kind(cfg.name),
                                                              "book": GroupMapping.suggest_book(cfg.name)})
    return group


def accounts_on_server(name: str) -> int:
    with get_manager_service() as svc:
        return svc.count_group_users(name)


def create_group(name: str, template: str, *, actor, request=None) -> MT5Group:
    name = validate_new_name(name)
    if not template or kind_of(template) != kind_of(name):
        raise GroupRuleError("Copy a demo group for a demo group, and a real group for a real group.")
    with get_admin_service() as adm:
        if any(n.lower() == name.lower() for n in adm.names()):
            raise GroupRuleError("A group with this name already exists.")
        if adm.group(template) is None:
            raise GroupRuleError("The group to copy is not on the server.")
        adm.create_group(name, template)
        cfg = adm.group(name)
    if cfg is None:
        raise GroupRuleError("The server did not keep the new group.")
    group = _mirror(cfg)
    log("mt5_group_created", actor=actor, request=request, detail=f"{name} copied from {template}")
    return group


def edit_group(group: MT5Group, *, connection: bool, margin_call: float, stop_out: float, actor, request=None) -> MT5Group:
    if not manageable(group.name):
        raise GroupRuleError("This group cannot be changed from the CRM.")
    if not (0 <= stop_out <= margin_call <= 1000):
        raise GroupRuleError("Stop out must be between 0 and the margin call level.")
    with get_admin_service() as adm:
        before = adm.group(group.name)
        if before is None:
            raise GroupRuleError("The group is not on the server any more.")
        adm.update_group(group.name, connection=connection, margin_call=margin_call, stop_out=stop_out)
        cfg = adm.group(group.name)
    group = _mirror(cfg)
    log("mt5_group_edited", actor=actor, request=request,
        detail=f"{group.name}: connection {before.connection}->{cfg.connection}, margin call {before.margin_call}->{cfg.margin_call}, "
               f"stop out {before.stop_out}->{cfg.stop_out}"[:250])
    return group


def remove_group(group: MT5Group, *, typed_name: str, actor, request=None) -> None:
    if not manageable(group.name):
        raise GroupRuleError("This group cannot be removed from the CRM.")
    if (typed_name or "").strip() != group.name:
        raise GroupRuleError("Type the full group name exactly to confirm removal.")
    count = accounts_on_server(group.name)
    if count:
        raise GroupRuleError(f"{count} account(s) are still in this group. Move them to another group first.")
    with get_admin_service() as adm:
        adm.delete_group(group.name)
        if adm.group(group.name) is not None:
            raise GroupRuleError("The server did not remove the group.")
    group.present_in_last_import = False
    group.account_count = 0
    group.save(update_fields=["present_in_last_import", "account_count"])
    GroupMapping.objects.filter(group=group).update(open_for_new_accounts=False)
    log("mt5_group_removed", actor=actor, request=request, detail=group.name)


def move_account(login: int, target: MT5Group, *, actor, request=None) -> str:
    """Move one MT5 login to another group. Returns the old group name."""
    account = TradingAccount.objects.select_related("client", "group").filter(login=login).first()
    with get_manager_service() as svc:
        info = svc.user_info(login)
        if info is None:
            raise GroupRuleError("That login is not on the server, or the CRM's manager login may not see it.")
        old = info.group
        if old == target.name:
            raise GroupRuleError("The account is already in that group.")
        if not manageable(old) or not manageable(target.name):
            raise GroupRuleError("Accounts can be moved only between real groups, or between CRM demo groups.")
        if kind_of(old) != kind_of(target.name):
            raise GroupRuleError("A demo account cannot become a real account, or the other way round.")
        source = MT5Group.objects.filter(name=old).first()
        if source and (source.currency or "USD") != (target.currency or "USD"):
            raise GroupRuleError(f"Currencies differ: {source.currency} and {target.currency}.")
        if target.permissions_flags is not None and not target.permissions_flags & CONNECT_FLAG:
            raise GroupRuleError("The target group does not allow login. Pick another group or switch login on first.")
        positions, orders = svc.open_trade_counts(login)
        if positions or orders:
            raise GroupRuleError(f"The account has {positions} open position(s) and {orders} pending order(s). Close them first.")
        svc.move_account(login, target.name)
        after = svc.user_info(login)
    if after is None or after.group != target.name:
        raise GroupRuleError("The server did not move the account.")
    if account:
        mapping = GroupMapping.objects.filter(group=target).select_related("product").first()
        account.group = target
        account.product = mapping.product if mapping else None
        account.save(update_fields=["group", "product"])
    log("account_group_moved", actor=actor, client=account.client if account else None, account=account, request=request,
        detail=f"{login}: {old} -> {target.name}"[:250])
    return old


def create_spread_group(name: str, template: str, points: int, *, actor, request=None) -> MT5Group:
    """A new group copied from an existing one, with the spread widened by `points` on every symbol.

    Only ever applied to a group created here, so no existing client's prices change.
    """
    if not 0 <= int(points) <= 500:
        raise GroupRuleError("The spread markup must be between 0 and 500 points.")
    group = create_group(name, template, actor=actor, request=request)
    with get_admin_service() as adm:
        adm.set_spread_markup(group.name, int(points))
        got = adm.spread_markups(group.name)
    if not got or any(v != int(points) for v in got):
        raise GroupRuleError(f"The group {group.name} was created but the server did not keep the spread. Check it in MT5 Administrator.")
    GroupMapping.objects.filter(group=group).update(open_for_new_accounts=False)   # only referred clients are placed here
    log("mt5_spread_group_created", actor=actor, request=request, detail=f"{group.name}: +{points} points, copied from {template}")
    return group
