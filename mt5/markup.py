"""Spread markup per symbol family (forex, gold, indices ...) on an MT5 group.

MT5 keeps the markup ("spread difference") on each of the group's symbol settings, and each setting covers a path such as
Forex\\* or Metals\\*. A family's markup is therefore set on the settings whose symbols are all of that family. A setting
that covers several families which should get different markups cannot be split by the CRM: that is refused with the
setting's name, so it can be split in MT5 Administrator first. Nothing is guessed.
"""

from __future__ import annotations

import fnmatch

from .instruments import CATEGORIES, category

FAMILIES = [key for key, _ in CATEGORIES]
MAX_POINTS = 500


class MarkupError(Exception):
    pass


def clean(raw: dict) -> dict[str, int]:
    """{family: points} from a form: whole numbers 0 to 500; blank or missing families are 0."""
    out = {}
    for family in FAMILIES:
        text = str(raw.get(family, "") or "").strip()
        if not text:
            continue
        if not text.isdigit() or int(text) > MAX_POINTS:
            raise MarkupError(f"The markup for {dict(CATEGORIES)[family]} must be a whole number of points from 0 to {MAX_POINTS}.")
        if int(text):
            out[family] = int(text)
    return out


def covers(path: str, symbol_path: str) -> bool:
    """Does a group symbol setting (a path that may end in *) cover a symbol at this path? MT5 paths are not case sensitive."""
    return fnmatch.fnmatchcase(symbol_path.lower(), path.lower())


# words in a symbol setting's path that say which family it holds; checked before the symbol names, which are less reliable
# (a broker's coin or futures names are often not recognised). "Metals" alone is not enough: gold and silver often share it.
_PATH_WORDS = (
    ("crypto", ("crypto",)),
    ("forex", ("forex",)),
    ("indices", ("indic", "index")),
    ("energy", ("energ", "oil", "crude", "brent")),
    ("other", ("share", "stock", "equit")),
    ("gold", ("gold", "bullion")),
    ("silver", ("silver",)),
)


def families_by_name(path: str) -> set[str]:
    """The families a setting's path names: a path ending in Cryptocurrencies-m gives crypto. Empty when the name does not say."""
    words = path.lower().rstrip("*")
    return {family for family, keys in _PATH_WORDS if any(k in words for k in keys)}


def families_of_entries(entries: list[tuple[str, int]], symbol_paths: dict[str, str]) -> dict[str, set[str]]:
    """{setting path: the families it holds}. The path's name decides when it says (Forex, Crypto, Indices, Gold, Shares ...);
    otherwise the symbols it covers decide (a symbol counts for the first setting that covers it, as in MT5). A setting that
    covers no symbol holds no family."""
    by_symbols = {path: set() for path, _ in entries}
    for symbol, spath in symbol_paths.items():
        for path, _ in entries:
            if covers(path, spath):
                by_symbols[path].add(category(symbol))
                break
    out = {}
    for path, _ in entries:
        named = families_by_name(path)
        out[path] = named if (named and by_symbols[path]) else by_symbols[path]
    return out


def plan(entries: list[tuple[str, int]], symbol_paths: dict[str, str], markups: dict[str, int]) -> dict[str, int]:
    """{setting path: points} giving each family its markup. Raises MarkupError when one setting covers families that should
    get different markups. Settings that cover no known symbol are left as they are."""
    out, problems = {}, []
    for path, fams in families_of_entries(entries, symbol_paths).items():
        if not fams:
            continue
        wanted = {markups.get(f, 0) for f in fams}
        if len(wanted) > 1:
            names = ", ".join(dict(CATEGORIES)[f] for f in sorted(fams))
            problems.append(f"the symbol setting {path} holds {names}, which would need different markups")
            continue
        out[path] = wanted.pop()
    if problems:
        raise MarkupError("Cannot set these markups: " + "; ".join(problems) + ". Give those families the same markup, or split the "
                          "setting in MT5 Administrator first.")
    return out


def check_against_parent(markups: dict[str, int], parent_cap: dict[str, int], parent_code: str) -> None:
    """No family may have more markup than the IB above has for it."""
    over = [f"{dict(CATEGORIES)[f]} {markups[f]} (the IB above has {parent_cap.get(f, 0)})"
            for f in FAMILIES if markups.get(f, 0) > parent_cap.get(f, 0)]
    if over:
        raise MarkupError(f"A sub-IB's markup cannot be higher than {parent_code}'s: " + ", ".join(over) + ".")
