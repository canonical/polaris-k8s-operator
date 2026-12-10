# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Polaris charm general event handlers."""

import secrets
from dataclasses import dataclass
from enum import Enum, auto

import ops
from data_platform_helpers.advanced_statuses.models import StatusObject
from data_platform_helpers.advanced_statuses.protocol import ManagerStatusProtocol
from data_platform_helpers.advanced_statuses.types import Scope
from pydantic import ValidationError

from config.charm import PolarisCharmConfig
from core.constants import (
    CONSOLE_CONTAINER_NAME,
    PEERS_RELATION_NAME,
    POLARIS_CONTAINER_NAME,
    RANDOM_KEY_SIZE,
    ROOT_PRINCIPAL_ID,
)
from core.context import Context
from core.logging import WithLogging
from core.workload.console import ConsoleWorkload
from core.workload.polaris import PolarisWorkload
from managers.console import ConsoleManager
from managers.polaris import PolarisManager

SYSTEM_USER_SECRET_LABEL = "system-user"


class _CharmStatuses:
    """Generic status objects related to the charm."""

    ACTIVE_IDLE = StatusObject(status="active", message="")
    POLARIS_NOT_RUNNING = StatusObject(status="waiting", message="Polaris is not serving requests")
    CONSOLE_NOT_RUNNING = StatusObject(
        status="waiting", message="Polaris Console is not serving requests"
    )
    ROTATING_ROOT_PRINCIPAL_CREDENTIALS = StatusObject(
        status="maintenance",
        message="Rotating Polaris root principal credentials",
        running="blocking",
    )
    SYSTEM_USER_SECRET_DOES_NOT_EXIST = StatusObject(
        status="blocked", message="Secret provided as system-user does not exist"
    )
    SYSTEM_USER_SECRET_INSUFFICIENT_PERMISSION = StatusObject(
        status="blocked",
        message="Secret provided as system-user has not been granted to the charm",
    )
    SYSTEM_USER_SECRET_INVALID = StatusObject(
        status="blocked", message="Secret provided as system-user has invalid content"
    )
    PENDING_ROOT_PRINCIPAL_CREDENTIALS_UPDATE = StatusObject(
        status="waiting",
        message="Waiting for metastore to update admin password",
    )
    WAITING_PEBBLE = StatusObject(status="maintenance", message="Waiting for Pebble")


CharmStatuses = _CharmStatuses()


class _ConfigStatuses:
    """Status objects related to config options."""

    @staticmethod
    def missing_config_parameters(fields: list[str]) -> StatusObject:
        """Missing configuration values."""
        fields_str = ", ".join(f"'{field}'" for field in fields)
        return StatusObject(
            status="blocked",
            message=f"Missing config(s): {fields_str}",
            action=f"Set config(s): {fields_str}",
        )

    @staticmethod
    def invalid_config_parameters(fields: list[str]) -> StatusObject:
        """Invalid configuration values."""
        fields_str = ", ".join(f"'{field}'" for field in fields)
        return StatusObject(
            status="blocked",
            message=f"Invalid config(s): {fields_str}",
            action=f"Fix invalid config(s): {fields_str}",
        )


ConfigStatuses = _ConfigStatuses()


@dataclass(frozen=True)
class SystemUserSecretValidated:
    """Validation result for the configured system-user secret."""

    configured: bool
    password: str | None = None
    status: StatusObject | None = None


class EnsureAdminCredentialsResult(Enum):
    """Possible outcomes when reconciling Polaris admin credentials."""

    APPLIED = auto()
    PENDING = auto()
    FAILED = auto()


class PolarisEvents(ops.Object, WithLogging, ManagerStatusProtocol):
    """Class implementing Polaris related event hooks."""

    def __init__(
        self,
        charm: ops.CharmBase,
        context: Context,
        polaris_workload: PolarisWorkload,
        console_workload: ConsoleWorkload,
    ) -> None:
        super().__init__(charm, "polaris")

        self.name = "polaris"
        self.state = context

        self.charm = charm
        self.context = context
        self.polaris_workload = polaris_workload
        self.console_workload = console_workload

        self.polaris_manager = PolarisManager(
            self.context, self.polaris_workload, is_leader=self.charm.unit.is_leader()
        )
        self.console_manager = ConsoleManager(self.context, self.console_workload)

        self.framework.observe(self.charm.on.config_changed, self._on_update)
        self.framework.observe(self.charm.on.update_status, self._on_update)
        self.framework.observe(self.charm.on.leader_elected, self._on_leader_elected)
        self.framework.observe(
            self.charm.on[CONSOLE_CONTAINER_NAME].pebble_ready,
            self._on_update,
        )
        self.framework.observe(
            self.charm.on[POLARIS_CONTAINER_NAME].pebble_ready,
            self._on_update,
        )
        self.framework.observe(
            self.charm.on[PEERS_RELATION_NAME].relation_created,
            self._on_update,
        )
        self.framework.observe(
            self.charm.on[PEERS_RELATION_NAME].relation_changed,
            self._on_update,
        )

        self.framework.observe(self.charm.on.secret_changed, self._on_secret_changed)

    def _configured_system_user_secret_id(self) -> str | None:
        """Return configured system-user secret id, if any."""
        if not self.context.validated_config:
            return None

        return self.context.validated_config.system_user

    def _get_system_user_secret_content(self) -> dict[str, str] | None:
        """Fetch configured system-user secret content and start tracking it."""
        secret_id = self._configured_system_user_secret_id()
        if not secret_id:
            return None

        try:
            secret = self.charm.model.get_secret(id=secret_id, label=SYSTEM_USER_SECRET_LABEL)
            return secret.get_content(refresh=True)
        except (ops.ModelError, ops.SecretNotFoundError) as e:
            self.logger.error("Could not access secret %s: %s", secret_id, e)
            raise

    def _admin_password_from_secret_content(self, content: dict[str, str] | None) -> str | None:
        """Extract admin password from system-user secret content."""
        if not content:
            return None

        if not (password := content.get(ROOT_PRINCIPAL_ID)):
            self.logger.error("Password for user %s not found in secret", ROOT_PRINCIPAL_ID)
            return None

        return password

    def _validate_system_user_secret(self) -> SystemUserSecretValidated:
        """Validate the configured system-user secret and extract its password."""
        if not self._configured_system_user_secret_id():
            return SystemUserSecretValidated(configured=False)

        try:
            content = self._get_system_user_secret_content()
        except ops.SecretNotFoundError:
            return SystemUserSecretValidated(
                configured=True,
                status=CharmStatuses.SYSTEM_USER_SECRET_DOES_NOT_EXIST,
            )
        except ops.ModelError:
            return SystemUserSecretValidated(
                configured=True,
                status=CharmStatuses.SYSTEM_USER_SECRET_INSUFFICIENT_PERMISSION,
            )

        password = self._admin_password_from_secret_content(content)
        if not password:
            return SystemUserSecretValidated(
                configured=True,
                status=CharmStatuses.SYSTEM_USER_SECRET_INVALID,
            )

        return SystemUserSecretValidated(configured=True, password=password)

    def _rotate_admin_password(self, current_password: str, new_password: str) -> bool:
        """Rotate root principal credentials through Polaris management API."""
        getattr(self.charm, "status").set_running_status(
            CharmStatuses.ROTATING_ROOT_PRINCIPAL_CREDENTIALS,
            scope="app",
        )
        try:
            self.polaris_manager.reset_root_principal_credentials(current_password, new_password)
        except Exception:
            self.logger.exception("Failed to rotate Polaris root principal credentials")
            return False
        return True

    def _has_pending_admin_password_update(self) -> bool:
        """Return whether a configured admin password change is pending application."""
        if not self.charm.unit.is_leader():
            return False

        system_user = self._validate_system_user_secret()
        if system_user.status or not system_user.password:
            return False

        cluster = self.context.cluster
        return bool(cluster.admin_password) and cluster.admin_password != system_user.password

    def _ensure_admin_credentials(self) -> EnsureAdminCredentialsResult:
        """Ensure leader-owned root principal credentials are set."""
        if not self.charm.unit.is_leader():
            return EnsureAdminCredentialsResult.APPLIED

        system_user = self._validate_system_user_secret()
        if system_user.status:
            self.logger.error(system_user.status.message)
            return EnsureAdminCredentialsResult.FAILED

        cluster = self.context.cluster
        admin_password = (
            system_user.password or cluster.admin_password or secrets.token_hex(RANDOM_KEY_SIZE)
        )

        if cluster.admin_password == admin_password:
            return EnsureAdminCredentialsResult.APPLIED

        if not cluster.admin_password:
            cluster.set_admin_password(admin_password)
            cluster.increment_epoch()
            return EnsureAdminCredentialsResult.APPLIED

        if not cluster.metastore_bootstrapped:
            self.logger.info(
                "Waiting to update Polaris root principal credentials"
                " until metastore is bootstrapped"
            )
            return EnsureAdminCredentialsResult.PENDING

        if not self._rotate_admin_password(cluster.admin_password, admin_password):
            return EnsureAdminCredentialsResult.FAILED

        cluster.set_admin_password(admin_password)
        cluster.increment_epoch()
        return EnsureAdminCredentialsResult.APPLIED

    def _ensure_token_broker_key(self) -> None:
        """Ensure leader-owned token broker key is set."""
        if not self.charm.unit.is_leader():
            return

        cluster = self.context.cluster
        shared_key = cluster.shared_key or secrets.token_hex(RANDOM_KEY_SIZE)
        if cluster.shared_key != shared_key:
            cluster.set_shared_key(shared_key)

    def _ensure_charm_admin_key(self) -> None:
        """Ensure the leader-owned private key for signing the charm's JWTs with is set."""
        if not self.charm.unit.is_leader():
            return

        cluster = self.context.cluster
        if cluster.charm_admin_private_key:
            return

        self.logger.info("Generating the charm admin key pair")
        cluster.set_charm_admin_private_key(self.polaris_manager.generate_private_key())
        # Creating a secret does not change the databag: bump the epoch to notify other units.
        cluster.increment_epoch()

    def reconcile(self, event: ops.EventBase) -> None:
        """Reconcile peer state and local workload configuration."""
        if not self.context.cluster.relation:
            self.logger.info("Peer relation not ready")
            event.defer()
            return

        if not self.polaris_workload.ready or not self.console_workload.ready:
            self.logger.info("Workload not ready")
            event.defer()
            return

        self.console_manager.update()

        ensure_admin_credentials_result = self._ensure_admin_credentials()
        if ensure_admin_credentials_result is EnsureAdminCredentialsResult.FAILED:
            return

        self._ensure_token_broker_key()
        self._ensure_charm_admin_key()
        self.polaris_manager.update()

        if ensure_admin_credentials_result is EnsureAdminCredentialsResult.PENDING:
            ensure_admin_credentials_result = self._ensure_admin_credentials()
            if ensure_admin_credentials_result is EnsureAdminCredentialsResult.FAILED:
                return
            if ensure_admin_credentials_result is EnsureAdminCredentialsResult.PENDING:
                event.defer()

    def _on_update(self, event: ops.EventBase) -> None:
        """Handle events that may require reconciling workload configuration."""
        self.reconcile(event)

    def _on_leader_elected(self, event: ops.LeaderElectedEvent) -> None:
        """Handle the leader-elected event."""
        self.charm.unit.set_workload_version(self.polaris_workload.get_workload_version())
        self.reconcile(event)

    def _is_configured_system_user_secret(self, secret: ops.Secret) -> bool:
        """Return whether the given secret is the configured system-user secret."""
        secret_id = self._configured_system_user_secret_id()
        if not secret_id:
            return False

        if secret.label == SYSTEM_USER_SECRET_LABEL:
            return True

        short_secret_id = secret_id.removeprefix("secret:")
        return secret.id == secret_id or secret.unique_identifier == short_secret_id

    def _on_secret_changed(self, event: ops.SecretChangedEvent) -> None:
        """Handle the secret_changed event."""
        if not self.charm.unit.is_leader():
            return

        if not self._is_configured_system_user_secret(event.secret):
            return

        self.logger.info("Dealing with system-user secret update")
        try:
            content = event.secret.get_content(refresh=True)
        except (ops.ModelError, ops.SecretNotFoundError) as e:
            self.logger.error("Could not access updated secret: %s", e)
            raise

        if not self._admin_password_from_secret_content(content):
            # Status collection will surface SYSTEM_USER_SECRET_INVALID.
            return

        self.reconcile(event)

    def get_statuses(self, scope: Scope, recompute: bool = False) -> list[StatusObject]:
        """Return the list of statuses for this component."""
        # In this event handler, we specifically check for charm configuration errors
        raw_config = self.charm.config
        status_list = []
        try:
            PolarisCharmConfig.model_validate(raw_config)
        except ValidationError as ex:
            self.logger.warning(str(ex))
            missing = [str(error["loc"][0]) for error in ex.errors() if error["type"] == "missing"]
            invalid = [str(error["loc"][0]) for error in ex.errors() if error["type"] != "missing"]

            if missing:
                status_list.append(ConfigStatuses.missing_config_parameters(fields=missing))
            if invalid:
                status_list.append(ConfigStatuses.invalid_config_parameters(fields=invalid))
        else:
            if self.charm.unit.is_leader() and (
                system_user_status := self._validate_system_user_secret().status
            ):
                status_list.append(system_user_status)
            elif self._has_pending_admin_password_update():
                status_list.append(CharmStatuses.PENDING_ROOT_PRINCIPAL_CREDENTIALS_UPDATE)

        if not self.polaris_workload.ready:
            status_list.append(CharmStatuses.WAITING_PEBBLE)

        return status_list or [CharmStatuses.ACTIVE_IDLE]
