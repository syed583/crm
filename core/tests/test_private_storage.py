"""Private uploads are encrypted on disk and readable only through the CRM."""

import tempfile
from io import StringIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from clients.models import Client, KYCDocument
from clients.tests import make_owner
from core.private_storage import MAGIC, lock

PHOTO = b"\xff\xd8\xffPASSPORT-NUMBER-X1234567"


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), CRM_OCR_ENABLED=False)
class EncryptedUploadTests(TestCase):
    def setUp(self):
        u = get_user_model().objects.create_user("amy", password="p" * 12, email="a@x.io")
        self.amy = Client.objects.create(user=u, country="AE")
        self.doc = KYCDocument.objects.create(client=self.amy, doc_type="passport", file=SimpleUploadedFile("p.jpg", PHOTO, content_type="image/jpeg"))

    def test_the_file_on_disk_is_encrypted_and_the_crm_reads_it_back(self):
        on_disk = Path(self.doc.file.path).read_bytes()
        self.assertTrue(on_disk.startswith(MAGIC))
        self.assertNotIn(b"PASSPORT-NUMBER", on_disk)
        with self.doc.file.open("rb") as f:
            self.assertEqual(f.read(), PHOTO)
        staff = make_owner(get_user_model().objects.create_user("boss", password="p" * 12, is_staff=True))
        self.client.force_login(staff)
        r = self.client.get(reverse("staff_document", args=[self.doc.pk]))
        self.assertEqual(b"".join(r.streaming_content), PHOTO)

    def test_old_plain_files_still_open_and_the_command_locks_them(self):
        path = Path(self.doc.file.path)
        path.write_bytes(PHOTO)                                            # as written before encryption
        with self.doc.file.open("rb") as f:
            self.assertEqual(f.read(), PHOTO)
        out = StringIO()
        call_command("encrypt_uploads", stdout=out)
        self.assertIn("1 file(s) would be locked", out.getvalue())
        self.assertEqual(path.read_bytes(), PHOTO)                         # nothing changed without --apply
        call_command("encrypt_uploads", "--apply", stdout=StringIO())
        self.assertTrue(path.read_bytes().startswith(MAGIC))
        with self.doc.file.open("rb") as f:
            self.assertEqual(f.read(), PHOTO)
        out = StringIO()
        call_command("encrypt_uploads", "--apply", stdout=out)
        self.assertIn("0 file(s) locked now; 1 already locked", out.getvalue())
        self.assertNotEqual(lock(PHOTO), lock(PHOTO))                      # a fresh random part each time
