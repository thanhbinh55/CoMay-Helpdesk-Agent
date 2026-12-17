"""Public v1 entry point. The CLI and evaluation harness use the same graph."""

from gomay.helpdesk.app import App, build_app
from gomay.helpdesk.graph import HelpdeskGraph as Runtime

__all__ = ["App", "Runtime", "build_app"]
