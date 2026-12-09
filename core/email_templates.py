"""Editable email templates: read from the old CRM's JSON files, shown and edited by the Owner, filled in and sent by the CRM.

Rendering follows the old system: {{name}} places are replaced (a missing value becomes empty), the pasted-from-web
clutter is tidied, and the mail is wrapped in a 600 px column. Values are escaped, so a client's name cannot inject HTML.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .models import EmailTemplate

VARIABLE = re.compile(r"{{\s*(\w+)\s*}}")

_CLEANUP = [
    (r'class="[^"]*"', ""), (r'className="[^"]*"', ""), (r'data-[^=\s]*="[^"]*"', ""), (r'loading="[^"]*"', ""), (r'decoding="[^"]*"', ""),
    (r'srcSet="[^"]*"', ""), (r"<!--StartFragment-->|<!--EndFragment-->", ""), (r'<span data-olk-copy-source="[^"]*"[^>]*>', "<span>"),
    (r"filter: brightness\([^)]*\) invert", ""), (r"transform: [^;]*;", ""), (r"transition: [^;]*;", ""), (r"hover:[^;]*;", ""),
    (r'_next/image\?url=[^"]*"', '"'), (r'style="color:transparent"', ""), (r"\s+", " "), (r">\s+<", "><"),
]


def clean_html(body: str) -> str:
    """The same tidy-up the old CRM did before sending (the stored text is never changed)."""
    for pattern, replacement in _CLEANUP:
        body = re.sub(pattern, replacement, body)
    base = (getattr(settings, "PUBLIC_URL", "") or "").rstrip("/")
    body = body.replace('src="/assets/', f'src="{base}/assets/').strip()
    return f'<div style="max-width: 600px; margin: 0 auto; font-family: Arial, sans-serif; background: white;">{body}</div>'


def variables_in(template: EmailTemplate) -> list[str]:
    return sorted(set(VARIABLE.findall(template.subject + " " + template.body)))


def fill(text: str, values: dict, *, escape: bool) -> str:
    def pick(match):
        value = values.get(match.group(1))
        value = "" if value is None else str(value)
        return html.escape(value) if escape else value
    return VARIABLE.sub(pick, text)


def render_template(template: EmailTemplate, values: dict | None = None) -> tuple[str, str]:
    values = values or {}
    return fill(template.subject, values, escape=False).replace("\n", " ").strip(), fill(clean_html(template.body), values, escape=True)


def render(kind: str, values: dict | None = None) -> tuple[str, str]:
    """(subject, html) for the active template of this type."""
    template = EmailTemplate.objects.filter(type=kind, is_active=True).first()
    if template is None:
        raise LookupError(f"Email template '{kind}' not found")
    return render_template(template, values)


MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_BYTES = 5_000_000


def send(kind: str, to: str, values: dict | None = None, *, client=None, actor=None, attachments=(), connection=None) -> None:
    """Send a template by email. Nothing in the CRM calls this by itself yet.

    attachments: a list of (file name, content as bytes, mime type). Only content handed over here is attached: never a
    path or a web address taken from a value. client: if given, "email sent" is added to that client's activity.
    connection: reuse one mail connection when sending many."""
    import os
    from clients.models import log
    if len(attachments) > MAX_ATTACHMENTS:
        raise ValueError("Too many attachments.")
    subject, body = render(kind, values)
    message = EmailMultiAlternatives(subject, html.unescape(re.sub(r"<[^>]+>", " ", body)), None, [to], connection=connection)
    message.attach_alternative(body, "text/html")
    for filename, content, mimetype in attachments:
        if len(content) > MAX_ATTACHMENT_BYTES:
            raise ValueError("An attachment is too big (5 MB at most).")
        message.attach(os.path.basename(str(filename))[:120] or "file", content, mimetype or "application/octet-stream")
    message.send()
    if client is not None:
        log("email_sent", actor=actor, client=client, detail=f"{kind}: {subject}"[:255])


# ---- reading the old CRM's JSON files ------------------------------------------------------------------------------

def _plain(value):
    """A MongoDB export wraps values, for example {"$oid": "..."}: take the inside."""
    if isinstance(value, dict) and len(value) == 1 and next(iter(value)).startswith("$"):
        return next(iter(value.values()))
    return value


def _first(doc: dict, names: tuple):
    for n in names:
        if n in doc and _plain(doc[n]) not in (None, ""):
            return _plain(doc[n])
    return None


def _documents(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("templates", "data", "items", "emailTemplates", "docs"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return []


def read_files(path) -> tuple[list[dict], list[str]]:
    """Every template in a JSON file or in all the .json files of a folder. Returns (templates, problems)."""
    path = Path(path)
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    found, problems = [], []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8-sig")
        except OSError as exc:
            problems.append(f"{f.name}: cannot be read ({type(exc).__name__})")
            continue
        got, bad = read_text(f.name, text)
        found += got
        problems += bad
    return found, problems


def read_text(filename: str, text: str) -> tuple[list[dict], list[str]]:
    """The templates in the text of one JSON file, and what could not be mapped."""
    found, problems = [], []
    try:
        docs = _documents(json.loads(text))
    except ValueError:
        return [], [f"{filename}: not valid JSON"]
    for i, doc in enumerate(docs, 1):
        label = f"{filename} #{i}"
        if not isinstance(doc, dict):
            problems.append(f"{label}: not a template object")
            continue
        kind = _first(doc, ("type", "key", "slug", "templateType", "code", "event"))
        subject = _first(doc, ("subject", "emailSubject", "title"))
        body = _first(doc, ("body", "html", "content", "template", "message"))
        name = _first(doc, ("name", "displayName", "label", "title")) or kind
        if not kind or not subject or not body:
            problems.append(f"{label}: missing {', '.join(n for n, v in (('type', kind), ('subject', subject), ('body', body)) if not v)}")
            continue
        active = _first(doc, ("isActive", "active", "enabled"))
        found.append({"type": str(kind)[:80], "name": str(name)[:160], "subject": str(subject)[:255], "body": str(body), "is_active": active is not False and active != "false", "file": filename})
    return found, problems


def import_templates(path=None, *, dry_run: bool = False, texts: list | None = None) -> dict:
    """Add the templates, keeping each name, subject and text exactly as written. A template with the same type is updated.
    `texts` is a list of (filename, text) for files that were uploaded instead of read from disk."""
    found, problems = [], []
    if path is not None:
        found, problems = read_files(path)
    for filename, text in texts or []:
        got, bad = read_text(filename, text)
        found += got
        problems += bad
    added, updated = [], []
    seen = set()
    for t in found:
        if t["type"] in seen:
            problems.append(f"{t['file']}: type '{t['type']}' appears twice, the first one was kept")
            continue
        seen.add(t["type"])
        existing = EmailTemplate.objects.filter(type=t["type"]).first()
        (updated if existing else added).append(t["type"])
        if not dry_run:
            EmailTemplate.objects.update_or_create(type=t["type"], defaults={"name": t["name"], "subject": t["subject"], "body": t["body"], "is_active": t["is_active"], "source": "old CRM"})
    return {"added": added, "updated": updated, "problems": problems}
