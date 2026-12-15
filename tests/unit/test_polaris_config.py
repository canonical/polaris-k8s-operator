# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the rendered Polaris configuration."""

from unittest.mock import MagicMock

import pytest

from config.polaris import PolarisConfig

PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkq
hkiG9w0BAQEF
-----END PUBLIC KEY-----
"""
ISSUER_URL = "https://identity.example.com"


@pytest.fixture
def context() -> MagicMock:
    """Provide fixture for a context with only the charm admin key set."""
    context = MagicMock()
    context.cluster.charm_admin_public_key = PUBLIC_KEY
    context.metastore.ready = False
    context.s3.ready = False
    context.oauth.ready = False
    return context


def _properties(context: MagicMock) -> dict[str, str]:
    """Return the rendered application.properties as a dict."""
    lines = PolarisConfig(context).contents.splitlines()
    return dict(line.split("=", maxsplit=1) for line in lines)


def test_charm_admin_tenant_without_identity_platform(context: MagicMock) -> None:
    # When
    properties = _properties(context)

    # Then
    assert properties["polaris.authentication.type"] == "mixed"
    assert properties["quarkus.oidc.resolve-tenants-with-issuer"] == "true"
    assert properties["quarkus.oidc.charm-admin.application-type"] == "service"
    assert properties["quarkus.oidc.charm-admin.public-key"] == "MIIBIjANBgkqhkiG9w0BAQEF"
    assert properties["quarkus.oidc.charm-admin.token.issuer"] == "juju-polaris-charm"
    assert properties["quarkus.oidc.charm-admin.token.audience"] == "apache-polaris"
    assert properties["quarkus.oidc.charm-admin.roles.role-claim-path"] == "scope"
    assert properties["polaris.oidc.charm-admin.principal-mapper.type"] == "default"
    assert properties["polaris.oidc.charm-admin.principal-mapper.name-claim-path"] == "sub"
    assert "quarkus.oidc.tenant-enabled" not in properties


def test_charm_admin_tenant_with_identity_platform(context: MagicMock) -> None:
    # Given
    context.oauth.ready = True
    context.oauth.issuer_url = ISSUER_URL

    # When
    properties = _properties(context)

    # Then
    assert properties["polaris.authentication.type"] == "mixed"
    assert properties["quarkus.oidc.resolve-tenants-with-issuer"] == "true"
    assert properties["quarkus.oidc.charm-admin.public-key"] == "MIIBIjANBgkqhkiG9w0BAQEF"
    assert properties["quarkus.oidc.tenant-enabled"] == "true"
    assert properties["quarkus.oidc.auth-server-url"] == ISSUER_URL
