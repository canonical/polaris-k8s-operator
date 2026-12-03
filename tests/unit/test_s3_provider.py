# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
from dataclasses import replace

from ops.testing import Container, Context, Relation, State

from charm import PolarisK8sCharm

PUBLISHED_FIELDS = ["endpoint", "bucket", "path", "region"]
CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIBtest-certificate
-----END CERTIFICATE-----"""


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
    assert data["endpoint"] == "https://s3.endpoint"
    assert data["bucket"] == "my-bucket"
    assert data["path"] == "spark-events"
    assert data["region"] == "us-east-1"
    assert "access-key" not in data
    assert "secret-key" not in data
    assert _published_secret_content(out) == {
        "access-key": "access-key",
        "secret-key": "secret-key",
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
    assert data["bucket"] == "my-bucket"
    assert data["path"] == "spark-events"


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
        remote_app_data=dict(s3_relation.remote_app_data) | {"tls-ca-chain": CERTIFICATE},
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
    assert json.loads(data["tls-ca-chain"]) == [CERTIFICATE]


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


def test_s3_catalog_skips_client_not_initialised(
    polaris_context: Context[PolarisK8sCharm],
    polaris_container: Container,
    console_container: Container,
    s3_relation: Relation,
    s3_catalog_relation: Relation,
) -> None:
    # Given
    s3_catalog_relation = replace(s3_catalog_relation, remote_app_data={})
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[s3_relation, s3_catalog_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(s3_relation), state)

    # Then
    data = out.get_relation(s3_catalog_relation.id).local_app_data
    assert not any(field in data for field in PUBLISHED_FIELDS)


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
