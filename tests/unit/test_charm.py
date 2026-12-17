# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, Mock, PropertyMock, patch

import ops
import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from ops.pebble import ServiceStatus
from ops.testing import Container, Context, Mount, PeerRelation, Relation, Secret, State, TCPPort

from charm import PolarisK8sCharm
from core.constants import (
    ADDITIONAL_CA_CERTIFICATE,
    CHARM_ADMIN_KEY_SECRET_LABEL_SUFFIX,
    CHARM_ADMIN_PUBLIC_KEY,
    CONSOLE_PORT,
    CONSOLE_TLS_CERTIFICATE,
    CONSOLE_TLS_PORT,
    CONSOLE_TLS_PRIVATE_KEY,
    OBJECT_STORAGE_CERTIFICATE,
    PEERS_RELATION_NAME,
    POLARIS_APPLICATION_PROPERTIES,
    POLARIS_CONTAINER_NAME,
    POLARIS_SERVICE_NAME,
    RANDOM_KEY_SIZE,
    ROOT_PRINCIPAL_ID,
    SYMMETRIC_KEY,
    SYSTEM_USER_SECRET_LABEL_SUFFIX,
)
from core.models import REQUIRED_S3_PARAMETERS
from core.workload.polaris import PolarisWorkload
from events.metastore import MetastoreStatuses
from events.polaris import (
    SYSTEM_USER_PRIVATE_KEY_SECRET_LABEL,
    SYSTEM_USER_SECRET_LABEL,
    CharmStatuses,
)
from events.s3_requirer import ObjectStorageStatuses
from events.tls import TLSStatuses
from managers.polaris import PolarisManager

CONFIG = yaml.safe_load(Path("./config.yaml").read_text())
ACTIONS = yaml.safe_load(Path("./actions.yaml").read_text())
METADATA = yaml.safe_load(Path("./metadata.yaml").read_text())

USER_SECRET_ID = "secret:abcdefghijklmnopqrst"
PRIVATE_KEY_SECRET_ID = "secret:0123456789abcdefghij"
USER_PASSWORD = "supers3cr3t"
UPDATED_USER_PASSWORD = "s3cr3t"
INTERNAL_SYSTEM_USER_SECRET_LABEL = (
    f"{PEERS_RELATION_NAME}.polaris-k8s.app.{SYSTEM_USER_SECRET_LABEL_SUFFIX}"
)
CHARM_ADMIN_KEY_SECRET_LABEL = (
    f"{PEERS_RELATION_NAME}.polaris-k8s.app.{CHARM_ADMIN_KEY_SECRET_LABEL_SUFFIX}"
)
CERTIFICATE_1 = """-----BEGIN CERTIFICATE-----
MIIBtest-certificate-1
-----END CERTIFICATE-----"""


@pytest.fixture(autouse=True)
def mock_psycopg_connect():
    """Intercept all psycopg.connect calls and simulate a valid connection context.

    Note: Added for Polaris 1.8.0 support. 1.8.0+ requires the schema to exist in the
    database before we bootstrap Polaris. The charm takes care of it, but it is a bit
    annoying to patch all test functions to mock the connection to the database.
    Therefore, this fixture takes care of it for us.
    """
    with patch("psycopg.connect") as mock_connect:
        # Mock connection and cursor objects
        mock_conn = MagicMock()
        mock_cursor = MagicMock()

        # Handle context managers: `with psycopg.connect(...) as conn:`
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_connect.return_value.__exit__.return_value = None

        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_conn.cursor.return_value.__exit__.return_value = None

        yield mock_connect


def _bootstrap_credentials_line(config: str) -> str:
    for line in config.splitlines():
        if line.startswith("polaris.bootstrap.credentials="):
            return line
    raise AssertionError("polaris.bootstrap.credentials not found")


def test_start_polaris_missing_metastore_relation(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert MetastoreStatuses.METASTORE_RELATION_MISSING.message == out.unit_status.message


def test_start_polaris_missing_object_storage(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
) -> None:
    # Given
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert ObjectStorageStatuses.OBJECT_STORAGE_RELATION_MISSING.message == out.unit_status.message


def test_polaris_missing_metastore_data(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    metastore_relation = replace(metastore_relation, remote_app_data={})
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert MetastoreStatuses.METASTORE_NOT_READY.message in out.unit_status.message


def test_polaris_missing_metastore_schema(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    mock_psycopg_connect: Mock,
) -> None:
    """Test that the charm properly reports a missing schema.

    The other tests automatically apply the mock_psycopg_connect fixture, this test
    specifically requires it so we can modify the side effect to mimic an issue with the
    schema creation.
    """
    # Given
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )
    mock_psycopg_connect.side_effect = psycopg.errors.InsufficientPrivilege("permission denied")

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert MetastoreStatuses.METASTORE_NO_SCHEMA.message == out.unit_status.message


def test_polaris_missing_object_storage_data(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    s3_relation = replace(s3_relation, remote_app_data={})
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert (
        ObjectStorageStatuses.missing_parameters(REQUIRED_S3_PARAMETERS).message
        == out.unit_status.message
    )


def test_polaris_missing_region_s3(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_container = Container(
        name=polaris_container.name,
        can_connect=polaris_container.can_connect,
        mounts=polaris_container.mounts,
        execs=polaris_container.execs,
        service_statuses={next(iter(polaris_container.service_statuses)): ServiceStatus.INACTIVE},
        layers=polaris_container.layers,
    )
    s3_relation = replace(
        s3_relation,
        remote_app_data={
            "access-key": "access-key",
            "bucket": "my-bucket",
            "data": '{"bucket": "catalog"}',
            "endpoint": "https://s3.endpoint",
            "path": "spark-events",
            "secret-key": "secret-key",
        },
    )
    state = State(
        config={},
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.install(), state)

    # Then
    assert out.unit_status.message.startswith("Missing object storage parameter(s): 'region'"[:40])
    assert "status-detail" in out.unit_status.message


def test_bare_leader_deployment_writes_config_with_random_password(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    state = State(
        config={},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.pebble_ready(polaris_container), state)

    # Then
    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()
    credentials = _bootstrap_credentials_line(config)
    password = credentials.rsplit(",", maxsplit=1)[1]

    assert credentials.startswith(f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},")
    assert password
    assert len(password) == RANDOM_KEY_SIZE * 2
    assert "polaris.authentication.token-broker.type=symmetric-key" in config
    assert (tmp_path / Path(SYMMETRIC_KEY).name).read_text()

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("shared-key")
    # Note: we do not really care about the actual number, what matters is that
    # it changes so that non-leader units get notified to check the secret.
    assert relation.local_app_data.get("epoch") == "3"


def test_config_changed_uses_configured_system_user_secret(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: USER_PASSWORD},
        id=USER_SECRET_ID,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()

    assert f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},{USER_PASSWORD}" in config
    assert out.get_secret(id=USER_SECRET_ID).label == SYSTEM_USER_SECRET_LABEL

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "3"


def test_config_changed_switches_from_random_password_to_user_secret(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    initial_state = State(
        config={},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )
    initial_out = polaris_context.run(
        polaris_context.on.pebble_ready(polaris_container),
        initial_state,
    )
    initial_config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()
    initial_password = _bootstrap_credentials_line(initial_config).rsplit(",", maxsplit=1)[1]

    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: USER_PASSWORD},
        id=USER_SECRET_ID,
    )
    configured_state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        relations=initial_out.relations,
        containers=initial_out.containers,
        secrets=[*initial_out.secrets, user_secret],
    )

    # When
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials"
    ) as patched_creds_rotation:
        out = polaris_context.run(polaris_context.on.config_changed(), configured_state)

        # Then
        assert patched_creds_rotation.called

    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()

    assert initial_password
    assert initial_password != USER_PASSWORD
    assert f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},{USER_PASSWORD}" in config

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "4"


def test_secret_changed_updates_leader_config_and_epoch(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation, local_app_data={"metastore_bootstrapped": "true"}
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: USER_PASSWORD},
        latest_content={ROOT_PRINCIPAL_ID: UPDATED_USER_PASSWORD},
        id=USER_SECRET_ID,
        label=SYSTEM_USER_SECRET_LABEL,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[internal_secret, user_secret],
    )

    # When
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials"
    ) as patched_creds_rotation:
        out = polaris_context.run(polaris_context.on.secret_changed(user_secret), state)

        # Then
        assert patched_creds_rotation.called

    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()

    assert (
        f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},{UPDATED_USER_PASSWORD}"
        in config
    )

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "3"


def test_secret_changed_applies_password_update_after_bootstrap(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={
            "shared-key": "shared-key-value",
            "epoch": "2",
            "metastore_bootstrapped": "false",
        },
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: USER_PASSWORD},
        latest_content={ROOT_PRINCIPAL_ID: UPDATED_USER_PASSWORD},
        id=USER_SECRET_ID,
        label=SYSTEM_USER_SECRET_LABEL,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[internal_secret, user_secret],
    )

    # When
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials"
    ) as patched_creds_rotation:
        out = polaris_context.run(polaris_context.on.secret_changed(user_secret), state)

    # Then
    assert patched_creds_rotation.called
    assert len(out.deferred) == 0

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "4"
    assert relation.local_app_data.get("metastore-bootstrapped") == "true"


def test_config_changed_applies_password_update_after_bootstrap(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={
            "shared-key": "shared-key-value",
            "epoch": "2",
            "metastore_bootstrapped": "false",
        },
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: UPDATED_USER_PASSWORD},
        id=USER_SECRET_ID,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[internal_secret, user_secret],
    )

    # When
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials"
    ) as patched_creds_rotation:
        out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert patched_creds_rotation.called
    assert len(out.deferred) == 0

    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "4"
    assert relation.local_app_data.get("metastore-bootstrapped") == "true"


def test_failed_password_rotation_keeps_state_and_is_retried_on_next_event(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    # Scenario state uses the Python field name here; the peer databag is serialized with dashes.
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={
            "shared-key": "shared-key-value",
            "epoch": "2",
            "metastore_bootstrapped": "true",
        },
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: UPDATED_USER_PASSWORD},
        id=USER_SECRET_ID,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[internal_secret, user_secret],
    )

    # When the rotation fails, the effective password must remain unchanged
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials",
        side_effect=Exception("boom"),
    ) as patched_creds_rotation:
        failed_out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert patched_creds_rotation.called
    relation = failed_out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "2"
    assert (
        failed_out.unit_status.message
        == CharmStatuses.PENDING_ROOT_PRINCIPAL_CREDENTIALS_UPDATE.message
    )

    # When the next event comes in, the rotation is retried
    with patch(
        "managers.polaris.PolarisManager.reset_root_principal_credentials"
    ) as patched_creds_rotation_retry:
        out = polaris_context.run(polaris_context.on.update_status(), failed_out)

    # Then
    assert patched_creds_rotation_retry.called
    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "4"
    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()
    assert (
        f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},{UPDATED_USER_PASSWORD}"
        in config
    )


def test_pending_password_rotation_is_deferred_when_bootstrap_fails(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={
            "shared-key": "shared-key-value",
            "epoch": "2",
            "metastore_bootstrapped": "false",
        },
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {ROOT_PRINCIPAL_ID: UPDATED_USER_PASSWORD},
        id=USER_SECRET_ID,
        label=SYSTEM_USER_SECRET_LABEL,
    )
    initial_state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[internal_secret, user_secret],
    )

    # When
    with (
        patch(
            "managers.polaris.PolarisManager.reset_root_principal_credentials"
        ) as patched_creds_rotation,
        patch(
            "core.workload.polaris.PolarisWorkload.bootstrap_metastore",
            side_effect=ops.pebble.ExecError(command=[], exit_code=1, stdout="", stderr="boom"),
        ),
    ):
        out = polaris_context.run(polaris_context.on.config_changed(), initial_state)

    # Then
    assert not patched_creds_rotation.called
    assert len(out.deferred) == 1
    assert out.deferred[0].name == "config_changed"
    assert out.deferred[0].observer == "_on_update"
    relation = out.get_relation(polaris_peers_relation)
    assert relation.local_app_data.get("epoch") == "3"
    assert relation.local_app_data.get("metastore-bootstrapped") != "true"
    assert (
        out.unit_status.message == CharmStatuses.PENDING_ROOT_PRINCIPAL_CREDENTIALS_UPDATE.message
    )


def test_leader_retries_bootstrap_when_metastore_already_marked_bootstrapped(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={"metastore_bootstrapped": "true"},
    )
    state = State(
        config={},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with patch(
        "core.workload.polaris.PolarisWorkload.bootstrap_metastore"
    ) as patched_bootstrap_metastore:
        polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert patched_bootstrap_metastore.called


def test_metastore_relation_broken_clears_bootstrap_state_and_stops_workload(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_peers_relation = replace(
        polaris_peers_relation,
        local_app_data={"metastore_bootstrapped": "true"},
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_broken(metastore_relation), state)

    # Then
    relation = out.get_relation(polaris_peers_relation)
    # Raw peer databag keys are dash-separated, unlike the Python field name above.
    assert not relation.local_app_data.get("metastore-bootstrapped")

    container = out.get_container(polaris_container.name)
    service = container.service_statuses[POLARIS_SERVICE_NAME]
    assert service == ServiceStatus.INACTIVE


def test_metastore_update_defers_when_workload_not_ready(
    console_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    polaris_container = Container(
        name=POLARIS_CONTAINER_NAME,
        can_connect=False,
        mounts={"polaris": Mount(location="/etc/polaris", source=tmp_path)},
        service_statuses={POLARIS_SERVICE_NAME: ServiceStatus.ACTIVE},
    )
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(metastore_relation), state)

    # Then
    assert len(out.deferred) == 1
    assert out.deferred[0].name == "database_created"
    assert out.deferred[0].observer == "_on_update"


def test_metastore_update_skips_when_metastore_not_ready(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    metastore_relation = replace(metastore_relation, remote_app_data={})
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with patch("managers.polaris.PolarisManager.update") as patched_update:
        out = polaris_context.run(polaris_context.on.relation_changed(metastore_relation), state)

    # Then
    assert not patched_update.called
    assert len(out.deferred) == 0


def test_configured_system_user_secret_not_found_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert out.unit_status.message == CharmStatuses.SYSTEM_USER_SECRET_DOES_NOT_EXIST.message


def test_configured_system_user_secret_without_grant_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with polaris_context(polaris_context.on.config_changed(), state) as manager:
        with patch.object(
            manager.charm.polaris_events,
            "_get_system_user_secret_content",
            side_effect=ops.ModelError("ERROR permission denied"),
        ):
            out = manager.run()

    # Then
    assert (
        out.unit_status.message == CharmStatuses.SYSTEM_USER_SECRET_INSUFFICIENT_PERMISSION.message
    )


def test_configured_system_user_secret_with_invalid_content_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    user_secret = Secret(
        {"invalid-key": USER_PASSWORD},
        id=USER_SECRET_ID,
    )
    state = State(
        config={"system-user": USER_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert out.unit_status.message == CharmStatuses.SYSTEM_USER_SECRET_INVALID.message


def test_tls_relation_without_certificate_sets_waiting_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    client_certificates_relation: Relation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[
            polaris_peers_relation,
            client_certificates_relation,
            metastore_relation,
            s3_relation,
        ],
    )

    # When
    out = polaris_context.run(
        polaris_context.on.relation_created(client_certificates_relation),
        state,
    )

    # Then
    assert out.unit_status.message == TLSStatuses.TLS_CERTIFICATE_NOT_READY.message


def test_console_pebble_ready_keeps_http_port_open(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.pebble_ready(console_container), state)

    # Then
    assert out.opened_ports == frozenset({TCPPort(CONSOLE_PORT)})


def test_tls_relation_with_certificate_writes_console_tls_assets(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    client_certificates_relation: Relation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[
            polaris_peers_relation,
            client_certificates_relation,
            metastore_relation,
            s3_relation,
        ],
    )

    # When
    with (
        patch("core.models.ConsoleTLS.ready", new_callable=PropertyMock, return_value=True),
        patch(
            "core.models.ConsoleTLS.certificate",
            new_callable=PropertyMock,
            return_value="certificate-pem",
        ),
        patch(
            "core.models.ConsoleTLS.private_key",
            new_callable=PropertyMock,
            return_value="private-key-pem",
        ),
    ):
        out = polaris_context.run(
            polaris_context.on.relation_created(client_certificates_relation),
            state,
        )

    # Then
    assert out.opened_ports == frozenset({TCPPort(CONSOLE_TLS_PORT)})
    assert (tmp_path / Path(CONSOLE_TLS_CERTIFICATE).name).read_text() == "certificate-pem"
    assert (tmp_path / Path(CONSOLE_TLS_PRIVATE_KEY).name).read_text() == "private-key-pem"


def test_tls_relation_broken_removes_console_tls_assets(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    client_certificates_relation: Relation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    (tmp_path / Path(CONSOLE_TLS_CERTIFICATE).name).write_text("certificate-pem")
    (tmp_path / Path(CONSOLE_TLS_PRIVATE_KEY).name).write_text("private-key-pem")
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[
            polaris_peers_relation,
            client_certificates_relation,
            metastore_relation,
            s3_relation,
        ],
    )

    # When
    out = polaris_context.run(
        polaris_context.on.relation_broken(client_certificates_relation),
        state,
    )

    # Then
    assert out.opened_ports == frozenset({TCPPort(CONSOLE_PORT)})
    assert not (tmp_path / Path(CONSOLE_TLS_CERTIFICATE).name).exists()
    assert not (tmp_path / Path(CONSOLE_TLS_PRIVATE_KEY).name).exists()


def test_non_leader_updates_config_from_internal_peer_secret_on_relation_changed(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    metastore_relation: Relation,
    s3_relation: Relation,
    charm_admin_private_key: str,
    tmp_path: Path,
) -> None:
    # Given
    relation = PeerRelation(
        endpoint=PEERS_RELATION_NAME,
        interface="polaris-peers",
        local_app_data={
            "shared-key": "shared-key-value",
            "epoch": "2",
        },
        peers_data={1: {}},
    )
    internal_secret = Secret(
        {"charmed-operator-password": UPDATED_USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    charm_admin_key_secret = Secret(
        {"charm-admin-private-key": charm_admin_private_key},
        label=CHARM_ADMIN_KEY_SECRET_LABEL,
        owner="app",
    )
    state = State(
        config={},
        leader=False,
        containers=[polaris_container, console_container],
        relations=[relation, metastore_relation, s3_relation],
        secrets=[internal_secret, charm_admin_key_secret],
    )

    # When
    polaris_context.run(polaris_context.on.relation_changed(relation), state)

    # Then
    config = (tmp_path / Path(POLARIS_APPLICATION_PROPERTIES).name).read_text()

    assert (
        f"polaris.bootstrap.credentials=POLARIS,{ROOT_PRINCIPAL_ID},{UPDATED_USER_PASSWORD}"
        in config
    )
    assert (tmp_path / Path(SYMMETRIC_KEY).name).read_text() == "shared-key-value"


def test_s3_reconciles_custom_ca_on_polaris_pebble_ready(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    s3_relation = replace(
        s3_relation,
        remote_app_data=dict(s3_relation.remote_app_data.items())
        | {"tls-ca-chain": CERTIFICATE_1},
    )
    state = State(
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with (
        patch("managers.polaris.PolarisManager.update"),
        patch(
            "managers.tls.TLSManager.ensure_certificates_imported", return_value=False
        ) as patched_import,
    ):
        polaris_context.run(polaris_context.on.pebble_ready(polaris_container), state)

    # Then
    patched_import.assert_any_call(
        [CERTIFICATE_1],
        "object-storage-ca",
        OBJECT_STORAGE_CERTIFICATE,
    )


def test_charm_reconciles_ca_on_polaris_pebble_ready_when_polaris_is_not_active(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    polaris_container = Container(
        name=polaris_container.name,
        can_connect=polaris_container.can_connect,
        mounts=polaris_container.mounts,
        execs=polaris_container.execs,
        service_statuses={next(iter(polaris_container.service_statuses)): ServiceStatus.INACTIVE},
        layers=polaris_container.layers,
    )
    state = State(
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with (
        patch("managers.polaris.PolarisManager.update"),
        patch.object(PolarisWorkload, "active", new_callable=PropertyMock, return_value=False),
        patch(
            "core.context.Context.additional_ca_certificates",
            new_callable=PropertyMock,
            return_value={CERTIFICATE_1},
        ),
        patch(
            "managers.tls.TLSManager.ensure_certificates_imported", return_value=False
        ) as patched_import,
    ):
        polaris_context.run(polaris_context.on.pebble_ready(polaris_container), state)

    # Then
    patched_import.assert_any_call(
        [CERTIFICATE_1],
        "additional-ca",
        ADDITIONAL_CA_CERTIFICATE,
    )


def _charm_admin_key_secrets(state: State) -> list[Secret]:
    """Return the secrets holding the charm admin private key."""
    return [secret for secret in state.secrets if secret.label == CHARM_ADMIN_KEY_SECRET_LABEL]


def _is_key_pair(public_key: str, private_key: str) -> bool:
    """Return whether a PEM encoded public key matches a PEM encoded private key."""
    public = serialization.load_pem_public_key(public_key.encode())
    private = serialization.load_pem_private_key(private_key.encode(), password=None)
    return public.public_numbers() == private.public_key().public_numbers()


def test_leader_generates_charm_admin_key(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.pebble_ready(polaris_container), state)

    # Then
    (secret,) = _charm_admin_key_secrets(out)
    assert secret.owner == "app"
    private_key = secret.latest_content["charm-admin-private-key"]
    public_key = (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).read_text()
    assert _is_key_pair(public_key, private_key)


def test_leader_reuses_existing_charm_admin_key(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )
    first = polaris_context.run(polaris_context.on.pebble_ready(polaris_container), state)
    (generated,) = _charm_admin_key_secrets(first)

    # When
    out = polaris_context.run(polaris_context.on.update_status(), first)

    # Then
    (reused,) = _charm_admin_key_secrets(out)
    assert reused.latest_content == generated.latest_content
    epoch = out.get_relation(polaris_peers_relation.id).local_app_data.get("epoch")
    assert epoch == first.get_relation(polaris_peers_relation.id).local_app_data.get("epoch")


def test_non_leader_writes_public_key_from_peer_secret(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    metastore_relation: Relation,
    s3_relation: Relation,
    charm_admin_private_key: str,
    tmp_path: Path,
) -> None:
    # Given
    relation = PeerRelation(
        endpoint=PEERS_RELATION_NAME,
        interface="polaris-peers",
        local_app_data={"shared-key": "shared-key-value", "epoch": "3"},
        peers_data={1: {}},
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    charm_admin_key_secret = Secret(
        {"charm-admin-private-key": charm_admin_private_key},
        label=CHARM_ADMIN_KEY_SECRET_LABEL,
        owner="app",
    )
    state = State(
        leader=False,
        containers=[polaris_container, console_container],
        relations=[relation, metastore_relation, s3_relation],
        secrets=[internal_secret, charm_admin_key_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(relation), state)

    # Then
    public_key = (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).read_text()
    assert _is_key_pair(public_key, charm_admin_private_key)
    (secret,) = _charm_admin_key_secrets(out)
    assert secret.latest_content == {"charm-admin-private-key": charm_admin_private_key}


def test_non_leader_does_not_generate_charm_admin_key(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    metastore_relation: Relation,
    s3_relation: Relation,
    tmp_path: Path,
) -> None:
    # Given
    relation = PeerRelation(
        endpoint=PEERS_RELATION_NAME,
        interface="polaris-peers",
        local_app_data={"shared-key": "shared-key-value", "epoch": "2"},
        peers_data={1: {}},
    )
    internal_secret = Secret(
        {"charmed-operator-password": USER_PASSWORD},
        label=INTERNAL_SYSTEM_USER_SECRET_LABEL,
        owner="app",
    )
    state = State(
        leader=False,
        containers=[polaris_container, console_container],
        relations=[relation, metastore_relation, s3_relation],
        secrets=[internal_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.relation_changed(relation), state)

    # Then
    assert not _charm_admin_key_secrets(out)
    assert not (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).exists()


def test_config_changed_uses_configured_private_key_secret(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    charm_admin_private_key: str,
    tmp_path: Path,
) -> None:
    # Given
    user_secret = Secret({"private-key": charm_admin_private_key}, id=PRIVATE_KEY_SECRET_ID)
    state = State(
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    (secret,) = _charm_admin_key_secrets(out)
    assert secret.latest_content["charm-admin-private-key"] == charm_admin_private_key
    public_key = (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).read_text()
    assert _is_key_pair(public_key, charm_admin_private_key)
    assert out.get_secret(id=PRIVATE_KEY_SECRET_ID).label == SYSTEM_USER_PRIVATE_KEY_SECRET_LABEL


def test_config_changed_switches_from_generated_to_user_private_key(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    charm_admin_private_key: str,
    tmp_path: Path,
) -> None:
    # Given
    initial_state = State(
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )
    initial_out = polaris_context.run(
        polaris_context.on.pebble_ready(polaris_container), initial_state
    )
    (generated,) = _charm_admin_key_secrets(initial_out)
    initial_epoch = initial_out.get_relation(polaris_peers_relation.id).local_app_data["epoch"]
    user_secret = Secret({"private-key": charm_admin_private_key}, id=PRIVATE_KEY_SECRET_ID)
    state = replace(
        initial_out,
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        secrets=[*initial_out.secrets, user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    (secret,) = _charm_admin_key_secrets(out)
    assert generated.latest_content["charm-admin-private-key"] != charm_admin_private_key
    assert secret.latest_content["charm-admin-private-key"] == charm_admin_private_key
    public_key = (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).read_text()
    assert _is_key_pair(public_key, charm_admin_private_key)
    epoch = out.get_relation(polaris_peers_relation.id).local_app_data["epoch"]
    assert int(epoch) == int(initial_epoch) + 1


def test_secret_changed_rotates_charm_admin_key(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    charm_admin_private_key: str,
    tmp_path: Path,
) -> None:
    # Given
    rotated_private_key = PolarisManager.generate_private_key()
    charm_admin_key_secret = Secret(
        {"charm-admin-private-key": charm_admin_private_key},
        label=CHARM_ADMIN_KEY_SECRET_LABEL,
        owner="app",
    )
    user_secret = Secret(
        {"private-key": charm_admin_private_key},
        latest_content={"private-key": rotated_private_key},
        id=PRIVATE_KEY_SECRET_ID,
        label=SYSTEM_USER_PRIVATE_KEY_SECRET_LABEL,
    )
    state = State(
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[charm_admin_key_secret, user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.secret_changed(user_secret), state)

    # Then
    (secret,) = _charm_admin_key_secrets(out)
    assert secret.latest_content["charm-admin-private-key"] == rotated_private_key
    public_key = (tmp_path / Path(CHARM_ADMIN_PUBLIC_KEY).name).read_text()
    assert _is_key_pair(public_key, rotated_private_key)


def test_configured_private_key_secret_not_found_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert (
        out.unit_status.message
        == CharmStatuses.SYSTEM_USER_PRIVATE_KEY_SECRET_DOES_NOT_EXIST.message
    )


def test_configured_private_key_secret_without_grant_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
) -> None:
    # Given
    state = State(
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
    )

    # When
    with polaris_context(polaris_context.on.config_changed(), state) as manager:
        with patch.object(
            manager.charm.polaris_events,
            "_get_private_key_secret_content",
            side_effect=ops.ModelError("ERROR permission denied"),
        ):
            out = manager.run()

    # Then
    assert (
        out.unit_status.message
        == CharmStatuses.SYSTEM_USER_PRIVATE_KEY_SECRET_INSUFFICIENT_PERMISSION.message
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param({"invalid-key": "value"}, id="missing-private-key"),
        pytest.param({"private-key": "not-a-pem-key"}, id="not-a-pem-key"),
    ],
)
def test_configured_private_key_secret_with_invalid_content_sets_blocked_status(
    console_container: Container,
    polaris_container: Container,
    polaris_context: Context[PolarisK8sCharm],
    polaris_peers_relation: PeerRelation,
    metastore_relation: Relation,
    s3_relation: Relation,
    content: dict[str, str],
) -> None:
    # Given
    user_secret = Secret(content, id=PRIVATE_KEY_SECRET_ID)
    state = State(
        config={"system-user-private-key": PRIVATE_KEY_SECRET_ID},
        leader=True,
        containers=[polaris_container, console_container],
        relations=[polaris_peers_relation, metastore_relation, s3_relation],
        secrets=[user_secret],
    )

    # When
    out = polaris_context.run(polaris_context.on.config_changed(), state)

    # Then
    assert out.unit_status.message == CharmStatuses.SYSTEM_USER_PRIVATE_KEY_SECRET_INVALID.message
    assert not _charm_admin_key_secrets(out)
