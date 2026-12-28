
"""Provider-neutral LMS integration contracts."""

from dataclasses import dataclass
from typing import Any, Callable, Protocol

from app.lms.integrations.capabilities import IntegrationCapabilities


class LMSAdapter(Protocol):
    """Common interface exposed by an LMS adapter."""

    def run(
        self,
        command: str,
        *,
        dry_run: bool = False,
        verbose: bool = False,
        configure_background: bool = False,
    ) -> int:
        """Execute a supported interactive adapter command."""
        ...


@dataclass(frozen=True)
class IntegrationSpec:
    """Registration metadata and construction functions for an LMS."""

    integration_id: str
    display_name: str
    capabilities: IntegrationCapabilities
    settings_loader: Callable[[], Any]
    adapter_factory: Callable[[Any], LMSAdapter]
    background_runtime_factory: Callable[[], Any] | None = None

    def __post_init__(self):
        if not isinstance(self.integration_id, str):
            raise TypeError("integration_id must be a string")

        normalized_id = self.integration_id.strip().lower()

        if not normalized_id:
            raise ValueError("integration_id cannot be empty")

        if not normalized_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError("integration_id contains unsupported characters")

        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise ValueError("display_name cannot be empty")

        if not isinstance(self.capabilities, IntegrationCapabilities):
            raise TypeError("capabilities must be IntegrationCapabilities")

        if not callable(self.settings_loader):
            raise TypeError("settings_loader must be callable")

        if not callable(self.adapter_factory):
            raise TypeError("adapter_factory must be callable")

        if (
            self.background_runtime_factory is not None
            and not callable(self.background_runtime_factory)
        ):
            raise TypeError("background_runtime_factory must be callable")

        object.__setattr__(self, "integration_id", normalized_id)
        object.__setattr__(self, "display_name", self.display_name.strip())

    def load_settings(self):
        """Load this integration's own configuration."""
        return self.settings_loader()

    def create_adapter(self, settings=None):
        """Construct the adapter using default or explicitly supplied settings."""
        if settings is None:
            settings = self.load_settings()

        return self.adapter_factory(settings)

    def create_background_runtime(self):
        """Construct this integration's background runtime."""
        if self.background_runtime_factory is None:
            raise ValueError(
                f"Integration '{self.integration_id}' does not support "
                "background scanning."
            )

        return self.background_runtime_factory()
