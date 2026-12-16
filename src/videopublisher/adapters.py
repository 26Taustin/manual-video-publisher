from __future__ import annotations

from .domain import PlatformAdapter, PublishRequest, PublishResult


class MockPlatformAdapter:
    """Deterministic local publisher used until real platform adapters are added."""

    def check_session(self, account) -> bool:  # type: ignore[no-untyped-def]
        return True

    def publish(self, request: PublishRequest) -> PublishResult:
        slug = request.account.platform.lower().replace(" ", "-")
        return PublishResult(
            succeeded=True,
            published_url=f"https://mock.invalid/{slug}/{request.target_id}",
        )


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, PlatformAdapter] = {"mock": MockPlatformAdapter()}

    def register(self, adapter_type: str, adapter: PlatformAdapter) -> None:
        self._adapters[adapter_type] = adapter

    def get(self, adapter_type: str) -> PlatformAdapter:
        try:
            return self._adapters[adapter_type]
        except KeyError as error:
            raise ValueError(f"No adapter registered for type: {adapter_type}") from error
