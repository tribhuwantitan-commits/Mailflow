"""Tests for SES identity management (domain register / check / remove).

The boto3 ``sesv2`` API returns ``DkimAttributes.Tokens`` as a flat list of
strings. Reading them as dicts crashed domain registration with a 500 whenever
the identity already existed, so the exact real-world shape is pinned here.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from app.config import Settings
from app.providers.ses_identities import SESIdentityVerifier
from app.services.domains import DomainError

TOKENS = [
    "token1._domainkey.example.com",
    "token2._domainkey.example.com",
    "token3._domainkey.example.com",
]


def _make_verifier(client) -> SESIdentityVerifier:
    settings = Settings(
        _env_file=None,
        app_env="test",
        mail_provider="ses",
        aws_region="ap-south-1",
        aws_access_key_id="test-access-key",
        aws_secret_access_key="test-secret-key",
    )
    return SESIdentityVerifier(settings, ses_client=client)


class _FakeSESv2:
    """Records calls and returns the shapes the real sesv2 client returns."""

    def __init__(self, *, exists: bool = False, verified: bool = False) -> None:
        self.exists = exists
        self.verified = verified
        self.calls: list[tuple[str, dict]] = []

    def create_email_identity(self, **kwargs):
        self.calls.append(("create_email_identity", kwargs))
        if self.exists:
            raise ClientError(
                {"Error": {"Code": "AlreadyExistsException", "Message": "exists"}},
                "CreateEmailIdentity",
            )
        return {
            "IdentityType": "DOMAIN",
            "VerifiedForSendingStatus": self.verified,
            "DkimAttributes": {
                "SigningEnabled": True,
                "Status": "PENDING",
                # Flat list of strings — this is the shape that broke the code.
                "Tokens": list(TOKENS),
            },
        }

    def get_email_identity(self, **kwargs):
        self.calls.append(("get_email_identity", kwargs))
        return {
            "IdentityType": "DOMAIN",
            "VerifiedForSendingStatus": self.verified,
            "DkimAttributes": {
                "SigningEnabled": True,
                "Status": "SUCCESS" if self.verified else "PENDING",
                "Tokens": list(TOKENS),
            },
        }

    def delete_email_identity(self, **kwargs):
        self.calls.append(("delete_email_identity", kwargs))
        return {}


def test_register_reads_flat_token_list() -> None:
    client = _FakeSESv2()
    state = _make_verifier(client).register("example.com")

    assert state.exists is True
    assert state.verified is False
    assert state.dkim_tokens == tuple(TOKENS)


def test_register_existing_identity_does_not_crash() -> None:
    """The 500: domain already verified in SES, then added to MailFlow."""
    client = _FakeSESv2(exists=True, verified=True)
    state = _make_verifier(client).register("example.com")

    assert state.exists is True
    assert state.verified is True
    assert state.dkim_tokens == tuple(TOKENS)
    assert ("get_email_identity", {"EmailIdentity": "example.com"}) in client.calls


def test_check_reads_flat_token_list() -> None:
    state = _make_verifier(_FakeSESv2(verified=True)).check("example.com")

    assert state.exists is True
    assert state.verified is True
    assert state.dkim_tokens == tuple(TOKENS)


def test_check_missing_identity_reports_absent() -> None:
    class Missing(_FakeSESv2):
        def get_email_identity(self, **kwargs):  # noqa: ARG002
            raise ClientError(
                {"Error": {"Code": "NotFoundException", "Message": "nope"}},
                "GetEmailIdentity",
            )

    state = _make_verifier(Missing()).check("example.com")
    assert state.exists is False
    assert state.verified is False
    assert state.dkim_tokens == ()


def test_register_tolerates_legacy_dict_tokens() -> None:
    """Older/SDK-agnostic shape still parses instead of raising."""

    class DictTokens(_FakeSESv2):
        def create_email_identity(self, **kwargs):  # noqa: ARG002
            return {
                "VerifiedForSendingStatus": False,
                "DkimAttributes": {"Tokens": [{"Token": t} for t in TOKENS]},
            }

    state = _make_verifier(DictTokens()).register("example.com")
    assert state.dkim_tokens == tuple(TOKENS)


def test_register_missing_dkim_attributes_is_empty_not_error() -> None:
    class NoDkim(_FakeSESv2):
        def create_email_identity(self, **kwargs):  # noqa: ARG002
            return {"VerifiedForSendingStatus": True}

    state = _make_verifier(NoDkim()).register("example.com")
    assert state.verified is True
    assert state.dkim_tokens == ()


def test_throttling_translates_to_provider_unavailable() -> None:
    class Throttled(_FakeSESv2):
        def create_email_identity(self, **kwargs):  # noqa: ARG002
            raise ClientError(
                {"Error": {"Code": "Throttling", "Message": "slow down"}},
                "CreateEmailIdentity",
            )

    with pytest.raises(DomainError) as excinfo:
        _make_verifier(Throttled()).register("example.com")
    assert excinfo.value.code == "provider_unavailable"


def test_remove_is_tolerant_of_missing() -> None:
    class Gone(_FakeSESv2):
        def delete_email_identity(self, **kwargs):  # noqa: ARG002
            raise ClientError(
                {"Error": {"Code": "NotFoundException", "Message": "nope"}},
                "DeleteEmailIdentity",
            )

    _make_verifier(Gone()).remove("example.com")  # must not raise


def test_signing_hosted_zone_is_captured() -> None:
    """AWS: the DKIM hosted zone varies by Region/identity — never hardcode it."""

    class Zoned(_FakeSESv2):
        def create_email_identity(self, **kwargs):  # noqa: ARG002
            return {
                "VerifiedForSendingStatus": False,
                "DkimAttributes": {
                    "Tokens": list(TOKENS),
                    "SigningHostedZone": "dkim.ap-south-1.amazonses.com",
                },
            }

        def get_email_identity(self, **kwargs):  # noqa: ARG002
            return {
                "VerifiedForSendingStatus": True,
                "DkimAttributes": {
                    "Tokens": list(TOKENS),
                    "SigningHostedZone": "dkim.ap-south-1.amazonses.com",
                },
            }

    verifier = _make_verifier(Zoned())
    assert verifier.register("example.com").signing_hosted_zone == (
        "dkim.ap-south-1.amazonses.com"
    )
    assert verifier.check("example.com").signing_hosted_zone == (
        "dkim.ap-south-1.amazonses.com"
    )


def test_dns_records_use_stored_hosted_zone_and_legacy_fallback() -> None:
    from uuid import uuid4

    from app.api.domains import dns_records
    from app.models.domain import Domain

    domain = Domain(organization_id=uuid4(), domain="example.com", dkim_tokens=list(TOKENS))
    # No hosted zone captured (row created before the column existed) -> legacy value.
    assert dns_records(domain)[0].value == f"{TOKENS[0]}.dkim.amazonses.com"

    domain.dkim_hosted_zone = "dkim.ap-south-1.amazonses.com"
    assert dns_records(domain)[0].value == f"{TOKENS[0]}.dkim.ap-south-1.amazonses.com"
    assert dns_records(domain)[0].name == f"{TOKENS[0]}._domainkey.example.com"
