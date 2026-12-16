from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class AssetStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    PUBLISHED = "PUBLISHED"
    SKIPPED = "SKIPPED"
    MISSING = "MISSING"


class SelectionMode(StrEnum):
    RANDOM = "RANDOM"
    ROTATION = "ROTATION"
    SEQUENTIAL = "SEQUENTIAL"
    MANUAL = "MANUAL"


class CopyKind(StrEnum):
    TITLE = "TITLE"
    DESCRIPTION = "DESCRIPTION"
    TAGS = "TAGS"


class CopyStyle(StrEnum):
    HUMAN = "HUMAN"
    NSFW = "NSFW"


class TaskStatus(StrEnum):
    DRAFT = "DRAFT"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class TargetStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class PlatformAccount:
    id: str
    platform: str
    name: str
    website_url: str | None
    username: str | None
    credential_target: str | None
    profile_path: str | None
    adapter_type: str
    enabled: bool


@dataclass(frozen=True)
class PublishRequest:
    task_id: str
    target_id: str
    idempotency_key: str
    video_path: Path
    title: str
    description: str
    account: PlatformAccount


@dataclass(frozen=True)
class PublishResult:
    succeeded: bool
    published_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class GeneratedCopy:
    """Future AI/local-model output before it is persisted as a task snapshot."""

    title: str
    description: str


class PlatformAdapter(Protocol):
    """A platform implementation; database state remains owned by the service."""

    def check_session(self, account: PlatformAccount) -> bool: ...

    def publish(self, request: PublishRequest) -> PublishResult: ...


class CopyGenerator(Protocol):
    """Reserved integration point for OpenAI, local models, or another LLM provider."""

    def generate(self, *, filename: str, person_name: str, platform: str) -> GeneratedCopy: ...
