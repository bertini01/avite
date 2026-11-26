import pytest

from avite.errors import NotAllowedError, ValidationError
from avite.security.validation import looks_like_web_address, normalize_web_url, validate_email, validate_text


@pytest.mark.parametrize(
    "address, expected",
    [
        ("example@gmail.com", "example@gmail.com"),
        ("First.Last+tag@Example.ORG", "First.Last+tag@example.org"),
        ("  a@b.co  ", "a@b.co"),
    ],
)
def test_valid_emails(address, expected):
    assert validate_email(address) == expected


@pytest.mark.parametrize(
    "address",
    [
        "", "plainaddress", "@example.com", "a@", "a@b", "a@b.c", "a b@example.com",
        "a..b@example.com", ".a@example.com", "a.@example.com", "a@-example.com",
        "a@example..com", "a@example.com\r\nBcc: victim@example.com", "a@exa_mple.com",
        "x" * 65 + "@example.com",
    ],
)
def test_invalid_emails(address):
    with pytest.raises(ValidationError):
        validate_email(address)


def test_text_validation_rejects_header_injection_and_limits():
    with pytest.raises(ValidationError):
        validate_text("Hello\r\nBcc: x@y.com", "Subject", max_len=200)
    with pytest.raises(ValidationError):
        validate_text("   ", "Subject", max_len=200)
    with pytest.raises(ValidationError):
        validate_text("x" * 201, "Subject", max_len=200)
    assert validate_text("a\nb", "Body", max_len=10, allow_newlines=True) == "a\nb"
    with pytest.raises(ValidationError):
        validate_text("a\x00b", "Body", max_len=10, allow_newlines=True)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("example.com", "https://example.com/"),
        ("https://www.youtube.com", "https://www.youtube.com/"),
        ("HTTP://Example.com/Path?q=1#x", "http://example.com/Path?q=1#x"),
        ("docs.python.org/3/library/", "https://docs.python.org/3/library/"),
        ("http://localhost:8080/", "http://localhost:8080/"),
        ("example.com:8443/x", "https://example.com:8443/x"),
    ],
)
def test_url_normalization(raw, expected):
    assert normalize_web_url(raw) == expected


@pytest.mark.parametrize(
    "raw, error",
    [
        ("javascript:alert(1)", NotAllowedError),
        ("file:///C:/Windows/System32/cmd.exe", NotAllowedError),
        ("file:C:/x", NotAllowedError),
        ("data:text/html,<script>x</script>", NotAllowedError),
        ("ftp://example.com/", NotAllowedError),
        ("ms-settings:privacy", NotAllowedError),
        ("mailto:a@b.com", NotAllowedError),
        ("https://user:pass@example.com/", NotAllowedError),
        ("https://exämple.com/", NotAllowedError),
        ("https://exa mple.com/", ValidationError),
        ("https://example.com/\nX", ValidationError),
        ("https:///nohost", ValidationError),
        ("https://-bad-.com/", ValidationError),
        ("https://example.com:99999/", ValidationError),
        ("", ValidationError),
    ],
)
def test_url_rejections(raw, error):
    with pytest.raises(error):
        normalize_web_url(raw)


@pytest.mark.parametrize(
    "target, expected",
    [
        ("example.com", True), ("https://x.org", True), ("javascript:alert(1)", True),
        ("notepad", False), ("notepad.exe", False), ("calc.EXE", False), ("evil.bat", False),
        (r"C:\Windows\notepad.exe", False), ("file explorer", False),
    ],
)
def test_looks_like_web_address(target, expected):
    assert looks_like_web_address(target) is expected
