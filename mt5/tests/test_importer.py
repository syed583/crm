from django.test import TestCase

from mt5.importer import ImportError_, import_groups, load_verified_json
from mt5.models import GroupMapping, ImportRun, MT5Group

BS = chr(92)
SAMPLE = {
    "verified": True,
    "total_accounts": 4,
    "groups": [
        {"name": f"real{BS}B{BS}Std{BS}STG-A", "currency": "USD", "account_count": 3, "open_positions": 1},
        {"name": f"demo{BS}standard", "currency": "USD", "account_count": 1, "open_positions": 0},
        {"name": f"coverage{BS}lp1", "currency": "USD", "account_count": 0, "open_positions": 0},
        {"name": f"real{BS}MX{BS}MX-RAW-USD-10A90B", "currency": "CNT", "account_count": 0, "open_positions": 0},
    ],
}


class ImporterTests(TestCase):
    def test_import_creates_groups_with_suggested_mapping(self):
        run = import_groups(SAMPLE, "json")
        self.assertTrue(run.ok)
        self.assertEqual(run.group_count, 4)
        self.assertEqual(run.new_groups, 4)
        self.assertEqual(run.account_count, 4)
        m = {g.name: g.mapping for g in MT5Group.objects.select_related("mapping")}
        self.assertEqual(m[SAMPLE["groups"][0]["name"]].kind, GroupMapping.Kind.LIVE)
        self.assertEqual(m[SAMPLE["groups"][0]["name"]].book, GroupMapping.Book.A)
        self.assertEqual(m[SAMPLE["groups"][1]["name"]].kind, GroupMapping.Kind.DEMO)
        self.assertEqual(m[SAMPLE["groups"][2]["name"]].kind, GroupMapping.Kind.COVERAGE)
        self.assertEqual(m[SAMPLE["groups"][3]["name"]].book, GroupMapping.Book.MIXED)
        self.assertFalse(any(x.is_mapped for x in m.values()))  # no product yet

    def test_reimport_keeps_mapping_and_flags_missing_groups(self):
        import_groups(SAMPLE, "json")
        g = MT5Group.objects.get(name=SAMPLE["groups"][0]["name"])
        g.mapping.notes = "keep me"
        g.mapping.save()
        smaller = {"verified": True, "total_accounts": 9, "groups": [dict(SAMPLE["groups"][0], account_count=9)]}
        run = import_groups(smaller, "live")
        self.assertEqual(run.new_groups, 0)
        g.refresh_from_db()
        self.assertEqual(g.account_count, 9)
        self.assertEqual(g.mapping.notes, "keep me")
        self.assertEqual(MT5Group.objects.filter(present_in_last_import=False).count(), 3)
        self.assertEqual(ImportRun.objects.count(), 2)

    def test_unverified_json_is_refused(self):
        import json, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            p.write_text(json.dumps({"verified": False, "failure": "no creds", "groups": []}), encoding="utf-8")
            with self.assertRaises(ImportError_) as ctx:
                load_verified_json(p)
            self.assertIn("NOT verified", str(ctx.exception))
            with self.assertRaises(ImportError_):
                load_verified_json(Path(d) / "missing.json")
