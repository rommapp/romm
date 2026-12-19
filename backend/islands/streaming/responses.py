"""Response shapes for the streaming routes.

Declared rather than returned as bare dicts, so they reach the OpenAPI schema
and generate into the frontend's types.
"""

import uuid
from typing import Literal

from endpoints.responses.base import BaseModel


class SlotCapabilitiesSchema(BaseModel):
    """What save-state controls a platform's emulator actually exposes."""

    max_slots: int
    has_autosave: bool
    autosave_slot: int
    has_memory_card: bool
    supports_disc_swap: bool
    has_manual_disc_swap: bool


class StreamingContainerSchema(BaseModel):
    """One platform the fleet can stream, as the play screen needs it."""

    platform: str
    """The slug of the platform the container serves."""
    host: str
    label: str
    """The display name of the container."""
    capabilities: SlotCapabilitiesSchema
    emulator: str
    supports_memory_cards: bool
    supports_save_picker: bool
    resumes_from_archive: bool
    """Whether a resumed state comes from the newest saves archive rather than the state picked."""
    supports_live_states: bool
    import_kinds: list[Literal["save", "state"]]
    """The kinds of files from other emulators, saves or states, that the broker can import. Empty when the broker declares none or does not answer."""


class StreamStatePicksSchema(BaseModel):
    """Which of a ROM's states the stream's resume picker offers, by id."""

    # Resume as they are; the newest is preselected.
    native: list[int]
    # Native ones plus the foreign ones the broker imports.
    pickable: list[int]
    default_channel_id: uuid.UUID | None = None
    """The save channel a launch with no pick boots. None when it boots the newest save instead."""


class StreamingConfigSchema(BaseModel):
    enabled: bool
    containers: list[StreamingContainerSchema]
    # Display name per emulator id, so a save or state tagged with one can be labelled
    # without a second copy of the map on the frontend.
    emulator_labels: dict[str, str]


class SessionTerminationSchema(BaseModel):
    """Why a session the caller held is gone, left behind for their next poll.

    Only an admin force-release records one; a session the player released or
    that simply expired leaves no notice.
    """

    ended_by: str | None = None
    reason: str | None = None
    ended_at: str | None = None
    platform: str | None = None
    rom_id: int | None = None
    rom_name: str | None = None
    container: str | None = None
    claimed_at: str | None = None
    desktop: bool = False


class SessionStatusSchema(BaseModel):
    status: Literal["active", "ended"]
    platform: str
    # Set while a webstation broker unpacks a pkg or archive, which is the part of a
    # launch long enough that the player needs to see something.
    extraction_phase: str | None = None
    # The room URL of a launched session, for a tab that missed launch-ready, reported by
    # the status poll only and left None by a heartbeat.
    host: str | None = None
    # The launch's core warning, for that same tab.
    core: str | None = None
    core_tier: str | None = None
    termination: SessionTerminationSchema | None = None


class LaunchingSessionSchema(BaseModel):
    """The 202 a claim answers with: the container is reserved and the game is
    on its way up. The room URL follows over the socket, since only the
    broker's launch reply carries it."""

    platform: str
    container: str
    label: str
    rom_name: str
    claimed_at: str


class LaunchReadyPayload(BaseModel):
    """`streaming:launch-ready`, pushed once the game is up."""

    platform: str
    container: str
    # The claim's stamp, since a re-claim of the same container shares its key.
    claimed_at: str
    host: str
    # None when no resume was asked for; False means the state could not be pushed and the
    # session started fresh.
    resume: bool | None = None
    # The libretro core the platform asked for, None when it names none.
    core: str | None = None
    # How far the broker vouches for that core: "default", "vetted",
    # "untested" or "blocked". None when no core was asked for.
    core_tier: str | None = None


class ImportRefusalSchema(BaseModel):
    """One `.import/` member the broker's activate declined to place."""

    reason: str
    member: str | None = None
    expected: str | None = None
    detail: str | None = None
    suggest_emulator: str | None = None
    docs: str | None = None


class LaunchFailedPayload(BaseModel):
    """`streaming:launch-failed`. The claim is already released."""

    platform: str
    container: str
    claimed_at: str
    detail: str
    refusals: list[ImportRefusalSchema] | None = None
    refusals_truncated: int = 0


class LaunchPhasePayload(BaseModel):
    """`streaming:launch-phase`, while a broker unpacks a large title."""

    platform: str
    container: str
    claimed_at: str
    phase: str | None = None


class ContainerBusyDetail(BaseModel):
    """The 409 body when a claim finds its container held."""

    message: str
    # A previous session is still shutting down, rather than anyone holding it.
    draining: bool
    # The game holding it, None when the caller may not see which.
    rom_name: str | None
    claimed_at: str | None


class DesktopSessionSchema(BaseModel):
    container: str
    platform: str
    host: str
    label: str
    claimed_at: str


class JoinedSessionSchema(BaseModel):
    platform: str
    host: str
    label: str
    rom_id: int | None = None
    rom_name: str | None = None


class SaveAndExitResponse(BaseModel):
    status: Literal["ok", "not_found"]
    saved: bool
    platform: str
    released: bool


class ReleaseSessionResponse(BaseModel):
    status: Literal["released", "not_found"]
    platform: str


class ForceReleaseResponse(BaseModel):
    status: Literal["released"]
    platforms: list[str]


class VolumeResponse(BaseModel):
    status: Literal["ok"]
    level: int
    platform: str


class MuteResponse(BaseModel):
    status: Literal["ok"]
    mute: bool | None = None
    platform: str


class SaveStateResponse(BaseModel):
    status: Literal["saving"]
    slot: int
    platform: str


class LoadStateResponse(BaseModel):
    status: Literal["ok"]
    loaded: bool
    slot: int
    platform: str


class SwapDiscResponse(BaseModel):
    status: Literal["ok"]
    file_id: int
    platform: str


class SwapGameResponse(BaseModel):
    """The room now runs the next game, at the same stream URL as before."""

    status: Literal["ok"]
    # The new game's platform. The session routes use it from now on.
    platform: str
    container: str
    rom_id: int
    rom_name: str
    # True when the chosen state was restored. None when no state was chosen.
    resume: bool | None = None


# Why the picker greys a game out. These are codes; the frontend writes the text.
SwapRefusal = Literal[
    "current_game", "not_on_this_station", "hidden_from_guests", "emulator_cannot_swap"
]


class SwapCandidateSchema(BaseModel):
    """One game of the chosen collection, as listed in the in-session picker."""

    rom_id: int
    name: str
    platform: str
    path_cover_small: str | None = None
    swappable: bool
    # Why the game cannot be picked; None when the game is swappable.
    # `hidden_from_guests` means a player in the room cannot see it.
    reason: SwapRefusal | None = None


class SwapCandidatesResponse(BaseModel):
    """The games of the chosen collection, read fresh on every request."""

    collection_id: int
    collection_name: str
    candidates: list[SwapCandidateSchema]


# `saving` the old game, `launching` the new one, then `ready` or `failed`.
SwapPhase = Literal["saving", "launching", "ready", "failed"]


class SwapPhasePayload(BaseModel):
    """The `streaming:swap-phase` event: how far a game swap has got."""

    platform: str
    container: str
    claimed_at: str
    phase: SwapPhase
    rom_id: int | None = None
    rom_name: str | None = None
    detail: str | None = None


SOCKET_PAYLOADS: tuple[type[BaseModel], ...] = (
    LaunchReadyPayload,
    LaunchFailedPayload,
    LaunchPhasePayload,
    SwapPhasePayload,
)


class JoinableSessionSchema(BaseModel):
    """A session its host opened to other players, plus enough of the ROM to
    draw a cover tile without a second request per session."""

    container: str
    label: str | None = None
    platform: str | None = None
    rom_id: int | None = None
    rom_name: str | None = None
    host_username: str | None = None
    claimed_at: str | None = None
    platform_id: int | None = None
    platform_display_name: str | None = None
    path_cover_small: str | None = None
    path_cover_large: str | None = None
    url_cover: str | None = None


class JoinableSessionsResponse(BaseModel):
    sessions: list[JoinableSessionSchema]


class AdminSessionSchema(BaseModel):
    container: str
    label: str | None = None
    platform: str | None = None
    rom_id: int | None = None
    rom_name: str | None = None
    desktop: bool
    claimed_at: str | None = None
    user_id: int | None = None
    username: str | None = None


class AdminSessionsResponse(BaseModel):
    sessions: list[AdminSessionSchema]


class ContainerSessionSchema(BaseModel):
    """Whatever a container is running, as the fleet view shows it."""

    platform: str | None = None
    rom_id: int | None = None
    rom_name: str | None = None
    desktop: bool
    claimed_at: str | None = None
    user_id: int | None = None
    username: str | None = None


class AdminContainerSchema(BaseModel):
    container: str
    # What URLs call this container: its own label when unique, or else the key.
    name: str = ""
    label: str | None = None
    host: str
    platforms: list[str]
    supports_desktop: bool
    # False for a container with no usable broker address: it can never be claimed, and
    # saying so beats listing it as idle.
    configured: bool
    # The previous session's exit work is still running, so the container is held by
    # nobody and about to come free.
    draining: bool = False
    session: ContainerSessionSchema | None = None


class AdminContainersResponse(BaseModel):
    enabled: bool
    containers: list[AdminContainerSchema]


class MemoryCardSummarySchema(BaseModel):
    """What is on the card a container is holding, enough for the player to
    recognise it before deciding whether to keep it."""

    file_count: int
    total_bytes: int
    game_codes: list[str]


class MemoryCardImportRequired(BaseModel):
    """The 428 body: a container still holds a card nobody has decided about.

    The claim is not held open behind the prompt; the answer comes back on a
    fresh claim as `card_import`.
    """

    code: Literal["memory_card_import_required"]
    outcome: Literal["found", "unreadable"]
    summary: MemoryCardSummarySchema | None = None
    reason: str | None = None
