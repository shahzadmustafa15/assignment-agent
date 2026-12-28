
import pytest

from app.lms.integrations import (
    IntegrationCapabilities,
    IntegrationRegistry,
    IntegrationRegistryError,
    IntegrationSpec,
    registry,
)


class FakeAdapter:
    def __init__(self, settings):
        self.settings = settings


def make_spec(
    integration_id="example",
    *,
    settings_loader=lambda: {"configured": True},
    adapter_factory=FakeAdapter,
):
    return IntegrationSpec(
        integration_id=integration_id,
        display_name="Example LMS",
        capabilities=IntegrationCapabilities(
            authentication=True,
            assignment_scan=True,
        ),
        settings_loader=settings_loader,
        adapter_factory=adapter_factory,
    )


def test_default_registry_contains_bahria():
    integration = registry.get("bahria")

    assert integration.integration_id == "bahria"
    assert integration.display_name == "Bahria University"
    assert integration.capabilities.authentication is True
    assert integration.capabilities.background_scan is True


def test_registry_normalizes_integration_id():
    integration_registry = IntegrationRegistry()
    spec = make_spec("  Example-LMS  ")

    integration_registry.register(spec)

    assert integration_registry.has("example-lms")
    assert integration_registry.get("EXAMPLE-LMS") is spec


def test_registry_rejects_duplicate_registration():
    integration_registry = IntegrationRegistry()

    integration_registry.register(make_spec())

    with pytest.raises(IntegrationRegistryError, match="already registered"):
        integration_registry.register(make_spec())


def test_registry_rejects_unknown_integration():
    integration_registry = IntegrationRegistry()

    with pytest.raises(IntegrationRegistryError, match="not registered"):
        integration_registry.get("unknown")


def test_registry_lists_registered_integrations():
    integration_registry = IntegrationRegistry()

    first = make_spec("first")
    second = make_spec("second")

    integration_registry.register(first)
    integration_registry.register(second)

    assert integration_registry.list() == (first, second)


def test_registry_creates_adapter_with_integration_settings():
    integration_registry = IntegrationRegistry()

    integration_registry.register(
        make_spec(settings_loader=lambda: {"portal": "https://example.com"})
    )

    adapter = integration_registry.create_adapter("example")

    assert isinstance(adapter, FakeAdapter)
    assert adapter.settings == {"portal": "https://example.com"}


def test_settings_are_loaded_when_adapter_is_created():
    calls = []

    def load_settings():
        calls.append("loaded")
        return {"value": 42}

    integration_registry = IntegrationRegistry()
    integration_registry.register(
        make_spec(settings_loader=load_settings)
    )

    assert calls == []

    integration_registry.create_adapter("example")

    assert calls == ["loaded"]


def test_integration_spec_rejects_empty_identifier():
    with pytest.raises(ValueError, match="cannot be empty"):
        make_spec("   ")


def test_integration_spec_rejects_invalid_identifier():
    with pytest.raises(ValueError, match="unsupported characters"):
        make_spec("example/lms")


def test_integration_spec_rejects_empty_display_name():
    with pytest.raises(ValueError, match="display_name"):
        IntegrationSpec(
            integration_id="example",
            display_name=" ",
            capabilities=IntegrationCapabilities(),
            settings_loader=lambda: {},
            adapter_factory=FakeAdapter,
        )

def test_registry_creates_adapter_with_explicit_student_settings():
    integration_registry = IntegrationRegistry()

    integration_registry.register(
        make_spec(
            settings_loader=lambda: {"owner": "default"},
        )
    )

    adapter = integration_registry.create_adapter(
        "example",
        settings={"owner": "student-123"},
    )

    assert adapter.settings == {"owner": "student-123"}