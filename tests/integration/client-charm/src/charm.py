#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Minimal client charm, reference requirer of the Polaris client integration."""

import uuid
from typing import Any

import boto3
import ops
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from object_storage import S3Requirer

S3_RELATION_NAME = "s3-credentials"
REQUIRED_S3_FIELDS = ("endpoint", "bucket", "region", "access-key", "secret-key")


class ClientCharm(ops.CharmBase):
    """Client of the Polaris integrations."""

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)

        self.s3_requirer = S3Requirer(self, S3_RELATION_NAME)

        framework.observe(self.on.collect_unit_status, self._on_collect_unit_status)
        framework.observe(self.on.test_s3_action, self._on_test_s3_action)

    def _on_collect_unit_status(self, event: ops.CollectStatusEvent) -> None:
        """Report the status from the connection info currently in the relation.

        The status is recomputed on every hook, so we also notice the provider removing
        its data from a relation that still exists, which the S3 requirer does not report.
        """
        if not self.model.get_relation(S3_RELATION_NAME):
            event.add_status(ops.BlockedStatus("Missing s3-credentials relation"))
            return
        if missing := self._missing_s3_fields(self._s3_info()):
            event.add_status(ops.WaitingStatus(f"Waiting for S3 info: {', '.join(missing)}"))
            return
        event.add_status(ops.ActiveStatus())

    def _on_test_s3_action(self, event: ops.ActionEvent) -> None:
        """Handle the `test-s3` action."""
        info = self._s3_info()
        if missing := self._missing_s3_fields(info):
            event.fail(f"Missing S3 connection info: {', '.join(missing)}")
            return

        bucket = info["bucket"]
        prefix = str(info.get("path", "")).strip("/")
        key = "/".join(filter(None, [prefix, f"client-charm-{uuid.uuid4().hex}.txt"]))
        content = f"Hello from {self.app.name}"

        # every argument comes from the relation only.
        client = boto3.client(
            "s3",
            endpoint_url=info["endpoint"],
            aws_access_key_id=info["access-key"],
            aws_secret_access_key=info["secret-key"],
            region_name=info["region"],
            # Path-style URLs (host/bucket/key) as microceph has no per-bucket sub-domains
            config=Config(s3={"addressing_style": "path"}),
        )
        try:
            client.put_object(Bucket=bucket, Key=key, Body=content.encode())
            listing = client.list_objects_v2(Bucket=bucket, Prefix=prefix)
            listed_keys = [obj["Key"] for obj in listing.get("Contents", [])]
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read().decode()
            client.delete_object(Bucket=bucket, Key=key)
        except (BotoCoreError, ClientError) as e:
            event.fail(f"S3 access failed: {e}")
            return

        event.set_results(
            {"bucket": bucket, "key": key, "listed": str(key in listed_keys), "content": body}
        )

    def _s3_info(self) -> dict[str, Any]:
        """Return the connection info found in the s3 relation."""
        return self.s3_requirer.get_storage_connection_info()

    @staticmethod
    def _missing_s3_fields(info: dict[str, Any]) -> list[str]:
        """Return the mandatory connection fields missing from the relation."""
        return [field for field in REQUIRED_S3_FIELDS if not info.get(field)]


if __name__ == "__main__":  # pragma: nocover
    ops.main(ClientCharm)
