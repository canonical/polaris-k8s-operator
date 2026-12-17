# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Polaris manager."""

import time
from argparse import Namespace

import jwt
import ops
from apache_polaris.cli.api_client_builder import ApiClientBuilder
from apache_polaris.cli.constants import DEFAULT_HEADER
from apache_polaris.sdk.management.api import PolarisDefaultApi
from apache_polaris.sdk.management.models.reset_principal_request import ResetPrincipalRequest
from charmlibs import pathops
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from config.polaris import PolarisConfig
from core.constants import (
    CHARM_ADMIN_KEY_SIZE,
    CHARM_ADMIN_PUBLIC_KEY,
    CHARM_ADMIN_TOKEN_AUDIENCE,
    CHARM_ADMIN_TOKEN_ISSUER,
    CHARM_ADMIN_TOKEN_LIFETIME,
    POLARIS_APPLICATION_PROPERTIES,
    REALM,
    REST_PORT,
    ROOT_PRINCIPAL_ID,
    ROOT_PRINCIPAL_NAME,
    SYMMETRIC_KEY,
)
from core.context import Context
from core.logging import WithLogging
from core.workload.polaris import PolarisWorkload


class PolarisManager(WithLogging):
    """Manage Polaris workload configuration and restarts."""

    def __init__(self, context: Context, workload: PolarisWorkload, is_leader: bool) -> None:
        self.context = context
        self.workload = workload
        self.is_leader = is_leader

    @staticmethod
    def generate_private_key() -> str:
        """Generate a new PEM encoded RSA private key."""
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=CHARM_ADMIN_KEY_SIZE
        )
        return private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()

    @staticmethod
    def is_rsa_private_key(private_key: str) -> bool:
        """Return whether the given string is a PEM encoded, unencrypted RSA private key."""
        try:
            key = serialization.load_pem_private_key(private_key.encode(), password=None)
        except ValueError, TypeError:
            return False
        return isinstance(key, rsa.RSAPrivateKey)

    def _token(self) -> str:
        """Mint a short-lived JWT for the root principal, signed with the charm admin key."""
        now = int(time.time())
        claims = {
            "iss": CHARM_ADMIN_TOKEN_ISSUER,
            "aud": CHARM_ADMIN_TOKEN_AUDIENCE,
            "sub": ROOT_PRINCIPAL_NAME,
            "scope": "PRINCIPAL_ROLE:ALL",
            "iat": now,
            "exp": now + CHARM_ADMIN_TOKEN_LIFETIME,
        }
        return jwt.encode(claims, self.context.cluster.charm_admin_private_key, algorithm="RS256")

    def _api(self) -> PolarisDefaultApi:
        """Return an authenticated Polaris management API object."""
        options = Namespace(
            proxy=None,
            access_token=self._token(),
            profile=None,
            base_url=None,
            host="localhost",
            port=REST_PORT,
            scheme="http",
            client_id=None,
            client_secret=None,
            realm=REALM,
            header=DEFAULT_HEADER,
        )
        api_client = ApiClientBuilder(options).get_api_client()
        return PolarisDefaultApi(api_client)

    def _root_principal_name(self, api: PolarisDefaultApi) -> str:
        """Return the principal name associated with the root client id."""
        for principal in api.list_principals().principals:
            if principal.client_id == ROOT_PRINCIPAL_ID:
                return principal.name

        raise ValueError(f"Could not find Polaris principal with client id {ROOT_PRINCIPAL_ID}")

    def reset_root_principal_credentials(self, new_password: str) -> None:
        """Reset root principal credentials through the Polaris management API."""
        api = self._api()
        api.reset_credentials(
            self._root_principal_name(api),
            ResetPrincipalRequest(clientId=ROOT_PRINCIPAL_ID, clientSecret=new_password),
        )

    def update(
        self,
        force_restart: bool = False,
    ) -> None:
        """Update Polaris service and restart it."""
        if not self.context.cluster.ready:
            self.logger.info("Skipping workload restart")
            return

        if not self.context.metastore.ready:
            self.logger.info("Skipping workload restart, metastore is not ready")
            return

        if not self.context.s3.ready:
            self.logger.info("Skipping workload restart, object storage is not ready")
            return

        self.logger.info("Updating Polaris workload configuration")

        config = PolarisConfig(context=self.context)
        config_changed = any(
            (
                pathops.ensure_contents(
                    self.workload.fs / POLARIS_APPLICATION_PROPERTIES,
                    config.contents,
                ),
                pathops.ensure_contents(
                    self.workload.fs / SYMMETRIC_KEY,
                    self.context.cluster.shared_key,
                ),
                pathops.ensure_contents(
                    self.workload.fs / CHARM_ADMIN_PUBLIC_KEY,
                    self.context.cluster.charm_admin_public_key,
                ),
            )
        )
        should_restart = force_restart or config_changed or not self.workload.active

        # The bootstrap command is idempotent from 1.7.0, so the leader can just run it
        # every time. We get two main benefits from doing that:
        # - we can remove the relation with the metastore and re-relate (useful for backups)
        # - this will help with upgrades
        if self.is_leader:
            try:
                self.workload.bootstrap_metastore(REALM, config.bootstrap_credentials)
            except ops.pebble.ExecError:
                self.logger.exception("Failed to bootstrap Polaris metastore")
                should_restart = False
            else:
                if not self.context.cluster.metastore_bootstrapped:
                    should_restart = True
                self.context.cluster.set_metastore_bootstrapped(True)
        elif not self.context.cluster.metastore_bootstrapped:
            self.logger.info("Skipping workload restart, metastore is not bootstrapped")
            return

        if not should_restart:
            self.logger.info("Workload restart skipped because the configuration did not change.")
            return
        self.workload.restart(environment=config.service_environment)
