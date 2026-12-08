# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from pathlib import Path

import jubilant
import yaml

from .helpers import S3Info, set_s3_credentials
from .supporting_charms import SingleVariantCharmVersion

logger = logging.getLogger(__name__)

METADATA = yaml.safe_load(Path("metadata.yaml").read_text())
APP_NAME = METADATA["name"]
CLIENT_APP_NAME = "client"

S3_REQUIRER_ENDPOINT = f"{APP_NAME}:s3-credentials"
S3_CATALOG_ENDPOINT = f"{APP_NAME}:s3-catalog"


def test_deploy(
    juju: jubilant.Juju,
    polaris_charm: Path,
    metastore: SingleVariantCharmVersion,
    s3: SingleVariantCharmVersion,
    s3_credentials: S3Info,
) -> None:
    """Deploy Polaris with its mandatory integrations."""
    resources = {
        "polaris-image": METADATA["resources"]["polaris-image"]["upstream-source"],
        "polaris-console-image": METADATA["resources"]["polaris-console-image"]["upstream-source"],
    }
    juju.deploy(polaris_charm, app=APP_NAME, resources=resources)

    juju.deploy(**s3.to_dict())
    juju.config(
        s3.app,
        {
            "bucket": s3_credentials["bucket"],
            "path": s3_credentials["path"],
            "endpoint": s3_credentials["endpoint"],
            "region": s3_credentials["region"],
        },
    )
    set_s3_credentials(
        juju,
        s3.app,
        s3_credentials["access_key"],
        s3_credentials["secret_key"],
    )
    juju.deploy(**metastore.to_dict())

    logger.info("Waiting for s3-integrator and metastore to be active...")
    juju.wait(lambda status: jubilant.all_active(status, s3.app, metastore.app), delay=15)

    juju.integrate(S3_REQUIRER_ENDPOINT, s3.app)
    juju.integrate(f"{APP_NAME}:metastore", metastore.app)

    logger.info("Waiting for Polaris to be active...")
    juju.wait(lambda status: jubilant.all_active(status, APP_NAME), delay=15)


def test_integrate_client(juju: jubilant.Juju, client_charm: Path) -> None:
    """Integrate a client charm with the object storage Polaris shares."""
    juju.deploy(client_charm, app=CLIENT_APP_NAME)
    juju.integrate(f"{CLIENT_APP_NAME}:s3-credentials", S3_CATALOG_ENDPOINT)

    logger.info("Waiting for the client to receive the object storage information...")
    juju.wait(lambda status: jubilant.all_active(status, CLIENT_APP_NAME), delay=5)


def test_client_can_access_object_storage(juju: jubilant.Juju, s3_credentials: S3Info) -> None:
    """Access the bucket from the client, using nothing but the integration data."""
    task = juju.run(f"{CLIENT_APP_NAME}/0", "test-s3")

    assert task.results["bucket"] == s3_credentials["bucket"]
    assert task.results["key"].startswith(f"{s3_credentials['path']}/")
    assert task.results["content"] == f"Hello from {CLIENT_APP_NAME}"
    assert task.results["listed"] == "True"


def test_client_is_cleared_when_object_storage_is_gone(
    juju: jubilant.Juju, s3: SingleVariantCharmVersion
) -> None:
    """Remove the object storage information from the client when Polaris loses its own."""
    juju.remove_relation(S3_REQUIRER_ENDPOINT, s3.app)

    logger.info("Waiting for the client to lose the object storage information...")
    juju.wait(lambda status: jubilant.all_waiting(status, CLIENT_APP_NAME), delay=5)


def test_client_is_served_again_when_object_storage_returns(
    juju: jubilant.Juju, s3: SingleVariantCharmVersion
) -> None:
    """Publish the object storage information again to the existing client."""
    juju.integrate(S3_REQUIRER_ENDPOINT, s3.app)

    logger.info("Waiting for Polaris and the client to be active...")
    juju.wait(lambda status: jubilant.all_active(status, APP_NAME, CLIENT_APP_NAME), delay=5)

    task = juju.run(f"{CLIENT_APP_NAME}/0", "test-s3")
    assert task.results["content"] == f"Hello from {CLIENT_APP_NAME}"
