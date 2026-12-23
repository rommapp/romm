from typing import Annotated, Literal, TypedDict, Union

from pydantic import Field, with_config
from rq.job import JobStatus

from endpoints.responses.base import API_SCHEMA_CONFIG
from tasks.tasks import TaskType


class ScanStats(TypedDict):
    total_platforms: int
    total_roms: int
    scanned_platforms: int
    new_platforms: int
    identified_platforms: int
    scanned_roms: int
    new_roms: int
    identified_roms: int
    scanned_firmware: int
    new_firmware: int
    updated_roms: int
    new_files: int


class ScanTaskMeta(TypedDict):
    scan_stats: ScanStats | None


class ConversionStats(TypedDict):
    processed: int
    errors: int
    total: int


class ConversionTaskMeta(TypedDict):
    conversion_stats: ConversionStats | None


class UpdateStats(TypedDict):
    processed: int
    total: int


class UpdateTaskMeta(TypedDict):
    update_stats: UpdateStats | None


class OrphanedResourcesCleanupStats(TypedDict):
    platforms_in_db: int
    roms_in_db: int
    platforms_in_fs: int
    roms_in_fs: int
    removed_fs_platforms: int
    removed_fs_roms: int


class MissingRomsCleanupStats(TypedDict):
    platform_ids: list[int] | None
    roms_found: int
    roms_deleted: int
    errors: int


class MissingFirmwareCleanupStats(TypedDict):
    platform_ids: list[int] | None
    firmware_found: int
    firmware_deleted: int
    errors: int


class WebpOriginalsCleanupStats(TypedDict):
    deleted: int
    skipped: int
    errors: int
    total: int
    bytes_freed: int


CleanupStats = Union[
    OrphanedResourcesCleanupStats,
    MissingRomsCleanupStats,
    MissingFirmwareCleanupStats,
    WebpOriginalsCleanupStats,
]


class CleanupTaskMeta(TypedDict):
    cleanup_stats: CleanupStats | None


class SyncTaskMeta(TypedDict):
    pass


class WatcherTaskMeta(TypedDict):
    pass


class GenericTaskMeta(TypedDict):
    pass


# Union type for all possible meta types
TaskMeta = Union[
    ScanTaskMeta,
    ConversionTaskMeta,
    UpdateTaskMeta,
    CleanupTaskMeta,
    SyncTaskMeta,
    WatcherTaskMeta,
    GenericTaskMeta,
]


# A TypedDict reads attribute docstrings only from its own body, so the fields
# the status responses inherit keep their descriptions on `Field`.
class TaskExecutionResponse(TypedDict):
    task_key: Annotated[
        str | None,
        Field(
            description=(
                "The key of the task in the catalog. Null for scans that a client"
                " or the file watcher started outside the catalog."
            )
        ),
    ]
    task_name: str
    task_id: Annotated[
        str,
        Field(description="The job ID, which `GET /tasks/{task_id}` takes."),
    ]
    status: JobStatus
    created_at: str | None
    enqueued_at: str | None


class BaseTaskStatusResponse(TaskExecutionResponse):
    started_at: str | None
    ended_at: str | None


@with_config(API_SCHEMA_CONFIG)
class ScanTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.SCAN]
    meta: ScanTaskMeta


@with_config(API_SCHEMA_CONFIG)
class ConversionTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.CONVERSION]
    meta: ConversionTaskMeta


@with_config(API_SCHEMA_CONFIG)
class UpdateTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.UPDATE]
    meta: UpdateTaskMeta


@with_config(API_SCHEMA_CONFIG)
class CleanupTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.CLEANUP]
    meta: CleanupTaskMeta


@with_config(API_SCHEMA_CONFIG)
class SyncTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.SYNC]
    meta: SyncTaskMeta


@with_config(API_SCHEMA_CONFIG)
class WatcherTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.WATCHER]
    meta: WatcherTaskMeta


@with_config(API_SCHEMA_CONFIG)
class GenericTaskStatusResponse(BaseTaskStatusResponse):
    task_type: Literal[TaskType.GENERIC]
    meta: GenericTaskMeta


TaskStatusResponse = Union[
    ScanTaskStatusResponse,
    ConversionTaskStatusResponse,
    UpdateTaskStatusResponse,
    CleanupTaskStatusResponse,
    SyncTaskStatusResponse,
    WatcherTaskStatusResponse,
    GenericTaskStatusResponse,
]


class BulkOperationResponse(TypedDict):
    successful_items: int
    failed_ids: list[int]
    errors: list[str]
