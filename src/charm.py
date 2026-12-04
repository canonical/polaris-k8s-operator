#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Apache Polaris Kubernetes charm."""

import logging
import warnings
from typing import cast

from pydantic.warnings import UnsupportedFieldAttributeWarning

warnings.filterwarnings("ignore", category=UnsupportedFieldAttributeWarning)

import ops
from charms.grafana_k8s.v0.grafana_dashboard import GrafanaDashboardProvider
from charms.loki_k8s.v1.loki_push_api import LogForwarder
from charms.prometheus_k8s.v0.prometheus_scrape import MetricsEndpointProvider
from data_platform_helpers.advanced_statuses.handler import StatusHandler
from data_platform_helpers.advanced_statuses.models import StatusObject
from data_platform_helpers.advanced_statuses.protocol import ManagerStatusProtocol
from data_platform_helpers.advanced_statuses.types import Scope

from core.constants import (
    CONSOLE_CONTAINER_NAME,
    MONITORING_PORT,
    POLARIS_CONTAINER_NAME,
)
from core.context import Context
from core.workload.console import ConsoleWorkload
from core.workload.polaris import PolarisWorkload
from events.certificates_transfer import CertificatesTransferEvents
from events.ingress import IngressEvents
from events.metastore import MetastoreEvents
from events.oauth import OAuthEvents
from events.polaris import CharmStatuses, PolarisEvents
from events.s3_provider import S3ProviderEvents
from events.s3_requirer import S3RequirerEvents
from events.tls import TLSEvents
from protocols import CharmWithReconcile, CharmWithStatus

logger = logging.getLogger(__name__)


class PolarisWorkloadStatus(ManagerStatusProtocol):
    """Report generic low-priority Polaris workload statuses."""

    def __init__(
        self,
        context: Context,
        polaris_workload: PolarisWorkload,
        console_workload: ConsoleWorkload,
    ) -> None:
        self.name = "polaris-workload"
        self.state = context
        self.polaris_workload = polaris_workload
        self.console_workload = console_workload

    def get_statuses(self, scope: Scope, recompute: bool = False) -> list[StatusObject]:
        """Return low-priority workload statuses."""
        statuses: list[StatusObject] = []
        if not self.polaris_workload.active:
            statuses.append(CharmStatuses.POLARIS_NOT_RUNNING)

        if not self.console_workload.active:
            statuses.append(CharmStatuses.CONSOLE_NOT_RUNNING)
        return statuses


class PolarisK8sCharm(ops.CharmBase):
    """Manage Apache Polaris on Kubernetes."""

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)

        # Workloads
        self.polaris_workload = PolarisWorkload(
            container=self.unit.get_container(POLARIS_CONTAINER_NAME),
        )
        self.console_workload = ConsoleWorkload(
            container=self.unit.get_container(CONSOLE_CONTAINER_NAME),
        )

        # Context
        self.context = Context(self)

        # Events
        self.polaris_events = PolarisEvents(
            self, self.context, self.polaris_workload, self.console_workload
        )
        self.metastore_events = MetastoreEvents(self, self.context, self.polaris_workload)
        self.s3_requirer_events = S3RequirerEvents(
            cast(CharmWithStatus, self), self.context, self.polaris_workload
        )
        self.s3_provider_events = S3ProviderEvents(self, self.context)
        self.tls_events = TLSEvents(
            cast(CharmWithReconcile, self), self.context, self.console_workload
        )
        self.ingress_events = IngressEvents(cast(CharmWithReconcile, self), self.context)
        self.certificate_transfer_events = CertificatesTransferEvents(
            self, self.context, self.polaris_workload
        )

        self.oauth_events = OAuthEvents(
            self, self.context, self.polaris_workload, self.console_workload
        )
        self.polaris_workload_status = PolarisWorkloadStatus(
            self.context, self.polaris_workload, self.console_workload
        )

        self.status = StatusHandler(
            self,
            self.polaris_events,
            self.metastore_events,
            self.s3_requirer_events,
            self.tls_events,
            self.oauth_events,
            self.polaris_workload_status,
        )

        self.log_forwarder = LogForwarder(self)
        self.metrics_endpoint = MetricsEndpointProvider(
            self,
            jobs=[
                {
                    "metrics_path": "/q/metrics",
                    "static_configs": [{"targets": [f"*:{MONITORING_PORT}"]}],
                }
            ],
        )
        self.grafana_dashboards = GrafanaDashboardProvider(self)

    def reconcile(self, handler: str) -> None:
        """Force-reconcile a specific domain handler."""
        if target := getattr(self, handler, None):
            target.reconcile()


if __name__ == "__main__":  # pragma: nocover
    ops.main(PolarisK8sCharm)
