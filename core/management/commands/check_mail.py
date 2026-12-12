"""Find out why mail is not leaving the CRM. Prints what is set, then really tries the mail server.

Without --to nothing is sent: it only connects and logs in to the mail server and says where it fails. With --to a single
test message is sent to that address. The password is never printed.

    manage.py check_mail
    manage.py check_mail --to someone@example.com
"""

from __future__ import annotations

import smtplib
import socket
import ssl

from django.conf import settings
from django.core.management.base import BaseCommand


def _mask_user(name: str) -> str:
    if not name:
        return "(none)"
    return name if name.lower() == "apikey" else name[:2] + "***"      # SendGrid's user name "apikey" is not a secret


def explain_smtp_error(exc: Exception) -> str:
    """Plain words for the usual reasons mail fails. Never includes the password."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "The mail server's security certificate could not be verified (%s). Details below." % (getattr(exc, "verify_message", "") or getattr(exc, "reason", "") or str(exc) or "unknown reason")
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("The mail server refused the user name or password (SMTP %s). With SendGrid the user must be exactly 'apikey' and the "
                "password the API key; the key was probably revoked, expired, or pasted wrongly. Make a new key and put it in "
                "CRM_SMTP_PASSWORD in the .env file." % exc.smtp_code)
    if isinstance(exc, (smtplib.SMTPSenderRefused, smtplib.SMTPDataError)) or (isinstance(exc, smtplib.SMTPResponseException) and exc.smtp_code in (550, 553)):
        return ("The mail server refused the sender address (%s). The address in CRM_FROM_EMAIL must be a verified sender in the mail "
                "service (for SendGrid: Settings > Sender Authentication)." % getattr(exc, "smtp_code", "?"))
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the recipient address."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return ("Timed out reaching the mail server. A firewall on this server or the network is probably blocking outgoing mail "
                "(port %s). Allow outgoing connections to the mail host." % settings.MAILERS["default"]["OPTIONS"].get("port", "587"))
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return ("The mail server hung up on us while we were logging in (%s). It was reached and the secure connection worked, so this is "
                "about the login, not the network. With SendGrid it usually means: the API key was revoked, is wrong, or is not allowed to "
                "send mail; the SendGrid account is suspended or still under review; or SendGrid's IP access list blocks this server's "
                "address. Check on sendgrid.com: Settings > API Keys (the key exists and has 'Mail Send'), the account status, and "
                "Settings > IP Access Management. When in doubt make a new key and put it in CRM_SMTP_PASSWORD." % (str(exc) or "no reason given"))
    if isinstance(exc, ssl.SSLError):
        return "The secure connection failed (%s). Check CRM_SMTP_PORT and CRM_SMTP_TLS=1." % (getattr(exc, "reason", "") or type(exc).__name__)
    if isinstance(exc, (ConnectionRefusedError, socket.gaierror, OSError)):
        return ("Could not reach the mail server (%s). Check CRM_SMTP_HOST and CRM_SMTP_PORT, and that outgoing mail is not blocked by a firewall."
                % type(exc).__name__)
    return f"{type(exc).__name__}: {exc}"


def _name(parts) -> str:
    """A certificate name as 'commonName / organizationName' from the nested tuples ssl returns."""
    d = {k: v for rdn in (parts or ()) for k, v in rdn}
    return " / ".join(x for x in (d.get("commonName"), d.get("organizationName")) if x) or "(empty)"


def peek_certificate(host: str, port: int) -> dict:
    """The certificate the server presents, WITHOUT trusting it and without sending any login: connect, STARTTLS, read, close."""
    import os
    import tempfile
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = smtplib.SMTP(host, port, timeout=15)
    try:
        conn.ehlo()
        conn.starttls(context=ctx)
        der = conn.sock.getpeercert(binary_form=True)
    finally:
        try:
            conn.close()
        except Exception:                                          # noqa: BLE001
            pass
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(ssl.DER_cert_to_PEM_cert(der))
        info = ssl._ssl._test_decode_cert(path)                    # decodes a certificate file; the standard library has no public way without trusting it
    finally:
        os.unlink(path)
    names = [v for k, v in info.get("subjectAltName", ()) if k == "DNS"]
    return {"subject": _name(info.get("subject")), "issuer": _name(info.get("issuer")), "names": names,
            "from": ssl.cert_time_to_seconds(info["notBefore"]), "to": ssl.cert_time_to_seconds(info["notAfter"]),
            "self_signed": info.get("subject") == info.get("issuer")}


def verifies_with_certifi(host: str, port: int):
    """True/False: does the certificate verify against Python's own list of trusted roots (certifi)? None when certifi is not installed."""
    try:
        import certifi
    except ImportError:
        return None
    try:
        conn = smtplib.SMTP(host, port, timeout=15)
        try:
            conn.ehlo()
            conn.starttls(context=ssl.create_default_context(cafile=certifi.where()))
        finally:
            try:
                conn.close()
            except Exception:                                      # noqa: BLE001
                pass
        return True
    except Exception:                                              # noqa: BLE001
        return False


def name_matches(host: str, names: list[str]) -> bool:
    for n in names:
        n = n.lower()
        if n == host.lower() or (n.startswith("*.") and host.lower().endswith(n[1:]) and host.count(".") == n.count(".")):
            return True
    return False


def certificate_report(host: str, port: int) -> list[str]:
    """Lines saying what certificate the server showed and what that most likely means. Read only; the key is never sent."""
    import time as _time
    lines = []
    try:
        c = peek_certificate(host, port)
    except Exception as exc:                                       # noqa: BLE001
        return [f"   Could not read the certificate either ({type(exc).__name__})."]
    now = _time.time()
    fmt = lambda t: _time.strftime("%d %b %Y", _time.gmtime(t))    # noqa: E731
    lines.append(f"   The server showed a certificate for: {', '.join(c['names'][:4]) or c['subject']}")
    lines.append(f"   Issued by: {c['issuer']}   valid {fmt(c['from'])} to {fmt(c['to'])}")
    lines.append(f"   This computer's clock says: {_time.strftime('%d %b %Y %H:%M', _time.gmtime(now))} UTC")
    clock_ok, name_ok = c["from"] <= now <= c["to"], name_matches(host, c["names"])
    certifi_ok = verifies_with_certifi(host, port)
    lines.append("   With Python's own list of trusted authorities (certifi): " + {True: "verifies", False: "does not verify", None: "not installed"}[certifi_ok])
    if not clock_ok:
        lines.append("   MEANING: the certificate's dates do not fit this computer's clock. Either this server's date and time are wrong (fix them "
                     "in Windows settings) or the certificate really has expired.")
    elif c["self_signed"] or not name_ok:
        lines.append(f"   MEANING: this is not SendGrid's certificate for {host}. Something between this server and SendGrid (a network device "
                     "of the hosting provider, or security software on this server) is answering and re-signing the connection. Do NOT "
                     "switch the certificate check off: the key would go to that device. Ask BPS, or look at the security software.")
    elif certifi_ok is None:
        lines.append("   MEANING: the certificate is SendGrid's and looks good, but this Windows does not trust the authority that signed it, and "
                     "Python's own list of authorities (certifi) is not installed here. Install it, then run this check again (the CRM then trusts "
                     "both lists, the check stays on):")
        lines.append(r"      .venv\Scripts\python.exe -m pip install certifi")
    elif certifi_ok:
        lines.append("   MEANING: the certificate is SendGrid's and is good, but this Windows does not have the authority that signed it in its "
                     "trusted list. The CRM trusts Python's own list as well, so mail still works; restart the service so it takes effect.")
    else:
        lines.append("   MEANING: the certificate looks like SendGrid's but could not be verified by either list. Send this output to Claude.")
    return lines


class Command(BaseCommand):
    help = "Check why mail is not going out: shows the settings and really tries the mail server (nothing is sent without --to)."

    def add_arguments(self, parser):
        parser.add_argument("--to", default="", help="send one test message to this address")

    def handle(self, *args, **opts):
        from core.mailer import mail_is_set_up
        w = self.stdout.write
        cfg = settings.MAILERS.get("default", {}) or {}
        backend = (cfg.get("BACKEND") or "").rsplit(".", 1)[-1]
        w(f"Mail backend: {backend or '(none)'}")
        if backend == "NotConfiguredBackend":
            w("PROBLEM: no mail service is set. CRM_SMTP_HOST is missing from the .env file on this server, so every mail "
              "(password reset, invitations, statements, reports) is dropped without any error shown to the user.")
            w("Fix: put CRM_SMTP_HOST, CRM_SMTP_PORT, CRM_SMTP_USER, CRM_SMTP_PASSWORD and CRM_FROM_EMAIL in .env, restart the service, "
              "and run this command again.")
            return
        if not mail_is_set_up():
            w("Mails are only written to the console here (debug mode), nothing leaves this computer.")
            return
        o = cfg.get("OPTIONS", {})
        host, port, user, password, tls = o.get("host", ""), int(o.get("port", 587)), o.get("username", ""), o.get("password", ""), bool(o.get("use_tls"))
        w(f"Server: {host}:{port}  secure (STARTTLS): {'yes' if tls else 'no'}")
        w(f"User: {_mask_user(user)}   Password: {'set (%d characters)' % len(password) if password else 'EMPTY'}")
        w(f"Sender address (CRM_FROM_EMAIL): {settings.DEFAULT_FROM_EMAIL}   Reply-to: {settings.REPLY_TO_EMAIL or '(none)'}")
        if "@" not in settings.DEFAULT_FROM_EMAIL or settings.DEFAULT_FROM_EMAIL.endswith("@localhost"):
            w("PROBLEM: CRM_FROM_EMAIL is not a real sender address. Mail services refuse mail from an address they do not know.")
        if user and not password:
            w("PROBLEM: a user name is set but CRM_SMTP_PASSWORD is empty.")

        server = None
        try:
            w("1. Connecting to the mail server ...")
            server = smtplib.SMTP(host, port, timeout=30)
            server.ehlo()
            if tls:
                from core.mailer import mail_ssl_context
                server.starttls(context=mail_ssl_context())          # the same settings the CRM itself uses
                server.ehlo()
            w("   OK: connected" + (" and secured" if tls else ""))
            offered = (getattr(server, "esmtp_features", {}) or {}).get("auth", "")
            w(f"   The server offers these login methods: {offered or 'none listed'}")
            if user:
                w("2. Logging in ...")
                server.login(user, password)
                w("   OK: the mail server accepted the user name and password")
            else:
                w("2. No user name set: logging in skipped")
        except Exception as exc:                                   # noqa: BLE001 - every failure is explained below
            w("   FAILED: " + explain_smtp_error(exc))
            if isinstance(exc, ssl.SSLCertVerificationError):
                for line in certificate_report(host, port):
                    w(line)
            return
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:                                  # noqa: BLE001
                    pass

        if not opts["to"]:
            w("The mail server works. Nothing was sent. To send one test message: manage.py check_mail --to someone@example.com")
            return
        w(f"3. Sending one test message to {opts['to']} ...")
        from django.core.mail import send_mail
        try:
            n = send_mail("Test mail from the CRM", "If you can read this, the CRM can send mail.", None, [opts["to"]], fail_silently=False)
        except Exception as exc:                                   # noqa: BLE001
            w("   FAILED: " + explain_smtp_error(exc))
            return
        w("   OK: the mail server accepted the message. If it does not arrive, look in the spam folder and in the mail service's activity page." if n
          else "   The message was not accepted.")
