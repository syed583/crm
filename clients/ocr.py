"""Reading identity documents on this computer.

The text is read by the OCR engine built into Windows, so a client's document never leaves the server.
The result only helps the reviewer: it compares what is printed with what the client typed. A person still
decides whether to approve.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unicodedata
from datetime import date

from django.conf import settings
from django.utils import timezone

TIMEOUT_SECONDS = 45


class OCRUnavailable(Exception):
    pass


# Single quotes only: the whole script is passed to PowerShell as one argument.
# The file to read comes through an environment variable, never inside the script text.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$asOperation = ($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asAction = ($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
function Get-Result($operation, $type) { $task = $asOperation.MakeGenericMethod($type).Invoke($null, @($operation)); $task.Wait(); $task.Result }
$file = Get-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:CRM_OCR_FILE)) ([Windows.Storage.StorageFile])
if ($env:CRM_OCR_FILE.ToLower().EndsWith('.pdf')) {
  $pdf = Get-Result ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
  $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
  $options = New-Object Windows.Data.Pdf.PdfPageRenderOptions
  $options.DestinationWidth = 1800
  $task = $asAction.Invoke($null, @($pdf.GetPage(0).RenderToStreamAsync($stream, $options))); $task.Wait()
} else {
  $stream = Get-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
}
$decoder = Get-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$width = [double]$decoder.PixelWidth; $height = [double]$decoder.PixelHeight
$longest = [Math]::Max($width, $height)
$scale = 1.0
if ($longest -ne 2400) { $scale = 2400 / $longest }
$transform = New-Object Windows.Graphics.Imaging.BitmapTransform
$transform.ScaledWidth = [uint32]($width * $scale); $transform.ScaledHeight = [uint32]($height * $scale)
$transform.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
$bitmap = Get-Result ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $transform, [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation, [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($engine -eq $null) { throw 'No OCR language is installed' }
$result = Get-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
ConvertTo-Json -Compress -InputObject @{ lines = @($result.Lines | ForEach-Object { $_.Text }) }
"""


def read_lines(path: str) -> list[str]:
    """Text lines printed in the image or first PDF page at `path`."""
    if sys.platform != "win32":
        raise OCRUnavailable("Text scanning needs a Windows server.")
    env = {**os.environ, "CRM_OCR_FILE": str(path)}
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT], env=env, capture_output=True,
                              timeout=TIMEOUT_SECONDS, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OCRUnavailable(f"The scanner did not answer: {type(exc).__name__}") from exc
    if done.returncode != 0:
        raise OCRUnavailable("The file could not be read as an image or PDF.")
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace").strip() or "{}")
    except json.JSONDecodeError as exc:
        raise OCRUnavailable("The scanner returned an unreadable answer.") from exc
    lines = data.get("lines") or []
    return [lines] if isinstance(lines, str) else [str(x) for x in lines]


# ------------------------------------------------------------------ understanding the text

MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), start=1)}
_DIGITS = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6"})


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).upper()


def find_dates(text: str) -> list[date]:
    out, upper = [], _plain(text)
    patterns = [(r"\b(\d{1,2})[ ./\-]+(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*[ ./\-]+(\d{4})\b", "dMy"),
                (r"\b(\d{4})[./\-](\d{1,2})[./\-](\d{1,2})\b", "ymd"),
                (r"\b(\d{1,2})[./\- ](\d{1,2})[./\- ](\d{4})\b", "dmy")]
    for pattern, order in patterns:
        for m in re.finditer(pattern, upper):
            a, b, c = m.groups()
            try:
                if order == "dMy":
                    out.append(date(int(c), MONTHS[b], int(a)))
                elif order == "ymd":
                    out.append(date(int(a), int(b), int(c)))
                else:
                    out.append(date(int(c), int(b), int(a)))
            except ValueError:
                continue
    return out


def check_digit(field: str) -> int:
    total = 0
    for i, ch in enumerate(field):
        value = int(ch) if ch.isdigit() else (0 if ch == "<" else ord(ch) - 55)
        total += value * (7, 3, 1)[i % 3]
    return total % 10


def _mrz_date(raw: str, *, birth: bool) -> date | None:
    try:
        yy, mm, dd = int(raw[:2]), int(raw[2:4]), int(raw[4:6])
        century = 1900 if birth and yy > date.today().year % 100 else 2000
        return date(century + yy, mm, dd)
    except ValueError:
        return None


def parse_mrz(lines: list[str]) -> dict:
    """The two or three machine-readable lines at the bottom of passports and many ID cards."""
    cleaned = [re.sub(r"\s+", "", _plain(x)).replace("«", "<<") for x in lines]
    out: dict = {}
    d = r"[0-9OQDILZSBG]"
    for i, line in enumerate(cleaned):
        # passport: number(9) check nationality(3) birth(6) check sex expiry(6) check
        m = re.match(rf"^([A-Z0-9<]{{9}})({d})([A-Z<]{{3}})({d}{{6}})({d})([MFX<])({d}{{6}})({d})", line)
        if m:
            number, nc, nationality, born, bc, _sex, expiry, ec = m.groups()
        else:
            # ID card second line: birth(6) check sex expiry(6) check nationality
            m = re.match(rf"^({d}{{6}})({d})([MFX<])({d}{{6}})({d})([A-Z<]{{3}})", line)
            if not m or i == 0:
                continue
            born, bc, _sex, expiry, ec, nationality = m.groups()
            first = re.match(rf"^[IAC][A-Z<]{{4}}([A-Z0-9<]{{9}})({d})", cleaned[i - 1])
            number, nc = (first.groups() if first else ("", ""))
        born, expiry, bc, ec = born.translate(_DIGITS), expiry.translate(_DIGITS), bc.translate(_DIGITS), ec.translate(_DIGITS)
        checks = [str(check_digit(born)) == bc, str(check_digit(expiry)) == ec]
        if number:
            checks.append(str(check_digit(number)) == nc.translate(_DIGITS))
        out = {"document_number": number.replace("<", ""), "nationality": nationality.replace("<", ""),
               "birth": _mrz_date(born, birth=True), "expiry": _mrz_date(expiry, birth=False), "checks_ok": all(checks)}
        break
    return out


def _expiry_from_labels(lines: list[str]) -> date | None:
    for i, line in enumerate(lines):
        if re.search(r"EXPIR|VALID (UNTIL|TILL|TO)|DATE OF EXP", _plain(line)):
            found = find_dates(line) or (find_dates(lines[i + 1]) if i + 1 < len(lines) else [])
            if found:
                return max(found)
    return None


def analyse(lines: list[str], *, first_name: str, last_name: str, date_of_birth: date | None) -> dict:
    text = "\n".join(lines)
    words = set(re.findall(r"[A-Z]{2,}", _plain(text).replace("<", " ")))
    wanted = [w for part in (first_name, last_name) for w in re.findall(r"[A-Z]{2,}", _plain(part))]
    hits = sum(1 for w in wanted if w in words)
    mrz = parse_mrz(lines)
    dates = find_dates(text) + [d for d in (mrz.get("birth"),) if d]
    expiry = mrz.get("expiry") if mrz.get("checks_ok") else None
    expiry = expiry or _expiry_from_labels(lines) or mrz.get("expiry")
    number = mrz.get("document_number", "")
    if not number:
        m = re.search(r"(?:PASSPORT|LICEN[CS]E|CARD|ID|DOCUMENT)\s*(?:NO|NUMBER|#)\.?\s*[:\-]?\s*([A-Z0-9\-]{5,20})", _plain(text))
        number = m.group(1) if m else ""
    return {
        "readable": len(re.findall(r"[A-Z0-9]", _plain(text))) >= 20,
        "name_match": "yes" if wanted and hits == len(wanted) else ("partly" if hits else "no"),
        "dob_match": None if date_of_birth is None or not dates else date_of_birth in dates,
        "expiry": expiry.isoformat() if expiry else "",
        "expired": bool(expiry and expiry < timezone.localdate()),
        "document_number": number[:30],
        "nationality": mrz.get("nationality", ""),
        "mrz": bool(mrz),
        "mrz_checks_ok": mrz.get("checks_ok") if mrz else None,
    }


def _read_private(fieldfile) -> list[str]:
    """The stored file is encrypted, and the Windows scanner needs a plain file. Unlock it for a few seconds inside the
    same private upload folder (never a temp folder elsewhere), scan, and delete it again whatever happens."""
    import secrets
    from pathlib import Path
    with fieldfile.open("rb") as f:
        data = f.read()
    suffix = Path(fieldfile.name).suffix.lower()[:5] or ".bin"
    folder = Path(settings.MEDIA_ROOT) / "kyc" / ".scan"
    folder.mkdir(parents=True, exist_ok=True)
    plain = folder / (secrets.token_hex(16) + suffix)
    try:
        plain.write_bytes(data)
        del data
        return read_lines(str(plain))
    finally:
        plain.unlink(missing_ok=True)


def scan_document(doc) -> dict:
    """Read an uploaded document and store what was found. Never raises: a failed scan must not lose an upload."""
    from .kyc import FACE_TYPES
    if not getattr(settings, "CRM_OCR_ENABLED", True) or doc.doc_type in FACE_TYPES:
        return {}
    client = doc.client
    try:
        lines = _read_private(doc.file)
        data = analyse(lines, first_name=client.user.first_name, last_name=client.user.last_name, date_of_birth=client.date_of_birth)
    except OCRUnavailable as exc:
        lines, data = [], {"error": str(exc)}
    except Exception as exc:  # pragma: no cover - an unexpected file must not break the upload
        lines, data = [], {"error": f"The scan failed ({type(exc).__name__})."}
    doc.set_scan(data, "\n".join(lines)[:5000])          # kept encrypted in the database: it holds passport numbers
    doc.ocr_at = timezone.now()
    fields = ["ocr_data", "ocr_text", "ocr_at"]
    if data.get("expiry") and not doc.expires_on and doc.doc_type not in (doc.Type.PROOF_OF_ADDRESS, doc.Type.BANK_STATEMENT):
        doc.expires_on = date.fromisoformat(data["expiry"])
        fields.append("expires_on")
    doc.save(update_fields=fields)
    return data
