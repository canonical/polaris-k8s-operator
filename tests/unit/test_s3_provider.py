# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import logging
from dataclasses import replace

import pytest
from ops.testing import Container, Context, Relation, State

from charm import PolarisK8sCharm
from core.constants import S3_CATALOG_RELATION_NAME

PUBLISHED_FIELDS = ["endpoint", "bucket", "path", "region"]
CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIBtest-certificate
-----END CERTIFICATE-----"""


def _error_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the error messages logged during the test."""
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def _published_secret_content(state: State) -> dict[str, str] | None:
    """Return the content of the secret holding the keys published to the clients, if any."""
    for secret in state.secrets:
        if "access-key" in (secret.latest_content or {}):
            return secret.latest_content
    return None


def test_s3_catalog_publishes_polaris_object_storage(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_catalog_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    s3_relation_info = s3_relation.remote_app_data
    assert data["endpoint"] == s3_relation_info["endpoint"]
    assert data["bucket"] == s3_relation_info["bucket"]
    assert data["path"] == s3_relation_info["path"]
    assert data["region"] == s3_relation_info["region"]
    assert "access-key" not in data
    assert "secret-key" not in data
    assert _published_secret_content(out) == {
        "access-key": s3_relation_info["access-key"],
        "secret-key": s3_relation_info["secret-key"],
    }


def test_s3_catalog_ignores_client_bucket_request(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    s3_catalog_relation = replace(
        s3_catalog_relation,
        remote_app_data=dict(s3_catalog_relation.remote_app_data)
        | {"bucket": "client-bucket", "path": "client-path"},
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_catalog_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert data["bucket"] == s3_relation.remote_app_data["bucket"]
    assert data["path"] == s3_relation.remote_app_data["path"]


def test_s3_catalog_forwards_tls_ca_chain(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    s3_relation = replace(
        s3_relation,
        remote_app_data=dict(s3_relation.remote_app_data)
        | {"tls-ca-chain": json.dumps([CERTIFICATE])},
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_catalog_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert data["tls-ca-chain"] == s3_relation.remote_app_data["tls-ca-chain"]


def test_s3_catalog_non_leader_publishes_nothing(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=False,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert not any(field in data for field in PUBLISHED_FIELDS)
    assert _published_secret_content(out) is None


def test_s3_catalog_new_client_without_object_storage_gets_nothing(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_catalog_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert not any(field in data for field in PUBLISHED_FIELDS)
    assert _published_secret_content(out) is None


def test_s3_catalog_publishes_to_all_clients_when_object_storage_arrives(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    other_client = Relation(
        endpoint=S3_CATALOG_RELATION_NAME,
        interface="s3",
        remote_app_name="other-client",
        remote_app_data=dict(s3_catalog_relation.remote_app_data),
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation, other_client],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_relation), state)

    # Then
    for client in (s3_catalog_relation, other_client):
        data = out.get_relation(client.id).local_app_data
        assert data["bucket"] == s3_relation.remote_app_data["bucket"]
        assert any(field.startswith("secret-") for field in data)


def test_s3_catalog_skips_client_not_initialised(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    uninitialised_client = Relation(
        endpoint=S3_CATALOG_RELATION_NAME, interface="s3", remote_app_name="other-client"
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, uninitialised_client, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_catalog_relation), state)

    # Then
    data = out.get_relation(uninitialised_client.id).local_app_data
    published = out.get_relation(s3_catalog_relation.id).local_app_data
    assert not any(field in data for field in PUBLISHED_FIELDS)
    assert published["bucket"] == s3_relation.remote_app_data["bucket"]
    assert not out.deferred


def test_s3_catalog_republishes_when_object_storage_changes(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )
    published = polaris_context.run(
        polaris_context.on.relation_changed(s3_catalog_relation), state
    )
    s3_relation = replace(
        published.get_relation(s3_relation.id),
        remote_app_data=dict(s3_relation.remote_app_data)
        | {"endpoint": "https://new.endpoint", "secret-key": "new-secret-key"},
    )
    state = replace(
        published,
        relations=[s3_relation, published.get_relation(s3_catalog_relation.id)],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert data["endpoint"] == "https://new.endpoint"
    assert _published_secret_content(out) == {
        "access-key": "access-key",
        "secret-key": "new-secret-key",
    }


def test_s3_catalog_removes_fields_dropped_by_object_storage(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    s3_relation = replace(
        s3_relation,
        remote_app_data=dict(s3_relation.remote_app_data)
        | {"tls-ca-chain": json.dumps([CERTIFICATE])},
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )
    published = polaris_context.run(
        polaris_context.on.relation_changed(s3_catalog_relation), state
    )
    assert {"path", "tls-ca-chain"} <= published.get_relation(
        s3_catalog_relation.id
    ).local_app_data.keys()
    s3_relation = replace(
        published.get_relation(s3_relation.id),
        remote_app_data={
            key: value
            for key, value in s3_relation.remote_app_data.items()
            if key not in ("path", "tls-ca-chain")
        },
    )
    state = replace(
        published,
        relations=[s3_relation, published.get_relation(s3_catalog_relation.id)],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert "path" not in data
    assert "tls-ca-chain" not in data
    assert data["bucket"] == s3_relation.remote_app_data["bucket"]


def test_s3_catalog_wipes_existing_client_when_object_storage_is_gone(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )
    published = polaris_context.run(
        polaris_context.on.relation_changed(s3_catalog_relation), state
    )
    assert "bucket" in published.get_relation(s3_catalog_relation.id).local_app_data

    # When
    out = polaris_context.run(
        polaris_context.on.relation_broken(published.get_relation(s3_relation.id)), published
    )

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert not any(field in data for field in PUBLISHED_FIELDS)
    assert not any(field.startswith("secret-") for field in data)
    assert _published_secret_content(out) is None


def test_s3_catalog_removes_client_secret_when_relation_is_removed(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )
    published = polaris_context.run(
        polaris_context.on.relation_changed(s3_catalog_relation), state
    )
    assert _published_secret_content(published) is not None

    # When
    out = polaris_context.run(
        polaris_context.on.relation_broken(published.get_relation(s3_catalog_relation.id)),
        published,
    )

    # Then
    assert _published_secret_content(out) is None
