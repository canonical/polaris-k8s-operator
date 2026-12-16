# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the Polaris manager."""

from unittest.mock import MagicMock, patch

import jwt
from cryptography.hazmat.primitives import serialization

from core.constants import (
    CHARM_ADMIN_TOKEN_AUDIENCE,
    CHARM_ADMIN_TOKEN_ISSUER,
    REST_PORT,
    ROOT_PRINCIPAL_NAME,
)
from managers.polaris import PolarisManager


def test_management_api_authenticates_with_charm_signed_token(
    charm_admin_private_key: str,
) -> None:
    """The management API uses a JWT signed with the charm admin key, not the token endpoint."""
    # Given
    context = MagicMock()
    context.cluster.charm_admin_private_key = charm_admin_private_key
    manager = PolarisManager(context=context, workload=None, is_leader=True)

    # When
    with patch("apache_polaris.cli.api_client_builder.ApiClient.call_api") as patched_call_api:
        api = manager._api()

    # Then
    configuration = api.api_client.configuration
    assert configuration.host == f"http://localhost:{REST_PORT}/api/management/v1"
    assert not patched_call_api.called
    private_key = serialization.load_pem_private_key(charm_admin_private_key.encode(), None)
    claims = jwt.decode(
        configuration.access_token,
        private_key.public_key(),
        algorithms=["RS256"],
        audience=CHARM_ADMIN_TOKEN_AUDIENCE,
        issuer=CHARM_ADMIN_TOKEN_ISSUER,
    )
    assert claims["sub"] == ROOT_PRINCIPAL_NAME
    assert claims["scope"] == "PRINCIPAL_ROLE:ALL"
