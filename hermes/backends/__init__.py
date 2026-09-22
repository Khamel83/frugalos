"""
Hermes Backend Management System
Health monitoring, load balancing, and orchestration
"""

__version__ = "0.1.0"

from .health_monitor import BackendHealthMonitor, BackendHealth, HealthStatus
from .load_balancer import BackendLoadBalancer, LoadBalancingStrategy
from .failover_manager import FailoverManager, FailoverStrategy
from .cost_tracker import BackendCostTracker, CostReport
from .uhp_client import (
    UHPClient,
    UHPConfig,
    UHPResponse,
    UHPError,
    UHPTransportError,
    UHPHTTPError,
    UHPResponseError,
    UHPMalformedResponseError,
    UHPRemoteError,
    UHPErrorFrame,
)

__all__ = [
    'BackendHealthMonitor',
    'BackendHealth',
    'HealthStatus',
    'BackendLoadBalancer',
    'LoadBalancingStrategy',
    'FailoverManager',
    'FailoverStrategy',
    'BackendCostTracker',
    'CostReport',
    'UHPClient',
    'UHPConfig',
    'UHPResponse',
    'UHPError',
    'UHPTransportError',
    'UHPHTTPError',
    'UHPResponseError',
    'UHPMalformedResponseError',
    'UHPRemoteError',
    'UHPErrorFrame',
]
