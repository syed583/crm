"""Auto-refresh: the pages carry the script, the pages with their own refresh keep out of it, and the rule for which rows change is exact."""

import json
import shutil
import subprocess
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner

SCRIPT = Path(__file__).resolve().parents[2] / "static" / "js" / "autorefresh.js"


def run_node(code: str):
    out = subprocess.run(["node", "-e", f"const L=require({json.dumps(str(SCRIPT))});console.log(JSON.stringify({code}))"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


class RowRule(TestCase):
    """Which table rows are replaced, added and removed when a new copy of the page arrives."""

    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed here")

    def test_only_the_rows_that_changed_are_replaced(self):
        old = [{"key": k, "html": f"<tr>{k}</tr>"} for k in "abcde"]
        new = [dict(r) for r in old]
        new[2]["html"] = "<tr>c changed</tr>"
        plan = run_node(f"L.planRows({json.dumps(old)},{json.dumps(new)})")
        self.assertEqual(plan, {"replace": [2], "add": [], "remove": [], "order": False})

    def test_a_new_row_is_added_and_a_gone_row_is_removed_and_nothing_else_moves(self):
        old = [{"key": k, "html": k} for k in "abc"]
        new = [{"key": "a", "html": "a"}, {"key": "c", "html": "c"}, {"key": "d", "html": "d"}]
        plan = run_node(f"L.planRows({json.dumps(old)},{json.dumps(new)})")
        self.assertEqual(plan, {"replace": [], "add": [2], "remove": ["b"], "order": False})

    def test_nothing_changed_means_nothing_is_touched(self):
        rows = [{"key": k, "html": k} for k in "abc"]
        self.assertEqual(run_node(f"L.planRows({json.dumps(rows)},{json.dumps(rows)})"), {"replace": [], "add": [], "remove": [], "order": False})

    def test_a_row_that_moved_is_noticed_so_the_table_is_drawn_again(self):
        old = [{"key": k, "html": k} for k in "abc"]
        new = [{"key": k, "html": k} for k in "bac"]
        self.assertTrue(run_node(f"L.planRows({json.dumps(old)},{json.dumps(new)})")["order"])

    def test_the_wait_grows_while_nothing_changes_stops_at_four_times_and_starts_again_when_something_does(self):
        self.assertEqual(run_node("[L.nextWait(30000,30000,false),L.nextWait(30000,45000,false),L.nextWait(30000,110000,false),L.nextWait(30000,120000,true)]"),
                         [45000, 67500, 120000, 30000])


class PagesCarryTheRefresh(TestCase):
    def setUp(self):
        U = get_user_model()
        self.boss = make_owner(U.objects.create_user("boss-live", is_staff=True, password=None))
        self.client.force_login(self.boss)

    def test_a_signed_in_page_loads_the_script_once_with_defer(self):
        page = self.client.get(reverse("staff_kyc_queue"))
        self.assertContains(page, "js/autorefresh.js", count=1)
        self.assertContains(page, "defer")
        self.assertNotContains(page, "data-live-off")

    def test_the_login_page_does_not_load_it(self):
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("login")), "autorefresh.js")

    def test_the_pages_that_refresh_themselves_or_hold_a_camera_keep_out(self):
        page = self.client.get(reverse("live_pnl"))
        self.assertContains(page, "data-live-off")

    def test_the_all_mt5_page_asks_for_a_slower_pace_than_the_rest(self):
        self.assertContains(self.client.get(reverse("staff_mt5_users")), 'data-live-every="60"')

    def test_the_other_pollers_stop_while_the_tab_is_hidden(self):
        root = Path(__file__).resolve().parents[2] / "templates"
        for name in ("base.html", "clients/_account_overview.html", "portal/live_pnl.html", "support/thread.html"):
            self.assertIn("document.hidden", (root / name).read_text(encoding="utf-8"), name)
        self.assertIn("document.hidden", (root.parent / "static" / "js" / "dashboard.js").read_text(encoding="utf-8"))      # the Dashboard polls from its own script
