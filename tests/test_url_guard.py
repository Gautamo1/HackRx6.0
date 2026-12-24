"""Tests for SSRF URL validation rules (no network access)."""
import pytest

from utils.url_guard import (
    UnsafeURLError,
    is_global_ip,
    parse_allowed_hosts,
    validate_public_url,
)


@pytest.mark.parametrize(
    "ip",
    ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111"],
)
def test_is_global_ip_accepts_public_addresses(ip):
    assert is_global_ip(ip) is True


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "not-an-ip",
        "",
    ],
)
def test_is_global_ip_rejects_non_public_addresses(ip):
    assert is_global_ip(ip) is False


def _resolver(addresses):
    def resolve(host, port):
        return [
            (2, 1, 6, "", (addr, port))
            for addr in addresses
        ]

    return resolve


def test_validate_public_url_accepts_public_host():
    result = validate_public_url(
        "https://example.com/doc.pdf",
        resolver=_resolver(["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]),
    )
    assert result.hostname == "example.com"
    assert result.addresses == ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946")


def test_validate_public_url_adds_default_ports_for_resolver():
    seen = []

    def resolver(host, port):
        seen.append((host, port))
        return [(2, 1, 6, "", ("8.8.8.8", port))]

    validate_public_url("https://example.com/a", resolver=resolver)
    validate_public_url("http://example.com/a", resolver=resolver)
    validate_public_url("http://example.com:8080/a", resolver=resolver)
    assert seen == [("example.com", 443), ("example.com", 80), ("example.com", 8080)]


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        None,
        "ftp://example.com/file.pdf",
        "file:///etc/passwd",
        "gopher://example.com/",
        "javascript:alert(1)",
        "https://user:pass@example.com/doc.pdf",
        "https://user@example.com/doc.pdf",
        "https:///no-host",
        "https://example.com/doc.pdf\r\nX: y",
        "https://example.com/doc.pdf\x00",
        "https://example.com:99999/doc.pdf",
        "https://example.com:abc/doc.pdf",
    ],
)
def test_validate_public_url_rejects_malformed_or_non_http(url):
    with pytest.raises(UnsafeURLError):
        validate_public_url(url, resolver=_resolver(["93.184.216.34"]))


def test_validate_public_url_rejects_private_loopback_and_metadata_addresses():
    for addr in ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1"]:
        with pytest.raises(UnsafeURLError, match="non-public"):
            validate_public_url("https://example.com/doc.pdf", resolver=_resolver([addr]))


def test_validate_public_url_rejects_mixed_public_and_private_answers():
    with pytest.raises(UnsafeURLError, match="non-public"):
        validate_public_url(
            "https://example.com/doc.pdf",
            resolver=_resolver(["93.184.216.34", "10.0.0.5"]),
        )


def test_validate_public_url_handles_resolver_failures_and_empty_answers():
    def failing(host, port):
        raise OSError("NXDOMAIN")

    with pytest.raises(UnsafeURLError, match="resolve"):
        validate_public_url("https://missing.example/doc.pdf", resolver=failing)

    with pytest.raises(UnsafeURLError, match="did not resolve"):
        validate_public_url("https://empty.example/doc.pdf", resolver=_resolver([]))


def test_validate_public_url_allowlist_exact_and_subdomain():
    resolver = _resolver(["93.184.216.34"])
    validate_public_url(
        "https://example.com/doc.pdf", allowed_hosts=["example.com"], resolver=resolver
    )
    validate_public_url(
        "https://files.example.com/doc.pdf", allowed_hosts=["example.com"], resolver=resolver
    )
    with pytest.raises(UnsafeURLError, match="ALLOWED_DOWNLOAD_HOSTS"):
        validate_public_url(
            "https://evil-example.com/doc.pdf", allowed_hosts=["example.com"], resolver=resolver
        )
    with pytest.raises(UnsafeURLError, match="ALLOWED_DOWNLOAD_HOSTS"):
        validate_public_url(
            "https://example.com.evil.net/doc.pdf", allowed_hosts=["example.com"], resolver=resolver
        )


def test_parse_allowed_hosts_normalizes_and_handles_empty():
    assert parse_allowed_hosts(None) is None
    assert parse_allowed_hosts("") is None
    assert parse_allowed_hosts(" , ") is None
    assert parse_allowed_hosts("Example.COM, files.example.org ") == [
        "example.com",
        "files.example.org",
    ]
