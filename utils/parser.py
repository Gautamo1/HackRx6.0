"""Document parsing helpers (PDF, DOCX, EML) with SHA-256 content caching.

Parser libraries are imported lazily per format so hashing and EML parsing
work in lightweight environments and tests. The cache directory is created on
demand (no import-time filesystem writes) and is gitignored.
"""
from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
from html.parser import HTMLParser


def get_cache_dir() -> str:
    return os.getenv("PARSER_CACHE_DIR", "cache")


def get_file_hash(path: str) -> str:
    """Compute SHA-256 hash of file for caching purposes."""
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            sha256.update(chunk)
    return sha256.hexdigest()


def parse_pdf(path: str) -> str:
    """Extract text from a PDF file using pdfplumber with parallelism."""
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        def extract(page):
            if not page.chars:  # Skip empty pages
                return ""
            return page.extract_text() or ""

        with ThreadPoolExecutor() as executor:
            results = list(executor.map(extract, pdf.pages))

        return "\n".join(filter(None, results)).strip()


def parse_docx(path: str) -> str:
    """Extract text from a DOCX file using mammoth (fast & clean)."""
    import mammoth

    with open(path, "rb") as docx_file:
        result = mammoth.extract_raw_text(docx_file)
    return result.value.strip()


class _HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


def parse_email(path: str) -> str:
    """Extract the subject and text body from an email file."""
    with open(path, "rb") as email_file:
        message = BytesParser(policy=policy.default).parse(email_file)

    subject = str(make_header(decode_header(message.get("subject", "")))).strip()
    plain_body = ""
    html_body = ""

    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        content_type = part.get_content_type()
        try:
            content = part.get_content()
        except (LookupError, UnicodeDecodeError):
            content = part.get_payload(decode=True) or b""
            content = content.decode(part.get_content_charset() or "utf-8", errors="replace")
        if content_type == "text/plain" and not plain_body:
            plain_body = content.strip()
        elif content_type == "text/html" and not html_body:
            parser = _HTMLTextParser()
            parser.feed(content)
            html_body = " ".join(parser.parts).strip()

    body = plain_body or html_body
    return "\n".join(part for part in (subject, body) if part).strip()


def parse_file(path: str) -> str:
    """Parse a PDF/DOCX/EML file into text, caching by content hash."""
    lowered = path.lower()
    if not lowered.endswith((".pdf", ".docx", ".eml")):
        raise ValueError(f"Unsupported file type: {path}. Only PDF, DOCX, and EML are supported.")

    cache_dir = get_cache_dir()
    cache_path = os.path.join(cache_dir, f"{get_file_hash(path)}.txt")

    if os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            return f.read()

    if lowered.endswith(".pdf"):
        parsed_text = parse_pdf(path)
    elif lowered.endswith(".docx"):
        parsed_text = parse_docx(path)
    else:
        parsed_text = parse_email(path)

    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        f.write(parsed_text)

    return parsed_text
