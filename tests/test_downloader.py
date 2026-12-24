"""Tests for the SSRF-hardened downloader (HTTP layer faked, no real network)."""
import io
import zipfile

import pytest

from utils import downloader
from utils.downloader import DownloadError, download_file_from_url


def _docx_bytes(include_document=True):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if include_document:
            archive.writestr("word/document.xml", "<w:document/>")
        archive.writestr("[Content_Types].xml", "<Types/>")
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, status_code=200, headers=None, chunks=(), exc=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = list(chunks)
        self._exc = exc
        self.closed = False

    def iter_content(self, chunk_size=16384):
        if self._exc is not None:
            raise self._exc
        for chunk in self._chunks:
            yield chunk

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses=None, exc=None):
        self.headers = {}
        self.responses = list(responses or [])
        self.exc = exc
        self.calls = []
        self.sessions_created = 0

    def get(self, url, timeout, allow_redirects, stream):
        self.calls.append(
            {
                "url": url,
                "timeout": timeout,
                "allow_redirects": allow_redirects,
                "stream": stream,
            }
        )
        if self.exc is not None:
            raise self.exc
        return self.responses.pop(0)


@pytest.fixture
def public_dns(monkeypatch):
    calls = []

    def fake_resolve(host, port):
        calls.append((host, port))
        if host == "public.example":
            return [(2, 1, 6, "", ("93.184.216.34", port))]
        if host == "public2.example":
            return [(2, 1, 6, "", ("8.8.8.8", port))]
        if host == "internal.example":
            return [(2, 1, 6, "", ("10.0.0.5", port))]
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(downloader, "_resolve", fake_resolve)
    return calls


def _install_session(monkeypatch, session):
    monkeypatch.setattr(downloader.requests, "Session", lambda: session)


def test_download_success_uses_random_name_and_sniffs_pdf(tmp_path, monkeypatch, public_dns):
    body = b"%PDF-1.4 fake pdf bytes"
    session = FakeSession(
        [FakeResponse(headers={"Content-Type": "application/pdf"}, chunks=[body[:5], body[5:]])]
    )
    _install_session(monkeypatch, session)

    path = download_file_from_url("https://public.example/some/secret/path/report.pdf", dest_dir=tmp_path)

    saved = tmp_path / path.split("\\")[-1].split("/")[-1]
    assert saved.exists()
    assert saved.read_bytes() == body
    assert saved.suffix == ".pdf"
    assert "secret" not in saved.name and "report" not in saved.name
    assert saved.name.startswith("document-")
    assert list(tmp_path.glob("*.part")) == []
    assert session.calls == [
        {
            "url": "https://public.example/some/secret/path/report.pdf",
            "timeout": 15,
            "allow_redirects": False,
            "stream": True,
        }
    ]
    assert public_dns == [("public.example", 443)]
    assert session.headers["User-Agent"] == "HackRx-QueryRetrieval/1.0"


def test_download_uses_magic_bytes_not_url_suffix_or_content_type(tmp_path, monkeypatch, public_dns):
    body = b"%PDF-1.4 fake pdf bytes"
    session = FakeSession([FakeResponse(chunks=[body])])
    _install_session(monkeypatch, session)
    # Neither URL suffix nor Content-Type is needed to detect a real PDF.
    path = download_file_from_url("https://public.example/download?id=1", dest_dir=tmp_path)
    assert path.endswith(".pdf")
    assert (tmp_path / path.split("\\")[-1].split("/")[-1]).exists()

    # A .pdf URL with a PDF Content-Type but non-PDF bytes is rejected.
    spoofed = FakeSession(
        [
            FakeResponse(
                headers={"Content-Type": "application/pdf"},
                chunks=[b"this is not a pdf"],
            )
        ]
    )
    _install_session(monkeypatch, spoofed)
    with pytest.raises(DownloadError, match="Unsupported document type"):
        download_file_from_url("https://public.example/report.pdf", dest_dir=tmp_path)


def test_download_blocks_initial_private_host_before_request(tmp_path, monkeypatch, public_dns):
    session = FakeSession([])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Blocked URL"):
        download_file_from_url("https://internal.example/doc.pdf", dest_dir=tmp_path)
    assert session.calls == []


def test_download_blocks_redirect_to_private_host(tmp_path, monkeypatch, public_dns):
    first = FakeResponse(
        status_code=302, headers={"Location": "https://internal.example/secret.pdf"}
    )
    session = FakeSession([first])
    _install_session(monkeypatch, session)

    with pytest.raises(DownloadError, match="Blocked URL"):
        download_file_from_url("https://public.example/doc.pdf", dest_dir=tmp_path)

    assert len(session.calls) == 1
    assert first.closed is True
    assert list(tmp_path.iterdir()) == []


def test_download_blocks_redirect_to_loopback_ip_literal(tmp_path, monkeypatch, public_dns):
    first = FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/admin"})
    session = FakeSession([first])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Blocked URL"):
        download_file_from_url("https://public.example/doc.pdf", dest_dir=tmp_path)
    assert len(session.calls) == 1


def test_download_follows_public_redirect_and_resolves_relative_location(tmp_path, monkeypatch, public_dns):
    redirect = FakeResponse(status_code=307, headers={"Location": "/final/file.pdf"})
    ok = FakeResponse(chunks=[b"%PDF-1.7 final"])
    session = FakeSession([redirect, ok])
    _install_session(monkeypatch, session)

    path = download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert path.endswith(".pdf")
    assert [call["url"] for call in session.calls] == [
        "https://public.example/start.pdf",
        "https://public.example/final/file.pdf",
    ]
    assert redirect.closed is True


def test_download_rejects_too_many_redirects(tmp_path, monkeypatch, public_dns):
    responses = [
        FakeResponse(status_code=302, headers={"Location": "https://public.example/again.pdf"})
        for _ in range(downloader.MAX_REDIRECTS + 1)
    ]
    session = FakeSession(responses)
    _install_session(monkeypatch, session)

    with pytest.raises(DownloadError, match="Too many redirects"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert len(session.calls) == downloader.MAX_REDIRECTS + 1


def test_download_rejects_redirect_without_location(tmp_path, monkeypatch, public_dns):
    session = FakeSession([FakeResponse(status_code=302, headers={})])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Location"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)


def test_download_rejects_non_200(tmp_path, monkeypatch, public_dns):
    session = FakeSession([FakeResponse(status_code=404, chunks=[b"not found"])])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="HTTP 404"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_rejects_declared_content_length_over_limit(tmp_path, monkeypatch, public_dns):
    session = FakeSession([FakeResponse(headers={"Content-Length": str(30 * 1024 * 1024)}, chunks=[b"%PDF"])])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="maximum allowed size"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_enforces_streamed_byte_cap_and_cleans_partial_file(tmp_path, monkeypatch, public_dns):
    monkeypatch.setenv("MAX_DOWNLOAD_BYTES", "10")
    session = FakeSession([FakeResponse(chunks=[b"%PDF-1234", b"567890"])])
    _install_session(monkeypatch, session)

    with pytest.raises(DownloadError, match="maximum allowed size"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>Login required</body></html>",
        b"  <!DOCTYPE html><html>blocked</html>",
        b"    <HTML>blocked</HTML>",
    ],
)
def test_download_rejects_html_pages(tmp_path, monkeypatch, public_dns, body):
    session = FakeSession([FakeResponse(chunks=[body])])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="HTML"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_rejects_unsupported_content(tmp_path, monkeypatch, public_dns):
    session = FakeSession([FakeResponse(chunks=[b"MZ\x90\x00 executable"])])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Unsupported document type"):
        download_file_from_url("https://public.example/tool.exe", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_accepts_real_docx_archive_and_rejects_fake_zip(tmp_path, monkeypatch, public_dns):
    session = FakeSession([FakeResponse(chunks=[_docx_bytes()])])
    _install_session(monkeypatch, session)
    path = download_file_from_url("https://public.example/download", dest_dir=tmp_path)
    assert path.endswith(".docx")

    # Zip magic alone is not enough: must contain word/document.xml.
    fake_zip = FakeSession([FakeResponse(chunks=[_docx_bytes(include_document=False)])])
    _install_session(monkeypatch, fake_zip)
    with pytest.raises(DownloadError, match="Unsupported document type"):
        download_file_from_url("https://public.example/download", dest_dir=tmp_path)

    # A truncated PK header is not a valid docx zip either.
    fake_header = FakeSession([FakeResponse(chunks=[b"PK\x03\x04fake docx"])])
    _install_session(monkeypatch, fake_header)
    with pytest.raises(DownloadError, match="Unsupported document type"):
        download_file_from_url("https://public.example/download", dest_dir=tmp_path)


def test_download_accepts_valid_eml_headers_and_rejects_arbitrary_text(tmp_path, monkeypatch, public_dns):
    eml = b"From: sender@example.com\r\nTo: user@example.com\r\nSubject: Policy\r\n\r\nBody text"
    session = FakeSession([FakeResponse(chunks=[eml])])
    _install_session(monkeypatch, session)
    path = download_file_from_url("https://public.example/download", dest_dir=tmp_path)
    assert path.endswith(".eml")

    plain = FakeSession([FakeResponse(chunks=[b"just some text pretending to be a document"])])
    _install_session(monkeypatch, plain)
    with pytest.raises(DownloadError, match="Unsupported document type"):
        download_file_from_url("https://public.example/note.eml", dest_dir=tmp_path)


def test_download_wraps_network_errors(tmp_path, monkeypatch, public_dns):
    session = FakeSession(exc=downloader.requests.ConnectionError("boom"))
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Failed to download document"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)

    stream_failing = FakeSession([FakeResponse(exc=RuntimeError("mid-stream"))])
    _install_session(monkeypatch, stream_failing)
    with pytest.raises(DownloadError, match="Failed to download document"):
        download_file_from_url("https://public.example/start.pdf", dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_rejects_credentials_in_url(tmp_path, monkeypatch):
    session = FakeSession([])
    _install_session(monkeypatch, session)
    with pytest.raises(DownloadError, match="Blocked URL"):
        download_file_from_url("https://user:pass@public.example/doc.pdf", dest_dir=tmp_path)
    assert session.calls == []


def test_download_rejects_invalid_or_oversized_url(tmp_path):
    with pytest.raises(DownloadError, match="Invalid document URL"):
        download_file_from_url("", dest_dir=tmp_path)
    with pytest.raises(DownloadError, match="Invalid document URL"):
        download_file_from_url("https://public.example/" + "a" * 5000, dest_dir=tmp_path)
