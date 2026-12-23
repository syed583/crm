from django.test import TestCase, Client
from django.urls import path
from django.test.utils import override_settings


def boom(request):
    raise RuntimeError("test error")


urlpatterns = [path("boom/", boom)]


class ErrorPages(TestCase):
    def test_a_wrong_address_shows_the_branded_not_found_page_with_a_way_home(self):
        r = Client().get("/this-page-does-not-exist-123/")
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, "Page not found", status_code=404)
        self.assertContains(r, 'href="/"', status_code=404)
        self.assertContains(r, 'name="viewport"', status_code=404)

    @override_settings(ROOT_URLCONF="core.tests.test_error_pages")
    def test_a_crash_shows_the_branded_error_page_and_no_details(self):
        r = Client(raise_request_exception=False).get("/boom/")
        self.assertEqual(r.status_code, 500)
        self.assertContains(r, "Something went wrong", status_code=500)
        self.assertNotContains(r, "RuntimeError", status_code=500)
