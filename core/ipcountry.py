"""Which country an IP address belongs to, looked up on this server only (no address is sent anywhere).

The list is DB-IP's free "IP to Country Lite" database, core/data/dbip-country-lite-YYYY-MM.csv.gz, licensed CC BY 4.0
(https://db-ip.com, attribution "IP Geolocation by DB-IP"). To update it, put a newer file from
https://db-ip.com/db/download/ip-to-country-lite in core/data/ and delete the old one: the newest file is used.

It is loaded once per server process, the first time a country is asked for (a few seconds), into compact arrays.
"""

from __future__ import annotations

import bisect
import gzip
import ipaddress
import threading
from array import array
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
_lock = threading.Lock()
_tables = None          # (v4 starts, v4 codes, v6 starts, v6 codes, code list)


def _newest_file() -> Path | None:
    files = sorted(DATA_DIR.glob("dbip-country-lite-*.csv.gz"))
    return files[-1] if files else None


def _load():
    global _tables
    with _lock:
        if _tables is not None:
            return _tables
        path = _newest_file()
        v4s, v4c, v6s, v6c = array("L"), array("H"), array("Q"), array("H")
        codes: list[str] = []
        index: dict[str, int] = {}
        if path is not None:
            with gzip.open(path, "rt", encoding="ascii") as fh:
                for line in fh:
                    start, _end, code = line.rstrip("\n").split(",")
                    i = index.get(code)
                    if i is None:
                        i = index[code] = len(codes)
                        codes.append(code)
                    if ":" in start:
                        high = int(ipaddress.IPv6Address(start)) >> 64      # the first 64 bits are enough to tell countries apart
                        if v6s and v6s[-1] == high:
                            continue
                        v6s.append(high); v6c.append(i)
                    else:
                        v4s.append(int(ipaddress.IPv4Address(start))); v4c.append(i)
        _tables = (v4s, v4c, v6s, v6c, codes)
        return _tables


def country_code(ip: str | None) -> str:
    """Two-letter country code of an IP address, "LAN" for a private or local address, or "" when unknown."""
    if not ip:
        return ""
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return ""
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
        return "LAN"
    v4s, v4c, v6s, v6c, codes = _load()
    if addr.version == 4:
        starts, found, key = v4s, v4c, int(addr)
    else:
        starts, found, key = v6s, v6c, int(addr) >> 64
    pos = bisect.bisect_right(starts, key) - 1
    if pos < 0:
        return ""
    code = codes[found[pos]]
    return "" if code == "ZZ" else code


def flag(code: str) -> str:
    """The flag emoji of a two-letter country code (phones and Mac show a flag; Windows shows the two letters)."""
    if len(code) != 2 or not code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in code.upper())


def code_of_country(name: str) -> str:
    """Two-letter code of a country name as stored on a client ("India" -> "IN"); a code is returned as it is."""
    from .countries import COUNTRIES
    value = (name or "").strip()
    if len(value) == 2:
        return value.upper()
    return {n.lower(): c for c, n, _ in COUNTRIES}.get(value.lower(), "")


def country_name(code: str) -> str:
    from .countries import COUNTRIES
    if code == "LAN":
        return "local network"
    names = {c: n for c, n, _ in COUNTRIES}
    return names.get(code, code)


def describe(ip: str | None) -> dict:
    """{"code", "flag", "name"} for showing next to an IP address."""
    code = country_code(ip)
    return {"code": code, "flag": flag(code) if code != "LAN" else "", "name": country_name(code) if code else ""}
