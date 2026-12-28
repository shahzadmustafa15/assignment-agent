
"""Registry for available LMS integrations."""

from app.lms.integrations.base import IntegrationSpec


class IntegrationRegistryError(Exception):
    """Safe error raised for integration registry operations."""


class IntegrationRegistry:
    """Stores and resolves registered LMS integrations."""

    def __init__(self):
        self._integrations: dict[str, IntegrationSpec] = {}

    def register(self, integration: IntegrationSpec):
        """Register an integration without silently replacing another."""

        if not isinstance(integration, IntegrationSpec):
            raise TypeError("integration must be an IntegrationSpec")

        integration_id = integration.integration_id

        if integration_id in self._integrations:
            raise IntegrationRegistryError(
                f"Integration '{integration_id}' is already registered."
            )

        self._integrations[integration_id] = integration
        return integration

    def get(self, integration_id: str) -> IntegrationSpec:
        """Retrieve an integration by its identifier."""

        if not isinstance(integration_id, str) or not integration_id.strip():
            raise IntegrationRegistryError("A valid integration ID is required.")

        normalized_id = integration_id.strip().lower()

        try:
            return self._integrations[normalized_id]
        except KeyError:
            raise IntegrationRegistryError(
                f"Integration '{normalized_id}' is not registered."
            ) from None

    def list(self) -> tuple[IntegrationSpec, ...]:
        """Return registered integrations in registration order."""

        return tuple(self._integrations.values())

    def create_adapter(self, integration_id: str, *, settings=None):
        """Construct an adapter using default or explicitly supplied settings."""

        return self.get(integration_id).create_adapter(settings=settings)

    def has(self, integration_id: str) -> bool:
        """Check whether an integration is registered."""

        if not isinstance(integration_id, str):
            return False

        return integration_id.strip().lower() in self._integrations
