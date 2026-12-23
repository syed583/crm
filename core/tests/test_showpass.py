"""Login and sign-up pages: a Show / Hide button on every password box."""

import os
import shutil
import subprocess

from django.conf import settings
from django.test import TestCase
from django.urls import reverse


SCRIPT = "js/showpass.js"


class ShowPasswordTests(TestCase):
    def pages(self):
        yield "login", self.client.get(reverse("login"))
        yield "sign up", self.client.get(reverse("register"))
        yield "desk login", self.client.get(reverse("settlement_login"))

    def test_the_login_and_sign_up_pages_load_the_script_and_still_have_their_password_boxes(self):
        for name, r in self.pages():
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, SCRIPT, msg_prefix=name)
            self.assertContains(r, 'type="password"', msg_prefix=name)
            self.assertContains(r, "css/app.css?v=43", msg_prefix=name)

    def test_the_invitation_template_names_the_script(self):
        text = open(os.path.join(settings.BASE_DIR, "templates", "ib", "invite.html"), encoding="utf-8").read()
        self.assertIn("js/showpass.js", text)
        self.assertIn("{% load static %}", text)

    def test_the_script_is_valid_and_toggles_between_password_and_text(self):
        path = os.path.join(settings.BASE_DIR, "static", "js", "showpass.js")
        code = open(path, encoding="utf-8").read()
        for needle in ('btn.type = "button"', 'input.type = show ? "text" : "password"', '"Show"', '"Hide"', "pagehide"):
            self.assertIn(needle, code)
        node = shutil.which("node")
        if node:
            self.assertEqual(subprocess.run([node, "--check", path], capture_output=True, text=True).returncode, 0)
