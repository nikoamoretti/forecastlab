

from forecastlab.hashing import redact_secrets


def test_secret_redaction() -> None:
    text = redact_secrets("Authorization: Bearer sk-test-secret-value-123456")
    assert "sk-test-secret-value-123456" not in text
    assert "REDACTED" in text
