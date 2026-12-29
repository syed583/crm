"""Read-only RameePay check: asks for the wallet balance and tells which way the answer is locked.

It sends nothing that changes money and prints no key, no agent code and no balance. Use it when "Test the connection" says the answer
cannot be read, to learn whether the access key is wrong or RameePay locks its answers in a different way than the CRM expects.
"""

import base64
import binascii
import hashlib
import json
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.core.management.base import BaseCommand

from clients import rameepay


def _keys(key: str) -> dict:
    out = {"key as text": key.encode(), "key sha256": hashlib.sha256(key.encode()).digest()}
    for name, fn in (("key as hex", bytes.fromhex), ("key as base64", base64.b64decode)):
        try:
            raw = fn(key)
            if len(raw) in (16, 24, 32):
                out[name] = raw
        except (ValueError, binascii.Error):
            pass
    return out


def _tries(raw: bytes):
    for iv_len in (12, 16):
        if len(raw) > iv_len + 16:
            yield f"iv {iv_len} + tag + data", raw[:iv_len], raw[iv_len + 16:], raw[iv_len:iv_len + 16]
            yield f"iv {iv_len} + data + tag", raw[:iv_len], raw[iv_len:-16], raw[-16:]


class Command(BaseCommand):
    help = "Read-only: ask RameePay for the balance and find how its answer is locked. Prints no secrets and no amounts."

    def handle(self, *args, **options):
        agent, key = rameepay._credentials()
        answer = rameepay._post_json(rameepay.BASE_URL + "/balance", {"agentCode": agent})
        self.stdout.write(f"answer fields: {sorted(answer.keys())}")
        for k, v in answer.items():
            if k != "data" and isinstance(v, (str, int, bool)) and len(str(v)) < 120:
                self.stdout.write(f"  {k}: {v}")
        data = answer.get("data")
        if not isinstance(data, str):
            self.stdout.write("no locked data in the answer: nothing to test")
            return
        data = data.strip()
        kind = "hex" if re.fullmatch(r"[0-9a-fA-F]+", data) else "base64" if re.fullmatch(r"[A-Za-z0-9+/=_-]+", data) else "other"
        self.stdout.write(f"locked data: {len(data)} characters, looks like {kind}")
        raws = {}
        if kind == "hex":
            raws["hex"] = bytes.fromhex(data) if len(data) % 2 == 0 else b""
        else:
            for name, fn in (("base64", base64.b64decode), ("base64 url", base64.urlsafe_b64decode)):
                try:
                    raws[name] = fn(data + "=" * (-len(data) % 4))
                except (ValueError, binascii.Error):
                    pass
        found = []
        for rname, raw in raws.items():
            self.stdout.write(f"  {rname}: {len(raw)} bytes")
            for kname, kbytes in _keys(key).items():
                for tname, iv, ct, tag in _tries(raw):
                    try:
                        plain = AESGCM(kbytes).decrypt(iv, ct + tag, None)
                        json.loads(plain)
                        found.append(f"{rname} | {kname} | {tname}")
                    except Exception:
                        pass
        if found:
            self.stdout.write("WORKS WITH: " + "; ".join(found))
        else:
            self.stdout.write("NOTHING OPENS THE ANSWER: the access key (or agent code) is not the pair RameePay uses. Copy both again from the seller portal.")
