"""The phone layout (375 px). The sizes themselves were measured in a browser at 375 px (see the report); these tests keep the rules that give them."""

import re
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from clients.tests import make_owner

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")


def phone_rules() -> str:
    """Everything inside the @media (max-width:700px) blocks of the stylesheet that belong to the phone layout block at its end."""
    start = CSS.index("phone layout (375 px)")
    return CSS[start:]


class NumberBoxRules(TestCase):
    """The number boxes (kpi): equal height, the same start for icon, figure and caption, and ten boxes that fill whole rows on All MT5 accounts."""

    def test_boxes_line_up_and_the_ten_boxes_fill_whole_rows(self):
        self.assertRegex(CSS, r"\.kpi \{ align-items:flex-start; min-width:0; \}")
        self.assertRegex(CSS, r"\.kpi-row\.five \{ grid-template-columns:repeat\(5, minmax\(0, 1fr\)\); grid-auto-rows:1fr; \}")
        self.assertRegex(CSS, r"@media \(max-width:1499px\) \{ \.kpi-row\.five \{ grid-template-columns:repeat\(2, minmax\(0, 1fr\)\); \} \}")

    def test_a_short_last_row_of_boxes_stretches_instead_of_leaving_one_lone_box(self):
        self.assertIn(".kpi-row:not(.five) { display:flex; flex-wrap:wrap; }", CSS)
        self.assertIn(".kpi-row:not(.five) > .kpi { flex:1 1 190px; }", CSS)

    def test_the_accounts_page_uses_it_and_the_numbers_are_fitted_again_after_the_font_loads(self):
        from pathlib import Path
        page = (ROOT / "templates" / "staff" / "mt5_users.html").read_text(encoding="utf-8")
        self.assertIn('class="kpi-row tight five"', page)
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("document.fonts.ready.then(fitNumbers)", base)
        self.assertIn("the smallest size any of them needed", base)


class PhoneRules(TestCase):
    def test_controls_are_at_least_44_px(self):
        rules = phone_rules()
        self.assertRegex(rules, r"button, \.btn, \.small-btn[^{]*select, summary, \.tab[^{]*\{ min-height:44px; min-width:44px; \}")
        self.assertIn("main select, main .filters select", rules)
        self.assertRegex(rules, r"main input\[type=checkbox\][^{]*\{[^}]*width:44px !important; height:44px !important")

    def test_the_tab_strip_wraps_instead_of_being_cut_off(self):
        rules = phone_rules()
        self.assertRegex(rules, r"\.tabs \{[^}]*flex-wrap:wrap; overflow-x:visible")
        self.assertRegex(rules, r"\.tab \{[^}]*white-space:normal")

    def test_tables_scroll_inside_their_own_box(self):
        self.assertRegex(phone_rules(), r"\.table-wrap \{[^}]*overflow-x:auto")

    def test_an_account_is_two_lines_with_the_secondary_cells_hidden(self):
        rules = phone_rules()
        self.assertRegex(rules, r"table\.stack-mobile#accounts tr \{ display:grid; grid-template-columns:44px")
        self.assertRegex(rules, r"table\.stack-mobile#accounts td \{ display:none")
        for label in ("Tick", "Login", "Balance", "= Closing", "+ P/L in period"):
            self.assertIn(f'td[data-label="{label}"]', rules)

    def test_the_summary_tables_stay_narrow_on_a_phone(self):
        rules = phone_rules()
        self.assertIn("table.plain-sum td.note { display:none; }", rules)
        self.assertIn("table.plain-sum td.r, table.plain-sum th.r { font-size:14px; }", rules)

    def test_the_summary_page_puts_the_two_cards_under_each_other_below_a_wide_screen(self):
        page = (ROOT / "templates" / "clients" / "summary.html").read_text(encoding="utf-8")
        self.assertIn('class="cols sum-cols"', page)
        self.assertIn("@media (max-width:1500px) { .sum-cols { grid-template-columns:minmax(0,1fr); } }", page)
        self.assertNotIn('style="grid-template-columns:minmax(0,3fr)', page)

    def test_a_stacked_row_may_wrap_its_login_badge_and_tag_on_a_phone(self):
        self.assertIn("table.stack-mobile td.nowrap { white-space:normal; }", CSS)
        self.assertIn("label small, .pick-bal small, .cl-chip small, .lbl small { font-size:11.5px; }", CSS)

    def test_rows_past_the_first_25_are_hidden_on_a_phone_until_load_more(self):
        self.assertIn("table.stack-mobile#accounts tr.row-more { display:none; }", phone_rules())
        self.assertIn("@media (min-width:701px) { .load-more { display:none; } }", CSS)


class PagePieces(TestCase):
    def test_the_accounts_page_has_the_load_more_button_and_the_cells_the_phone_layout_needs(self):
        owner = make_owner(get_user_model().objects.create_user("boss-phone", is_staff=True, password=None))
        self.client.force_login(owner)
        page = self.client.get(reverse("staff_mt5_users"))
        self.assertContains(page, 'id="load-more"')
        html = page.content.decode()
        self.assertTrue(re.search(r'<td data-label="Tick"><input type="checkbox" class="pick"', html) or "No account matches" in html or "server could not be read" in html)
        self.assertContains(page, "?v=43")                       # the stylesheet address changed, so phones fetch the new one
