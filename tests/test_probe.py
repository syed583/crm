"""Offline tests for the step-1 probe. Run with: python -m unittest -v

A fake MT5Manager module stands in for the real SDK so the success path,
connection failure and missing-config path can all be checked without a
server or credentials.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from mt5_probe.config import ProbeConfig, load_config, missing_variables
from mt5_probe.probe import ProbeError, run_probe
from mt5_probe.report import write_outputs
from mt5_probe.sdk import SdkInfo


# Real MT5 group names contain backslashes, e.g. real\gold. Raw strings keep them literal.
GOLD = r"real\gold"
DEMO = r"demo\standard"
EUR = r"real\eur"


class FakeGroup(SimpleNamespace):
    pass


class FakeManagerAPI:
    """Mimics the shape of MT5Manager.ManagerAPI for the methods the probe uses."""

    connect_ok = True
    calls: list[str] = []

    def __init__(self) -> None:
        type(self).calls = []

    def Connect(self, server, login, password, pump_mode, timeout):
        self.calls.append("Connect")
        return self.connect_ok

    def Disconnect(self):
        self.calls.append("Disconnect")
        return True

    def TimeServer(self):
        return 1764950400

    def NetworkServer(self):
        return "demo-server"

    def GroupRequestArray(self, mask):
        self.calls.append("GroupRequestArray")
        return [
            FakeGroup(Group=GOLD, Currency="USD", Company="Acme", DemoLeverage=100,
                      MarginCall=100.0, MarginStopOut=50.0, PermissionsFlags=2),
            FakeGroup(Group=DEMO, Currency="USD", Company="Acme", DemoLeverage=500,
                      MarginCall=100.0, MarginStopOut=50.0, PermissionsFlags=2),
            FakeGroup(Group=EUR, Currency="EUR", Company="Acme", DemoLeverage=100,
                      MarginCall=100.0, MarginStopOut=50.0, PermissionsFlags=2),
        ]

    def UserRequestByGroup(self, group):
        logins = {GOLD: [1001, 1002, 1003], DEMO: [5001], EUR: []}[group]
        if not logins:
            return False  # the real SDK answers False + "Not found" for an empty group
        return [SimpleNamespace(Login=l, Name="Private Person", EMail="x@y", Balance=100.0) for l in logins]

    def UserAccountRequestByLogins(self, logins):
        return [SimpleNamespace(Login=l, Balance=100.0, Credit=0.0, Equity=110.0, Margin=0.0) for l in logins]

    def PositionRequestByGroup(self, group):
        if group == GOLD:
            return [SimpleNamespace(Login=1001, Symbol="EURUSD", Volume=10000, Profit=5.0),
                    SimpleNamespace(Login=1001, Symbol="XAUUSD", Volume=1000, Profit=-2.0)]
        return False  # how the SDK reports "nothing / failed"


def fake_sdk(connect_ok: bool = True):
    cls = type("ManagerAPI", (FakeManagerAPI,), {"connect_ok": connect_ok})
    return SimpleNamespace(ManagerAPI=cls, LastError=lambda: (1, "MT_RET_AUTH_CLIENT_INVALID", "invalid login"))


CONFIG = ProbeConfig(server="example:443", login=1000, password="pw", max_accounts_per_group=2)


class ConfigTests(unittest.TestCase):
    def test_missing_variables_listed_by_name(self):
        self.assertEqual(
            missing_variables({}),
            ["MT5_MANAGER_SERVER", "MT5_MANAGER_LOGIN", "MT5_MANAGER_PASSWORD"],
        )

    def test_load_config_reports_missing_without_values(self):
        with self.assertRaises(ValueError) as ctx:
            load_config({"MT5_MANAGER_SERVER": "h:443", "MT5_MANAGER_PASSWORD": "secret-value"})
        self.assertIn("MT5_MANAGER_LOGIN", str(ctx.exception))
        self.assertNotIn("secret-value", str(ctx.exception))

    def test_repr_hides_password(self):
        self.assertNotIn("pw", repr(CONFIG).replace("ProbeConfig", ""))
        self.assertIn("<hidden>", repr(CONFIG))

    def test_host_and_port_replace_server(self):
        env = {"MT5_MANAGER_HOST": "mt5.example", "MT5_MANAGER_PORT": "8443",
               "MT5_MANAGER_LOGIN": "7", "MT5_MANAGER_PASSWORD": "x"}
        self.assertEqual(missing_variables(env), [])
        self.assertEqual(load_config(env).server, "mt5.example:8443")

    def test_port_defaults_to_443(self):
        env = {"MT5_MANAGER_SERVER": "mt5.example", "MT5_MANAGER_LOGIN": "7", "MT5_MANAGER_PASSWORD": "x"}
        self.assertEqual(load_config(env).server, "mt5.example:443")
        env["MT5_MANAGER_SERVER"] = "mt5.example:443"
        self.assertEqual(load_config(env).server, "mt5.example:443")

    def test_login_must_be_number(self):
        env = {"MT5_MANAGER_SERVER": "h:443", "MT5_MANAGER_LOGIN": "abc", "MT5_MANAGER_PASSWORD": "x"}
        with self.assertRaises(ValueError):
            load_config(env)


class ProbeTests(unittest.TestCase):
    def test_success_path_reads_groups_accounts_positions(self):
        sdk = fake_sdk()
        result = run_probe(CONFIG, sdk, log=lambda s: None)
        self.assertTrue(result.verified)
        self.assertEqual([g.name for g in result.groups], [GOLD, DEMO, EUR])
        gold = result.groups[0]
        self.assertEqual(gold.account_count, 3)
        self.assertEqual(gold.accounts_sampled, 2)  # capped by max_accounts_per_group
        self.assertEqual(gold.balance_total, 200.0)
        self.assertEqual(gold.open_positions, 2)
        self.assertEqual(gold.accounts_with_open_positions, 1)
        self.assertEqual(result.groups[2].account_count, 0)
        self.assertEqual(set(result.field_names), {"group", "user", "account", "position"})
        self.assertIn("Balance", result.field_names["account"])
        self.assertEqual(sdk.ManagerAPI.calls[0], "Connect")
        self.assertEqual(sdk.ManagerAPI.calls[-1], "Disconnect")

    def test_connect_failure_is_readable_and_exit_4(self):
        with self.assertRaises(ProbeError) as ctx:
            run_probe(CONFIG, fake_sdk(connect_ok=False), log=lambda s: None)
        self.assertEqual(ctx.exception.code, 4)
        self.assertIn("invalid login", str(ctx.exception))
        self.assertNotIn("pw", str(ctx.exception).split("MT5_MANAGER_PASSWORD")[0])


class ReportTests(unittest.TestCase):
    def _sdk_info(self):
        return SdkInfo(available=True, version="5.0.6180", location="x")

    def test_not_verified_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            j, m = write_outputs(Path(tmp), self._sdk_info(), None,
                                 "Missing environment variable(s): MT5_MANAGER_SERVER.",
                                 ["MT5_MANAGER_SERVER"], "2026-12-05T00:00:00Z")
            data = json.loads(j.read_text(encoding="utf-8"))
            self.assertFalse(data["verified"])
            self.assertEqual(data["groups"], [])
            self.assertEqual(data["missing_environment_variables"], ["MT5_MANAGER_SERVER"])
            md = m.read_text(encoding="utf-8")
            self.assertIn("NOT VERIFIED", md)
            self.assertIn("not yet been verified", md)

    def test_verified_outputs_contain_groups_and_no_personal_data(self):
        result = run_probe(CONFIG, fake_sdk(), log=lambda s: None)
        with tempfile.TemporaryDirectory() as tmp:
            j, m = write_outputs(Path(tmp), self._sdk_info(), result, None, [], "2026-12-05T00:00:00Z")
            text = j.read_text(encoding="utf-8") + m.read_text(encoding="utf-8")
            data = json.loads(j.read_text(encoding="utf-8"))
            self.assertTrue(data["verified"])
            self.assertEqual(data["group_count"], 3)
            self.assertEqual(data["total_accounts"], 4)
            self.assertEqual(data["groups"][0]["name"], GOLD)  # backslash survives the JSON round trip
            self.assertNotIn("Private Person", text)
            self.assertNotIn("x@y", text)
            self.assertNotIn("example:443", text)  # server address not recorded
            self.assertIn("VERIFIED", m.read_text(encoding="utf-8"))
            self.assertIn(EUR, m.read_text(encoding="utf-8"))  # flagged as non-USD


if __name__ == "__main__":
    unittest.main()
