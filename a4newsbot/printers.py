"""Ways of getting the PDF onto paper.

* ``file``  – only save the PDF (default; good for testing).
* ``ipp``   – send the PDF straight to a network printer over IPP. Works with
              most printers made in the last ~10 years (AirPrint / IPP
              Everywhere / Mopria). No drivers or CUPS needed.
* ``cups``  – hand the PDF to a CUPS server with ``lp``. Use this if your
              printer doesn't accept PDF directly; CUPS converts for you.
* ``email`` – email the PDF to a printer's email-print address
              (HP ePrint, Epson Connect, Canon, Brother…).
* ``none``  – don't print or save anything extra.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import struct
import subprocess
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests

log = logging.getLogger(__name__)


class PrintError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# IPP (RFC 8010/8011) – just enough to send one Print-Job request.
# --------------------------------------------------------------------------

TAG_OPERATION = 0x01
TAG_JOB = 0x02
TAG_END = 0x03
VT_INTEGER = 0x21
VT_BOOLEAN = 0x22
VT_ENUM = 0x23
VT_KEYWORD = 0x44
VT_URI = 0x45
VT_CHARSET = 0x47
VT_LANGUAGE = 0x48
VT_MIME = 0x49
VT_NAME = 0x42
OP_PRINT_JOB = 0x0002


def _attr(value_tag: int, name: str, value: str | int) -> bytes:
    if value_tag in (VT_INTEGER, VT_ENUM):
        raw = struct.pack(">i", int(value))
    else:
        raw = str(value).encode("utf-8")
    n = name.encode("ascii")
    return struct.pack(">BH", value_tag, len(n)) + n + struct.pack(">H", len(raw)) + raw


def build_print_job(printer_uri: str, document: bytes, job_name: str, copies: int = 1,
                    sides: str | None = None, color: bool | None = None,
                    request_id: int = 1) -> bytes:
    body = struct.pack(">BBHI", 1, 1, OP_PRINT_JOB, request_id)
    body += bytes([TAG_OPERATION])
    body += _attr(VT_CHARSET, "attributes-charset", "utf-8")
    body += _attr(VT_LANGUAGE, "attributes-natural-language", "en")
    body += _attr(VT_URI, "printer-uri", printer_uri)
    body += _attr(VT_NAME, "requesting-user-name", "a4newsbot")
    body += _attr(VT_NAME, "job-name", job_name)
    body += _attr(VT_MIME, "document-format", "application/pdf")
    body += bytes([TAG_JOB])
    body += _attr(VT_INTEGER, "copies", max(1, int(copies)))
    body += _attr(VT_KEYWORD, "media", "iso_a4_210x297mm")
    if sides:
        body += _attr(VT_KEYWORD, "sides", sides)
    if color is not None:
        body += _attr(VT_KEYWORD, "print-color-mode", "color" if color else "monochrome")
    body += bytes([TAG_END])
    return body + document


def ipp_http_url(uri: str) -> str:
    """ipp://host/path -> http://host:631/path (ipps -> https)."""
    parts = urlsplit(uri)
    scheme = {"ipp": "http", "ipps": "https"}.get(parts.scheme, parts.scheme)
    netloc = parts.netloc if parts.port else f"{parts.hostname}:631"
    return urlunsplit((scheme, netloc, parts.path or "/ipp/print", "", ""))


def print_ipp(pdf: bytes, job_name: str, cfg: dict) -> None:
    pcfg = cfg["printer"]
    icfg = pcfg["ipp"]
    uri = icfg.get("uri")
    if not uri:
        raise PrintError("printer.ipp.uri is not set (e.g. ipp://192.168.1.50/ipp/print)")
    payload = build_print_job(uri, pdf, job_name, pcfg.get("copies", 1),
                              icfg.get("sides"), icfg.get("color"))
    try:
        resp = requests.post(
            ipp_http_url(uri), data=payload, headers={"Content-Type": "application/ipp"},
            timeout=60, verify=bool(icfg.get("verify_tls", False)),
        )
    except requests.RequestException as exc:
        raise PrintError(f"could not reach printer at {uri}: {exc}") from exc
    if resp.status_code != 200 or len(resp.content) < 8:
        raise PrintError(f"printer returned HTTP {resp.status_code}")
    status = struct.unpack(">H", resp.content[2:4])[0]
    if status >= 0x0100:
        hint = " (printer may not accept PDF; try the cups backend)" if status == 0x040A else ""
        raise PrintError(f"printer rejected the job, IPP status 0x{status:04x}{hint}")
    log.info("sent to printer %s (IPP status 0x%04x)", uri, status)


# --------------------------------------------------------------------------
# CUPS via the ``lp`` command
# --------------------------------------------------------------------------

def print_cups(pdf_path: Path, job_name: str, cfg: dict) -> None:
    pcfg = cfg["printer"]
    ccfg = pcfg["cups"]
    cmd = ["lp", "-t", job_name, "-n", str(pcfg.get("copies", 1)), "-o", "media=A4"]
    if ccfg.get("server"):
        cmd += ["-h", str(ccfg["server"])]
    if ccfg.get("printer"):
        cmd += ["-d", str(ccfg["printer"])]
    for k, v in (ccfg.get("options") or {}).items():
        cmd += ["-o", f"{k}={v}"]
    cmd.append(str(pdf_path))
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except FileNotFoundError as exc:
        raise PrintError("the 'lp' command is missing (install cups-client)") from exc
    if res.returncode != 0:
        raise PrintError(f"lp failed: {res.stderr.strip() or res.stdout.strip()}")
    log.info("queued with CUPS: %s", res.stdout.strip())


# --------------------------------------------------------------------------
# Email-to-print
# --------------------------------------------------------------------------

def print_email(pdf: bytes, filename: str, cfg: dict) -> None:
    ecfg = cfg["printer"]["email"]
    for key in ("to", "from", "smtp_host"):
        if not ecfg.get(key):
            raise PrintError(f"printer.email.{key} is not set")
    msg = EmailMessage()
    msg["To"] = ecfg["to"]
    msg["From"] = ecfg["from"]
    msg["Subject"] = ecfg.get("subject") or filename
    msg.set_content("Today's paper is attached.")
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=filename)
    port = int(ecfg.get("smtp_port", 587))
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(ecfg["smtp_host"], port, timeout=60,
                                      context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(ecfg["smtp_host"], port, timeout=60)
            if ecfg.get("starttls", True):
                server.starttls(context=ssl.create_default_context())
        with server:
            if ecfg.get("username"):
                server.login(ecfg["username"], ecfg.get("password", ""))
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise PrintError(f"email failed: {exc}") from exc
    log.info("emailed to %s", ecfg["to"])


def deliver(pdf: bytes, pdf_path: Path, cfg: dict) -> None:
    backend = cfg["printer"]["backend"]
    job_name = pdf_path.stem
    if backend in ("file", "none"):
        log.info("printer backend '%s': not printing", backend)
    elif backend == "ipp":
        print_ipp(pdf, job_name, cfg)
    elif backend == "cups":
        print_cups(pdf_path, job_name, cfg)
    elif backend == "email":
        print_email(pdf, pdf_path.name, cfg)
    else:
        raise PrintError(f"unknown backend {backend}")
