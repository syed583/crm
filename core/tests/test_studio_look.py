"""The Studio look (static/css/studio.css and static/js/studio.js): it is only drawing, so what matters is that the files are there,
both page shells load them, the first paint is not delayed, and the CSS has the seven parts and the switch that turns it all off."""

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse


class StudioLookTests(TestCase):
    def test_the_files_exist_and_have_all_seven_parts_and_the_off_switch(self):
        css = open(finders.find("css/studio.css"), encoding="utf-8").read()
        js = open(finders.find("js/studio.js"), encoding="utf-8").read()
        for part in ("PBR materials", "Soft shadows", "HDRI lighting", "Planar reflection", "Volumetric fog", "Particle system", "Colour grading"):
            self.assertIn(part, css)
        self.assertIn("-webkit-box-reflect", css)
        self.assertIn("html.studio", css)                                     # everything is under the class the switch adds and removes
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn("studioFx", js)                                         # the saved on/off choice
        self.assertNotIn("fetch(", js)                                        # it only draws: it sends nothing anywhere
        self.assertNotIn("XMLHttpRequest", js)

    def test_the_login_page_loads_them_and_sets_the_class_before_first_paint(self):
        page = self.client.get(reverse("login")).content.decode()
        self.assertIn("css/studio.css", page)
        self.assertIn("js/studio.js", page)
        self.assertLess(page.index("classList.add('studio')"), page.index("</head>"))      # no flash of the old look

    def test_the_support_desk_shell_loads_them_too(self):
        from django.template.loader import get_template
        src = open(get_template("desk/base.html").origin.name, encoding="utf-8").read()
        self.assertIn("css/studio.css", src)
        self.assertIn("js/studio.js", src)
