"""Set up an MT5 group from its name: live or demo, A/B book, product and leverage.

How it decides, in plain words:
- live or demo: the first part of the path ("real\\..." is live, "demo\\..." is demo; "coverage" and "test" are not for clients);
- A or B book: the end of the name ("-A", "-B", "-10A90B" ...);
- product: the parts of the last name (MX-STD-USD-70A30B -> STD). The CRM learns which part means which product from the groups
  the Owner has already set up (a group named ...-STD-... set to "Standard" teaches STD = Standard), and also matches common
  short forms of the product names (STD = Standard, PRM = Prime/Premium ...). If the name does not point clearly to ONE
  product, the group is left for the Owner instead of guessing;
- when the name does not say it, the group's MEMBERS decide (read from MT5, read only):
  1. its accounts: the product those accounts already have in the CRM (most of them wins);
  2. its symbols: the product of the set-up groups whose symbol list is most alike (shared symbols / all symbols), and only
     when they are at least 30% alike; a weaker likeness is not evidence, so the group then gets no product;
- leverage: the leverage most of the group's MT5 accounts use, else the leverage most used by set-up groups of that product,
  else the product's highest leverage.

A group set up this way stays CLOSED for new accounts: only the Owner opens it. Groups already set up are never changed.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from .models import BACKSLASH, MAX_LEVERAGE, GroupMapping, LeverageOption, MT5Group, ProductTier

MIN_SIMILARITY = 0.30          # below this, two symbol lists are not alike enough to decide a product
CURRENCIES = {"USD", "EUR", "GBP", "USC", "USDC", "USDT", "INR", "AED", "CNT", "JPY"}
SHORT_FORMS = {"STD": ("STANDARD",), "PRM": ("PRIME", "PREMIUM"), "PRE": ("PREMIUM", "PRIME"), "PRO": ("PRO", "PROFESSIONAL"),
               "ECN": ("ECN",), "RAW": ("RAW",), "CLS": ("CLASSIC",), "CLASSIC": ("CLASSIC",), "CENT": ("CENT",), "VIP": ("VIP",),
               "ZERO": ("ZERO",), "CRYPTO": ("CRYPTO",), "INDICES": ("INDICES", "INDEX"), "SPOT": ("SPOT",), "FUTURE": ("FUTURE",),
               "FUTURES": ("FUTURE",), "SYN": ("SYNTHETIC",), "GOLD": ("GOLD",)}


def tokens(group_name: str) -> list[str]:
    """The meaningful parts of a group's own name, without the broker prefix, currency and book."""
    parts = group_name.split(BACKSLASH)
    folders = {p.upper() for p in parts[:-1]}
    out = []
    for t in re.split(r"[-_\s&+.]+", parts[-1].upper()):
        if not t or t in CURRENCIES or t in ("A", "B") or re.fullmatch(r"\d+A\d+B", t) or t in folders or t.isdigit():
            continue
        out.append(t)
    return out


@dataclass
class Choice:
    group: str
    kind: str
    book: str
    product: ProductTier | None
    leverage: LeverageOption | None
    why: str

    def line(self) -> str:
        kind = dict(GroupMapping.Kind.choices).get(self.kind, self.kind)
        book = dict(GroupMapping.Book.choices).get(self.book, self.book) or "-"
        lev = f"1:{self.leverage.value}" if self.leverage else "-"
        return f"{self.group} | {kind} | book {book} | product {self.product or '-'} | leverage {lev} | {self.why}"


def _learned() -> tuple[dict[str, Counter], dict[int, Counter]]:
    """From the groups already set up: which name part points to which product, and which leverage each product uses."""
    votes: dict[str, Counter] = defaultdict(Counter)
    lev: dict[int, Counter] = defaultdict(Counter)
    for m in GroupMapping.objects.filter(product__isnull=False).exclude(kind=GroupMapping.Kind.UNASSIGNED).select_related("group", "product", "default_leverage"):
        for t in set(tokens(m.group.name)):
            votes[t][m.product_id] += 1
        if m.default_leverage_id:
            lev[m.product_id][m.default_leverage_id] += 1
    return votes, lev


def choose(group_name: str, votes=None, lev=None) -> Choice:
    if votes is None or lev is None:
        votes, lev = _learned()
    kind, book = GroupMapping.suggest_kind(group_name), GroupMapping.suggest_book(group_name)
    if kind not in (GroupMapping.Kind.LIVE, GroupMapping.Kind.DEMO):
        return Choice(group_name, kind, book, None, None, "not a client group (coverage or test): no product")
    products = list(ProductTier.objects.filter(active=True))
    score: Counter = Counter()
    reasons: dict[int, str] = {}
    for t in tokens(group_name):
        learned = votes.get(t)
        if learned:
            top, n = learned.most_common(1)[0]
            if n >= 1 and (len(learned) == 1 or n > learned.most_common(2)[1][1]):
                score[top] += 2
                reasons.setdefault(top, f"'{t}' is used by your {n} set-up group(s) of this product")
        for p in products:
            name = p.name.upper()
            if t in name.split() or (len(t) >= 3 and name.startswith(t)) or any(full in name for full in SHORT_FORMS.get(t, ())):
                score[p.pk] += 1
                reasons.setdefault(p.pk, f"'{t}' matches the product name")
    if not score:
        return Choice(group_name, kind, book, None, None, "the name does not say which product: left for the Owner")
    ranked = score.most_common()
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return Choice(group_name, kind, book, None, None, "the name fits more than one product: left for the Owner")
    product = next(p for p in products if p.pk == ranked[0][0])
    leverage = None
    if lev.get(product.pk):
        leverage = LeverageOption.objects.filter(pk=lev[product.pk].most_common(1)[0][0]).first()
        lev_why = "leverage most used by this product's groups"
    elif product.max_leverage:
        leverage = LeverageOption.objects.filter(value=product.max_leverage, active=True, value__lte=MAX_LEVERAGE).first()
        lev_why = "the product's highest leverage" if leverage else "no leverage option matches the product's highest leverage"
    else:
        lev_why = "no leverage known for this product"
    return Choice(group_name, kind, book, product, leverage, f"{reasons[product.pk]}; {lev_why}")


def apply(choice: Choice, user=None) -> bool:
    """Save the choice on a group that is not set up yet. Never touches a set-up group, never opens a group for clients."""
    m = GroupMapping.objects.select_related("group").get(group__name=choice.group)
    if m.is_mapped:
        return False
    m.kind, m.book = choice.kind, m.book or choice.book          # a book already chosen is kept
    if choice.product:
        m.product = choice.product
    if choice.leverage:
        m.default_leverage = choice.leverage
    m.open_for_new_accounts = False
    m.notes = ("Set up automatically from the name: " + choice.why)[:255]
    m.updated_by = user
    m.save()
    return True


def auto_map_new(names) -> list[Choice]:
    """Used by the daily check for groups it has just found."""
    votes, lev = _learned()
    out = []
    for name in names:
        c = choose(name, votes, lev)
        apply(c)
        out.append(c)
    return out


def _leverage_option(value):
    return LeverageOption.objects.filter(value=value, active=True, value__lte=MAX_LEVERAGE).first() if value else None


class Members:
    """What MT5 says about the groups: their accounts and their symbols. One connection, read only."""

    def __init__(self, svc):
        from collections import defaultdict as dd
        self.svc = svc
        self.accounts = dd(list)
        for u in svc.users_in_group("*"):
            self.accounts[u.group].append(u)
        self._symbols: dict[str, set] = {}

    def symbols(self, group_name: str) -> set:
        if group_name not in self._symbols:
            from datetime import timedelta
            from django.utils import timezone
            g = MT5Group.objects.filter(name=group_name).first()
            if g and g.symbols and g.symbols_at and timezone.now() - g.symbols_at < timedelta(hours=6):
                names = g.symbols
            else:
                try:
                    names = list(self.svc.symbol_names(group_name))
                except Exception:
                    names = []
                if g is not None and names:
                    MT5Group.objects.filter(pk=g.pk).update(symbols=names, symbols_at=timezone.now())
            self._symbols[group_name] = set(names)
        return self._symbols[group_name]

    def product_profiles(self) -> dict[int, set]:
        """For each product: every symbol its set-up groups trade."""
        if not hasattr(self, "_profiles"):
            self._profiles = defaultdict(set)
            for m in GroupMapping.objects.filter(product__isnull=False, group__present_in_last_import=True).exclude(kind=GroupMapping.Kind.UNASSIGNED).select_related("group"):
                self._profiles[m.product_id] |= self.symbols(m.group.name)
        return self._profiles


def choose_with_members(group_name: str, members: "Members", votes=None, lev=None) -> Choice:
    """The name first; if it is not clear, the group's accounts, then its symbols."""
    from clients.models import TradingAccount
    if votes is None or lev is None:
        votes, lev = _learned()
    c = choose(group_name, votes, lev)
    if c.kind not in (GroupMapping.Kind.LIVE, GroupMapping.Kind.DEMO):
        return c
    accounts = members.accounts.get(group_name, [])
    common_lev = Counter(u.leverage for u in accounts if u.leverage).most_common(1)
    if c.product is None:
        products = {p.pk: p for p in ProductTier.objects.filter(active=True)}
        held = Counter(TradingAccount.objects.filter(login__in=[u.login for u in accounts], product__isnull=False)
                       .values_list("product_id", flat=True))
        if held:
            pid, n = held.most_common(1)[0]
            c.product, c.why = products.get(pid), f"{n} of its {len(accounts)} MT5 account(s) are on this product in the CRM"
        else:
            mine = members.symbols(group_name)
            best, best_score = None, 0.0
            for pid, theirs in members.product_profiles().items():
                if mine and theirs:
                    score = len(mine & theirs) / len(mine | theirs)
                    if score > best_score:
                        best, best_score = pid, score
            if best and best in products and best_score >= MIN_SIMILARITY:
                c.product = products[best]
                c.why = f"its {len(mine)} symbols are {best_score:.0%} alike the symbols of this product's groups"
            elif not mine:
                c.why = "MT5 gave no symbols for it yet: tried again at the next daily check"
                return c
            else:
                c.why = (f"trades only {len(mine)} symbol(s), too few to match a product" if len(mine) <= 5 else
                         f"its {len(mine)} symbols are only {best_score:.0%} alike any product's groups (30% needed)") + ": no product"
                return c
    if common_lev and _leverage_option(common_lev[0][0]):
        c.leverage = _leverage_option(common_lev[0][0])
        c.why += f"; leverage 1:{common_lev[0][0]} used by most of its accounts"
    elif c.leverage is None and c.product is not None:
        if lev.get(c.product.pk):
            c.leverage = LeverageOption.objects.filter(pk=lev[c.product.pk].most_common(1)[0][0]).first()
        elif c.product.max_leverage:
            c.leverage = _leverage_option(c.product.max_leverage)
    return c


def auto_map_all(svc=None, names=None) -> list[Choice]:
    """Set up every group that is not set up yet (or only `names`), reading MT5. Used by the daily check and the command."""
    from .manager_service import get_manager_service
    targets = names if names is not None else unmapped_present()
    if not targets:
        return []
    votes, lev = _learned()
    out = []

    def run(s):
        members = Members(s)
        for name in targets:
            c = choose_with_members(name, members, votes, lev)
            apply(c)
            out.append(c)
    if svc is not None:
        run(svc)
    else:
        with get_manager_service() as s:
            run(s)
    return out


def weak_matches() -> list[GroupMapping]:
    """Groups the automatic set-up gave a product on a symbol likeness under 30% (from before the 30% rule). Never an open group."""
    out = []
    for m in GroupMapping.objects.filter(notes__startswith="Set up automatically", product__isnull=False, open_for_new_accounts=False).select_related("group", "product"):
        found = re.search(r"are (\d+)% alike", m.notes)
        if found and int(found.group(1)) < MIN_SIMILARITY * 100:
            out.append(m)
    return out


def clear_weak(user=None) -> int:
    """Take the product (and leverage) back from the weak matches; they stay live/demo and closed."""
    n = 0
    for m in weak_matches():
        pct = re.search(r"are (\d+)% alike", m.notes).group(1)
        m.product, m.default_leverage = None, None
        m.notes = f"Product cleared: its symbols were only {pct}% alike (30% needed)."[:255]
        m.updated_by = user
        m.save(update_fields=["product", "default_leverage", "notes", "updated_by", "updated_at"])
        n += 1
    return n


def unmapped_present() -> list[str]:
    return list(GroupMapping.objects.filter(group__present_in_last_import=True).select_related("group")
                .exclude(product__isnull=False, kind__in=[GroupMapping.Kind.LIVE, GroupMapping.Kind.DEMO]).values_list("group__name", flat=True))


__all__ = ["tokens", "choose", "apply", "auto_map_new", "Choice", "MT5Group"]
