# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""S3 provider-side event handlers (Polaris sharing its object storage with clients)."""

from typing import Any

import ops
from object_storage import (
    PrematureDataAccessError,
    S3Provider,
    StorageConnectionInfoRequestedEvent,
)

from core.constants import S3_CATALOG_RELATION_NAME
from core.context import Context
from core.logging import WithLogging

S3_CATALOG_SECRET_FIELDS = ["access-key", "secret-key"]


class S3ProviderEvents(ops.Object, WithLogging):
    """Class implementing S3 provider-side Integration event hooks."""

    def __init__(self, charm: ops.CharmBase, context: Context) -> None:
        super().__init__(charm, "s3-provider")

        self.charm = charm
        self.context = context

        self.s3_provider = S3Provider(self.charm, S3_CATALOG_RELATION_NAME)
        self.framework.observe(
            self.s3_provider.on.storage_connection_info_requested,
            self._on_storage_connection_info_requested,
        )
        self.framework.observe(
            self.charm.on[S3_CATALOG_RELATION_NAME].relation_broken,
            self._on_s3_catalog_relation_broken,
        )

    def _on_s3_catalog_relation_broken(self, event: ops.RelationBrokenEvent) -> None:
        """Handle the `relation-broken` event of a client on `s3-catalog`."""
        if not self.charm.unit.is_leader():
            return

        # New clients never received anything, so there is no secret to remove.
        if not self.s3_provider.fetch_my_relation_field(event.relation.id, "bucket"):
            return

        self.logger.info("Removing the S3 secret of relation %s", event.relation.id)
        self.s3_provider.delete_relation_data(event.relation.id, S3_CATALOG_SECRET_FIELDS)

    def _on_storage_connection_info_requested(
        self, event: StorageConnectionInfoRequestedEvent
    ) -> None:
        """Handle the `storage-connection-info-requested` event from a client on `s3-catalog`."""
        self.reconcile(event)

    def reconcile(self, event: ops.EventBase | None = None) -> None:
        """Publish or wipe the object storage info for every client relation."""
        if not self.charm.unit.is_leader():
            self.logger.info("Not leader, skipping S3 client relations")
            return

        for relation in self.s3_provider.relations:
            if not self.s3_provider.is_protocol_ready(relation):
                self.logger.info("S3 client relation %s not initialised", relation.id)
                continue
            try:
                if self.context.s3.ready:
                    self.logger.info("Publishing object storage info to relation %s", relation.id)
                    self._publish(relation)
                else:
                    self._clear(relation)
            except PrematureDataAccessError:
                self.logger.warning("Premature data access on relation %s, deferring", relation.id)
                if event:
                    event.defer()

    def _connection_info(self) -> dict[str, Any]:
        """Return Polaris' own object storage info as published to clients."""
        s3 = self.context.s3
        return {
            "endpoint": s3.endpoint,
            "bucket": s3.bucket,
            "path": s3.path,
            "region": s3.region,
            "s3-uri-style": s3.uri_style,
            # Empty values must be "" and not [] as Juju databags only accept strings.
            "tls-ca-chain": s3.tls_ca_chain or "",
            "access-key": s3.access_key,
            "secret-key": s3.secret_key,
        }

    def _publish(self, relation: ops.Relation) -> None:
        """Publish Polaris' own object storage info, ignoring any client bucket/path request."""
        data = self._connection_info()
        # The lib annotates relation_id as str but looks the relation up by int id.
        self.s3_provider.set_storage_connection_info(relation.id, data)  # type: ignore[arg-type]

    def _clear(self, relation: ops.Relation) -> None:
        """Remove the S3 connection info previously published to a client relation."""
        # New clients never received anything: leave the relation stale.
        if not self.s3_provider.fetch_my_relation_field(relation.id, "bucket"):
            self.logger.info("Object storage relation not ready, nothing to publish")
            return

        self.logger.info(
            "Object storage relation gone, removing S3 info from relation %s", relation.id
        )
        plain_fields = [f for f in self._connection_info() if f not in S3_CATALOG_SECRET_FIELDS]
        # Two separate calls: the lib skips the secret removal when mixed with plain fields.
        self.s3_provider.delete_relation_data(relation.id, S3_CATALOG_SECRET_FIELDS)
        self.s3_provider.delete_relation_data(relation.id, plain_fields)
