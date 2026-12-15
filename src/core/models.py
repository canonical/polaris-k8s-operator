# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Collection of state objects for the Polaris relations, apps and units."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import cached_property
from typing import TYPE_CHECKING, Annotated, Any

import ops
from cryptography.hazmat.primitives import serialization
from dpcharmlibs.interfaces import (
    OpsOtherPeerUnitRepositoryInterface,
    OpsPeerRepositoryInterface,
    OpsPeerUnitRepositoryInterface,
    OptionalSecretStr,
    PeerModel,
)
from pydantic import Field

from core.constants import (
    CHARM_ADMIN_KEY_SECRET_LABEL_SUFFIX,
    POLARIS_METASTORE_DATABASE_NAME,
    ROOT_PRINCIPAL_ID,
    SYSTEM_USER_SECRET_LABEL_SUFFIX,
)

REQUIRED_S3_PARAMETERS = ["access-key", "secret-key", "bucket", "endpoint", "region"]

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from charmlibs.interfaces.tls_certificates import (
        PrivateKey,
        ProviderCertificate,
        TLSCertificatesRequiresV4,
    )


InternalUserSecret = Annotated[
    OptionalSecretStr, Field(exclude=True, default=None), SYSTEM_USER_SECRET_LABEL_SUFFIX
]

CharmAdminKeySecret = Annotated[
    OptionalSecretStr, Field(exclude=True, default=None), CHARM_ADMIN_KEY_SECRET_LABEL_SUFFIX
]


class PeerAppModel(PeerModel):
    """Model for the peer application data."""

    charmed_operator_password: InternalUserSecret = Field(default="")
    charm_admin_private_key: CharmAdminKeySecret = Field(default="")
    shared_key: str = Field(default="")
    metastore_bootstrapped: bool = Field(default=False)
    epoch: int = Field(default=1)


class PeerUnitModel(PeerModel):
    """Model for the peer unit data."""

    truststore_password: str = Field(default="")


class RelationState:
    """Relation state object."""

    def __init__(
        self,
        relation: ops.model.Relation | None,
        data_interface: OpsPeerRepositoryInterface[PeerAppModel]
        | OpsPeerUnitRepositoryInterface[PeerUnitModel]
        | OpsOtherPeerUnitRepositoryInterface[PeerUnitModel],
        component: ops.model.Unit | ops.model.Application | None,
    ) -> None:
        self.relation = relation
        self.data_interface = data_interface
        self.component = component
        self.model = self.data_interface.build_model(self.relation.id) if self.relation else None

    def update(self, items: dict[str, Any]) -> None:
        """Write to relation data."""
        # `self.model` is only built when `self.relation` exists, so both are checked together.
        if not self.relation or self.model is None:
            logger.warning(
                "Fields %s were attempted to be written on the relation before it exists.",
                list(items.keys()),
            )
            return

        delete_fields = [key for key in items if not items[key]]
        update_content = {k: items[k] for k in items if k not in delete_fields}

        for field, value in update_content.items():
            setattr(self.model, field.replace("-", "_"), value)

        for field in delete_fields:
            setattr(self.model, field.replace("-", "_"), None)

        self.data_interface.write_model(self.relation.id, self.model)


class S3Storage:
    """State collection for the S3-compatible object storage relation."""

    def __init__(self, info: Mapping[str, Any]) -> None:
        self.info = info

    @property
    def missing_fields(self) -> list[str]:
        """Return missing required object storage fields."""
        return [field for field in REQUIRED_S3_PARAMETERS if not self.info.get(field)]

    @property
    def ready(self) -> bool:
        """Return whether the object storage relation has complete connection data."""
        return not self.missing_fields

    @property
    def access_key(self) -> str:
        """Return the object storage access key."""
        return str(self.info.get("access-key") or "")

    @property
    def secret_key(self) -> str:
        """Return the object storage secret key."""
        return str(self.info.get("secret-key") or "")

    @property
    def bucket(self) -> str:
        """Return the object storage bucket."""
        return str(self.info.get("bucket") or "")

    @property
    def endpoint(self) -> str:
        """Return the object storage endpoint."""
        return str(self.info.get("endpoint") or "")

    @property
    def region(self) -> str:
        """Return the object storage region."""
        return str(self.info.get("region") or "")

    @property
    def path(self) -> str:
        """Return the object storage path."""
        return str(self.info.get("path") or "")

    @property
    def uri_style(self) -> str:
        """Return the object storage URI style."""
        return str(self.info.get("s3-uri-style") or "")

    @property
    def tls_ca_chain(self) -> list[str]:
        """Return the object storage TLS CA chain."""
        ca_chain: Any = self.info.get("tls-ca-chain") or []
        if isinstance(ca_chain, str):
            return [ca_chain]
        return list(ca_chain)

    @property
    def has_custom_ca(self) -> bool:
        """Return whether object storage provides a custom CA chain."""
        return bool(self.tls_ca_chain)


class ConsoleTLS:
    """State collection for the console TLS integration."""

    def __init__(
        self,
        relation: ops.model.Relation | None,
        certificates_requirer: TLSCertificatesRequiresV4 | None,
    ) -> None:
        self._relation = relation
        self._certificates_requirer = certificates_requirer

    @property
    def relation(self) -> ops.model.Relation | None:
        """Return the client-certificates relation, if present."""
        return self._relation

    @cached_property
    def _assigned_certificate_and_key(
        self,
    ) -> tuple[ProviderCertificate | None, PrivateKey | None]:
        """Return the assigned console TLS certificate and private key objects."""
        if not self._certificates_requirer:
            return None, None

        assigned_certificates, private_key = (
            self._certificates_requirer.get_assigned_certificates()
        )
        if not assigned_certificates or not private_key:
            return None, None

        return assigned_certificates[0], private_key

    @property
    def ready(self) -> bool:
        """Return whether console TLS material is available."""
        certificate, private_key = self._assigned_certificate_and_key
        return bool(certificate and private_key)

    @property
    def certificate(self) -> str:
        """Return the console TLS certificate PEM, including chain if present."""
        assigned_certificate, _ = self._assigned_certificate_and_key
        if not assigned_certificate:
            return ""

        chain = "\n\n".join(str(certificate) for certificate in assigned_certificate.chain)
        certificate = str(assigned_certificate.certificate)
        if chain:
            certificate = f"{certificate}\n\n{chain}"
        return certificate

    @property
    def private_key(self) -> str:
        """Return the console TLS private key PEM."""
        _, private_key = self._assigned_certificate_and_key
        if not private_key:
            return ""
        return str(private_key)


class Metastore:
    """State collection for the metastore relation."""

    def __init__(self, relation: ops.model.Relation | None, model: ops.model.Model) -> None:
        self._relation = relation
        self._model = model

    @property
    def relation_data(self) -> Mapping[str, str]:
        """Return the metastore provider relation data."""
        if not self._relation or not self._relation.app:
            return {}
        return self._relation.data[self._relation.app]

    def _user_secret_content(self) -> dict[str, str]:
        """Return the metastore user secret content."""
        if not (secret_id := self.relation_data.get("secret-user")):
            return {}

        try:
            return self._model.get_secret(id=secret_id).get_content(refresh=True)
        except ops.ModelError, ops.SecretNotFoundError:
            logger.warning("Could not access metastore user secret")
            return {}

    @property
    def database(self) -> str:
        """Return the metastore database name."""
        return self.relation_data.get("database") or POLARIS_METASTORE_DATABASE_NAME

    @property
    def endpoint(self) -> str:
        """Return the first metastore endpoint."""
        endpoints = self.relation_data.get("endpoints") or ""
        return endpoints.split(",")[0]

    @property
    def username(self) -> str:
        """Return the metastore username."""
        return (
            self._user_secret_content().get("username") or self.relation_data.get("username") or ""
        )

    @property
    def password(self) -> str:
        """Return the metastore password."""
        return (
            self._user_secret_content().get("password") or self.relation_data.get("password") or ""
        )

    @property
    def jdbc_url(self) -> str:
        """Return the JDBC URL for the metastore."""
        if not self.endpoint or not self.database:
            return ""
        return f"jdbc:postgresql://{self.endpoint}/{self.database}"

    @property
    def ready(self) -> bool:
        """Return whether the metastore relation has complete connection data."""
        return bool(self.endpoint and self.username and self.password and self.database)

    @property
    def is_tls_enabled(self) -> bool:
        """Return whether the metastore relation uses TLS."""
        return bool(self.relation_data.get("tls", "False") != "False")

    @property
    def tls_ca_chain(self) -> list[str]:
        """Return the metastore TLS CA chain."""
        ca_chain: Any = self.relation_data.get("tls-ca") or []
        if isinstance(ca_chain, str):
            return [ca_chain]
        return list(ca_chain)


class OAuth:
    """State collection metadata for the oauth relation."""

    # FIXME(identity): CA trust is expected to arrive through the dedicated receive-ca-cert
    # relation. But once/if Hydra populates the ca_chain field in the databag, then we could
    # get it from there?
    def __init__(self, relation: ops.model.Relation | None, model: ops.model.Model) -> None:
        self._relation = relation
        self._model = model

    @property
    def relation_data(self) -> Mapping[str, str]:
        """Return the oauth provider relation data."""
        if not self._relation or not self._relation.app:
            return {}
        return self._relation.data[self._relation.app]

    @property
    def client_id(self) -> str:
        """The OAuth client ID issued by the provider."""
        return self.relation_data.get("client_id", "")

    @property
    def client_secret_id(self) -> str:
        """The Juju secret id containing the OAuth client secret."""
        return self.relation_data.get("client_secret_id", "")

    def _client_secret_content(self) -> dict[str, str]:
        """Return the OAuth client secret content."""
        if not self.client_secret_id:
            return {}

        try:
            return self._model.get_secret(id=self.client_secret_id).get_content(refresh=True)
        except ops.ModelError, ops.SecretNotFoundError:
            logger.warning("Could not access oauth client secret")
            return {}

    @property
    def client_secret(self) -> str:
        """Client secret created by Hydra."""
        return self._client_secret_content().get("secret", "")

    @property
    def issuer_url(self) -> str:
        """The OIDC issuer URL of the provider."""
        return self.relation_data.get("issuer_url", "")

    @property
    def authorization_endpoint(self) -> str:
        """The endpoint used by browser-based authorization flows."""
        return self.relation_data.get("authorization_endpoint", "")

    @property
    def token_endpoint(self) -> str:
        """The endpoint used to exchange credentials for access tokens."""
        return self.relation_data.get("token_endpoint", "")

    @property
    def introspection_endpoint(self) -> str:
        """The introspection endpoint needed to validate non-JWT tokens."""
        return self.relation_data.get("introspection_endpoint", "")

    @property
    def userinfo_endpoint(self) -> str:
        """The endpoint used to fetch user information from the provider."""
        return self.relation_data.get("userinfo_endpoint", "")

    @property
    def jwks_endpoint(self) -> str:
        """The JWKS endpoint needed to validate JWT tokens."""
        return self.relation_data.get("jwks_endpoint", "")

    @property
    def scope(self) -> str:
        """The scopes advertised by the provider."""
        return self.relation_data.get("scope", "")

    @property
    def groups(self) -> str:
        """The groups claim name advertised by the provider, if any."""
        return self.relation_data.get("groups", "")

    @property
    def jwt_access_token(self) -> bool:
        """A flag indicating if the access token is JWT or not."""
        return self.relation_data.get("jwt_access_token", "false").lower() == "true"

    @property
    def ready(self) -> bool:
        """Return whether the oauth relation has the data needed by the current charm logic."""
        return bool(
            self.issuer_url and self.client_id and self.client_secret_id and self.client_secret
        )


class PolarisServer(RelationState):
    """State/Relation data collection for a unit."""

    model: PeerUnitModel

    def __init__(
        self,
        relation: ops.model.Relation | None,
        data_interface: OpsPeerUnitRepositoryInterface[PeerUnitModel]
        | OpsOtherPeerUnitRepositoryInterface[PeerUnitModel],
        component: ops.model.Unit,
    ) -> None:
        super().__init__(relation, data_interface, component)
        self.data_interface = data_interface
        self.unit = component

    @property
    def unit_id(self) -> int:
        """The id of the unit from the unit name."""
        return int(self.unit.name.split("/")[1])

    @property
    def unit_name(self) -> str:
        """The unit's name."""
        return self.unit.name

    @property
    def truststore_password(self) -> str:
        """Retrieve the unit truststore password."""
        if not self.model:
            return ""
        return self.model.truststore_password or ""

    def set_truststore_password(self, password: str) -> None:
        """Update the unit truststore password in peer unit databag."""
        self.update({"truststore_password": password})


class PolarisCluster(RelationState):
    """State/Relation data collection for the Polaris application."""

    model: PeerAppModel

    def __init__(
        self,
        relation: ops.model.Relation | None,
        data_interface: OpsPeerRepositoryInterface[PeerAppModel],
        component: ops.model.Application,
    ) -> None:
        super().__init__(relation, data_interface, component)
        self.app = component
        self.data_interface = data_interface

    @property
    def admin_password(self) -> str:
        """Retrieve the password for the Polaris admin user."""
        if not self.model:
            return ""
        return self.model.charmed_operator_password or ""

    def set_admin_password(self, password: str) -> None:
        """Update the admin password in peer app databag with given content."""
        self.update({f"{ROOT_PRINCIPAL_ID}_password": password})

    @property
    def shared_key(self) -> str:
        """Retrieve the shared token broker key."""
        if not self.model:
            return ""
        return self.model.shared_key or ""

    def set_shared_key(self, key: str) -> None:
        """Update the shared token broker key in peer app databag with given content."""
        self.update({"shared_key": key})

    @property
    def charm_admin_private_key(self) -> str:
        """Retrieve the private key used to sign the charm's JWTs."""
        if not self.model:
            return ""
        return self.model.charm_admin_private_key or ""

    def set_charm_admin_private_key(self, private_key: str) -> None:
        """Update the charm admin private key in the peer app secret."""
        self.update({"charm_admin_private_key": private_key})

    @property
    def charm_admin_public_key(self) -> str:
        """Return the PEM encoded public key matching the charm admin private key."""
        if not self.charm_admin_private_key:
            return ""
        key = serialization.load_pem_private_key(
            self.charm_admin_private_key.encode(), password=None
        )
        return (
            key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode()
        )

    @property
    def ready(self) -> bool:
        """Do we have everything we need to start the cluster?"""
        return (
            bool(self.admin_password)
            and bool(self.shared_key)
            and bool(self.charm_admin_private_key)
        )

    @property
    def epoch(self) -> int:
        """Cluster state epoch."""
        if not self.model:
            return -1
        return self.model.epoch or -1

    @property
    def metastore_bootstrapped(self) -> bool:
        """Return whether the metastore has been bootstrapped."""
        if not self.model:
            return False
        return self.model.metastore_bootstrapped

    def set_metastore_bootstrapped(self, bootstrapped: bool) -> None:
        """Update the metastore bootstrap state in peer app databag."""
        self.update({"metastore_bootstrapped": bootstrapped})

    def increment_epoch(self) -> None:
        """Increment cluster state epoch."""
        self.update({"epoch": max(self.epoch + 1, 1)})
