#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Minimal client charm, reference requirer of the Polaris client integration."""

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

import boto3
import ops
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from charmlibs.interfaces.oauth import ClientConfig, OAuthRequirer
from object_storage import S3Requirer

S3_RELATION_NAME = "s3-credentials"
REQUIRED_S3_FIELDS = ("endpoint", "bucket", "region", "access-key", "secret-key")
OAUTH_RELATION_NAME = "oauth"
OAUTH_CLIENT_CONFIG = ClientConfig(
    redirect_uri=None,
    scope="openid profile email",
    grant_types=["client_credentials"],
    token_endpoint_auth_method="client_secret_post",
)


class ClientCharm(ops.CharmBase):
    """Client of the Polaris integrations."""

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)

        self.s3_requirer = S3Requirer(self, S3_RELATION_NAME)
        self.oauth = OAuthRequirer(self, OAUTH_CLIENT_CONFIG, relation_name=OAUTH_RELATION_NAME)

        framework.observe(self.on.collect_unit_status, self._on_collect_unit_status)
        framework.observe(self.on.test_s3_action, self._on_test_s3_action)
        framework.observe(self.on.test_polaris_action, self._on_test_polaris_action)

    def _on_collect_unit_status(self, event: ops.CollectStatusEvent) -> None:
        """Report the status from the connection info currently in the relations.

        The status is recomputed on every hook, so we also notice the provider removing
        its data from a relation that still exists, which the S3 requirer does not report.
        """
        s3_relation = self.model.get_relation(S3_RELATION_NAME)
        oauth_relation = self.model.get_relation(OAUTH_RELATION_NAME)
        if not s3_relation and not oauth_relation:
            event.add_status(ops.BlockedStatus("Missing s3-credentials or oauth relation"))
        if s3_relation:
            info = self.s3_requirer.get_storage_connection_info()
            if missing := self._missing_s3_fields(info):
                event.add_status(ops.WaitingStatus(f"Waiting for S3 info: {', '.join(missing)}"))
        if oauth_relation and not self.oauth.is_client_created():
            event.add_status(ops.WaitingStatus("Waiting for OAuth client credentials"))
        event.add_status(ops.ActiveStatus())

    def _on_test_s3_action(self, event: ops.ActionEvent) -> None:
        """Handle the `test-s3` action."""
        info = self.s3_requirer.get_storage_connection_info()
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

    def _on_test_polaris_action(self, event: ops.ActionEvent) -> None:
        """Handle the `test-polaris` action."""
        provider = self.oauth.get_provider_info()
        if not provider or not provider.client_id or not provider.client_secret:
            event.fail("Missing OAuth client credentials")
            return

        # The identity platform's certificate is signed by a CA that is not shared over the
        # oauth relation, so this test client does not verify it.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        token_request = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": provider.client_id,
                "client_secret": provider.client_secret,
                "scope": OAUTH_CLIENT_CONFIG.scope,
            }
        ).encode()
        warehouse = urllib.parse.urlencode({"warehouse": event.params["catalog"]})
        config_request = urllib.request.Request(
            f"{event.params['url']}/api/catalog/v1/config?{warehouse}",
            headers={"Polaris-Realm": event.params["realm"]},
        )
        try:
            with urllib.request.urlopen(
                provider.token_endpoint, data=token_request, context=context, timeout=30
            ) as response:
                token = json.load(response)["access_token"]
            config_request.add_header("Authorization", f"Bearer {token}")
            with urllib.request.urlopen(config_request, timeout=30) as response:
                config = json.load(response)
        except urllib.error.URLError as e:
            event.fail(f"Polaris access failed: {e}")
            return

        event.set_results({"prefix": config["overrides"]["prefix"]})

    @staticmethod
    def _missing_s3_fields(info: dict[str, Any]) -> list[str]:
        """Return the mandatory connection fields missing from the relation."""
        return [field for field in REQUIRED_S3_FIELDS if not info.get(field)]


if __name__ == "__main__":  # pragma: nocover
    ops.main(ClientCharm)
