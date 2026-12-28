
"""Built-in LMS integrations and public registry access."""

from app.lms.integrations.base import IntegrationSpec
from app.lms.integrations.capabilities import IntegrationCapabilities
from app.lms.integrations.registry import (
    IntegrationRegistry,
    IntegrationRegistryError,
)


def _load_bahria_settings():
    """Resolve settings at call time instead of retaining a stale function."""
    from app.lms.base import load_settings

    return load_settings()


def create_default_registry() -> IntegrationRegistry:
    """Create a registry containing the integrations shipped with the app."""
    from app.lms.bahria import BahriaLMSAdapter
    from app.lms.integrations.bahria_runtime import BahriaBackgroundRuntime

    registry = IntegrationRegistry()

    registry.register(
        IntegrationSpec(
            integration_id="bahria",
            display_name="Bahria University",
            capabilities=IntegrationCapabilities(
                authentication=True,
                session_status=True,
                manual_scan=True,
                background_scan=True,
                course_discovery=True,
                assignment_scan=True,
                inspection=True,
            ),
            settings_loader=_load_bahria_settings,
            adapter_factory=BahriaLMSAdapter,
            background_runtime_factory=BahriaBackgroundRuntime,
        )
    )

    return registry


registry = create_default_registry()


__all__ = [
    "IntegrationCapabilities",
    "IntegrationRegistry",
    "IntegrationRegistryError",
    "IntegrationSpec",
    "create_default_registry",
    "registry",
]
