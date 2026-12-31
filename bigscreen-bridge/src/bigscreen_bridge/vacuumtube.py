"""Private Unix-socket control for the tested Electron/Leanback application hook.

The socket is request/response only. Chromium already publishes the page's media
session as an MPRIS player, so the bridge treats that player's signals as this
hook's change notification and reads the authoritative state from the socket.
"""

import math
import re
from typing import ClassVar

from .adapters import BridgeError
from .hooks import SocketHook

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")
KINDS = ("video", "playlist", "search")
RESULTS_LIMIT = 12
UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")  # control characters and lone surrogates


def validate_content(kind, value):
    if kind not in KINDS:
        raise BridgeError("unsupported", "Unsupported YouTube content type")
    if not isinstance(value, str):
        raise BridgeError("invalid_request", "YouTube content ID must be a string")
    if (
        (kind == "video" and not VIDEO_ID.fullmatch(value))
        or (kind == "playlist" and not PLAYLIST_ID.fullmatch(value))
        or (
            kind == "search"
            and (not value.strip() or len(value) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in value))
        )
    ):
        raise BridgeError("invalid_request", "Invalid YouTube content ID")
    return kind, value


def _text(value):
    """A string of the app's that is safe to pass on."""
    if not isinstance(value, str) or len(value) > 200 or UNSAFE.search(value):
        raise ValueError("Invalid text")
    return value


def _result(row):
    if not VIDEO_ID.fullmatch(row["video_id"]):
        raise ValueError("Invalid video ID")
    return {"video_id": row["video_id"], "title": _text(row["title"]), "channel": _text(row["channel"])}


def validate_volume(value):
    try:
        valid = (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            and 0 <= value <= 1
        )
    except OverflowError:
        valid = False
    if not valid:
        raise BridgeError("invalid_request", "Volume must be between zero and one")


class VacuumTubeHook(SocketHook):
    app = "vacuumtube"
    label = "VacuumTube"
    kinds = KINDS
    socket_name = "vacuumtube.sock"
    timeouts: ClassVar[dict[str, float]] = {"open": 25}
    settle = 1.2  # the renderer republishes its state once a second

    @property
    def polled(self):
        # MPRIS says nothing about Leanback readiness, so keep polling until it is ready.
        return super().polled or not self.is_ready()

    def accept(self, state):
        state = super().accept(state)
        if (
            not isinstance(state.get("ready"), bool)
            or not isinstance(state.get("capabilities"), list)
            or not isinstance(state.get("media"), dict)
        ):
            raise BridgeError("invalid_response", "Unsupported VacuumTube control protocol")
        media = state["media"]
        video_id = media.get("video_id")
        if video_id:
            validate_content("video", video_id)
            # Artwork comes from the fixed thumbnail host, never from app-supplied URLs.
            media = {
                **media,
                "content_id": video_id,
                "type": "video",
                "poster": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            }
        return {**state, "media": media}

    async def open(self, request_id, kind, value):
        validate_content(kind, value)
        await self.wait_ready(
            20,
            lambda: self.is_ready() and kind in self.content_types,
            "YouTube Leanback did not become ready",
        )
        result = await self.request("open", request_id, content_type=kind, content_id=value)
        await self.refresh()
        return result

    async def search_results(self):
        """The query and videos of the search on screen, in the order shown."""
        await self.refresh()
        if not self.is_ready() or "search_results" not in self.state["capabilities"]:
            raise BridgeError("unsupported", "No selectable results are on screen")
        try:
            result = await self.request("list_results")
            rows = result["results"]
            if not isinstance(rows, list) or len(rows) > RESULTS_LIMIT:
                raise ValueError("Invalid results")
            return {"query": _text(result["query"]), "results": [_result(row) for row in rows]}
        except (KeyError, TypeError, ValueError) as exc:
            raise BridgeError("invalid_response", "Invalid VacuumTube search results") from exc
        except BridgeError as exc:
            if not getattr(exc, "from_app", False):
                raise
            # The app's own code and text stay here; a client gets one of these three.
            if exc.code == "unsupported":  # the search closed since the read above
                raise BridgeError("unsupported", "No selectable results are on screen") from exc
            if exc.code == "not_ready":
                raise BridgeError("not_ready", "VacuumTube is not ready") from exc
            raise BridgeError("invalid_response", "Invalid VacuumTube search results") from exc
