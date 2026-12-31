"""Auralis yt-dlp Core Download Engine.

Encapsulates yt-dlp execution, hooks progress telemetry into normalized events,
enforces cooperative cancellation, and structures single vs. playlist options.
"""

import logging
import re
import socket
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import urllib3
import urllib3.connection
import yt_dlp

from app.core.config import settings
from app.core.constants import (
    AudioFormat,
    DownloadProfile,
    VideoContainer,
    parse_and_validate_audio_target,
    parse_and_validate_video_target,
)
from app.core.security import (
    InvalidURLException,
    SSRFSecurityException,
    safe_create_connection,
    validate_redirect,
    validate_url,
)
from app.engine.ffmpeg_locator import get_ffmpeg_path

logger = logging.getLogger(__name__)

_director_ssrf_state = threading.local()


class _SSRFBlockedRequestError(yt_dlp.networking.exceptions.RequestError):
    """Internal RequestError carrier so RequestDirector halts without handler fallback."""

    def __init__(self, original: Exception) -> None:
        super().__init__(msg=str(original), cause=original)
        self.original = original


def _raise_for_director(exc: Exception) -> NoReturn:
    if getattr(_director_ssrf_state, "depth", 0) > 0:
        raise _SSRFBlockedRequestError(exc) from exc
    raise exc


def _extract_request_url(request: Any) -> str | None:
    req_url = getattr(request, "url", None)
    if not req_url and hasattr(request, "full_url"):
        req_url = request.full_url
    if not req_url and hasattr(request, "get_full_url"):
        req_url = request.get_full_url()
    return req_url if isinstance(req_url, str) else None


_WINDOWS_DRIVE_PATH_RE = re.compile(r"^[a-zA-Z]:(?:[\\/]|$)")
_URI_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")


def _validate_ffmpeg_fd_input(raw_target: Any) -> None:
    """Blocks remote/network URL handoff to external FFmpegFD processes.

    External ``ffmpeg.exe`` performs its own C/libavformat DNS resolution, HTTP
    redirects, and sub-manifest/fragment fetches outside Python's socket and
    redirect hooks. Only local filesystem media paths and explicit pipe inputs
    (``-`` / ``pipe:``) are permitted in ``FFmpegFD``.
    """
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise InvalidURLException("FFmpeg input target must be a non-empty string.")

    target = raw_target.strip()
    if target == "-" or re.fullmatch(r"pipe:(?:\d+)?", target, re.IGNORECASE):
        return

    if target.startswith("//"):
        raise SSRFSecurityException(
            "External FFmpeg protocol-relative network target is blocked by SSRF policy."
        )

    if not _WINDOWS_DRIVE_PATH_RE.match(target):
        scheme_match = _URI_SCHEME_PREFIX_RE.match(target)
        if scheme_match:
            scheme = scheme_match.group(1).lower()
            if scheme in ("http", "https"):
                raise SSRFSecurityException(
                    "External FFmpeg remote HTTP/HTTPS handoff is blocked by SSRF policy; "
                    "use native Python downloaders."
                )
            raise InvalidURLException(
                f"Unsupported FFmpeg input protocol '{scheme_match.group(1)}'."
            )

    if Path(target).suffix.lower() in (".m3u8", ".mpd"):
        raise SSRFSecurityException(
            "External FFmpeg manifest playlist handoff is blocked by SSRF policy."
        )


class _SafeUrllib3HTTPConnection(urllib3.connection.HTTPConnection):
    """Scoped urllib3 HTTP connection enforcing SSRF-safe socket creation for yt-dlp."""

    def _new_conn(self) -> socket.socket:
        try:
            sock = safe_create_connection(
                (self._dns_host, self.port),
                timeout=self.timeout,
                source_address=self.source_address,
                socket_options=self.socket_options,
            )
        except (SSRFSecurityException, InvalidURLException):
            raise
        except TimeoutError as e:
            raise urllib3.exceptions.ConnectTimeoutError(
                self,
                f"Connection to {self.host} timed out. (connect timeout={self.timeout})",
            ) from e
        except OSError as e:
            raise urllib3.exceptions.NewConnectionError(
                self, f"Failed to establish a new connection: {e}"
            ) from e

        sys.audit("http.client.connect", self, self.host, self.port)
        return sock


class _SafeUrllib3HTTPSConnection(_SafeUrllib3HTTPConnection, urllib3.connection.HTTPSConnection):
    """Scoped urllib3 HTTPS connection preserving SNI while pinning validated sockets."""


class _SafeUrllib3HTTPConnectionPool(urllib3.HTTPConnectionPool):
    ConnectionCls = _SafeUrllib3HTTPConnection


class _SafeUrllib3HTTPSConnectionPool(urllib3.HTTPSConnectionPool):
    ConnectionCls = _SafeUrllib3HTTPSConnection


def install_ssrf_redirect_protection() -> None:
    """Hooks into yt-dlp's networking layer to validate targets and eliminate DNS rebinding TOCTOU.

    Enforces:
    1. RequestDirector abort propagation so SSRF/URL errors halt immediately rather than
       falling through to secondary request handlers.
    2. UrllibRH pre-send validation, RedirectHandler per-hop redirect validation, and
       urllib socket factory pinning (`safe_create_connection`).
    3. RequestsRH pre-send validation, RequestsSession per-hop redirect validation, and
       scoped urllib3 pool connection pinning preserving HTTPS SNI without polluting
       unrelated `requests` / `urllib3` / `urllib` usage.
    4. Fail-closed guard blocking remote HTTP/HTTPS, non-local protocol, and manifest
       handoff to external FFmpegFD subprocesses (``hls_prefer_native=True`` and
       ``external_downloader='native'`` keep supported VOD HLS/DASH streams inside Python
       networking hooks).
    """
    import yt_dlp.networking._helper as ytdlp_helper
    import yt_dlp.networking._requests as ytdlp_requests
    import yt_dlp.networking._urllib as ytdlp_urllib
    from yt_dlp.downloader.external import FFmpegFD
    from yt_dlp.networking._requests import (
        RequestsHTTPAdapter,
        RequestsRH,
        RequestsSession,
    )
    from yt_dlp.networking._urllib import RedirectHandler as YtdlpRedirectHandler
    from yt_dlp.networking._urllib import UrllibRH
    from yt_dlp.networking.common import RequestDirector

    if not hasattr(RequestDirector, "_orig_send"):
        if not hasattr(RequestDirector, "send"):
            raise RuntimeError("RequestDirector.send hook point is missing")
        orig_director_send = RequestDirector.send
        RequestDirector._orig_send = orig_director_send  # type: ignore[attr-defined]

        def _safe_director_send(self: Any, request: Any) -> Any:
            _director_ssrf_state.depth = getattr(_director_ssrf_state, "depth", 0) + 1
            try:
                return orig_director_send(self, request)
            except _SSRFBlockedRequestError as blocked_err:
                raise blocked_err.original from None
            finally:
                _director_ssrf_state.depth = max(0, _director_ssrf_state.depth - 1)

        RequestDirector.send = _safe_director_send  # type: ignore[method-assign]

    if not hasattr(YtdlpRedirectHandler, "_orig_redirect_request"):
        if not hasattr(YtdlpRedirectHandler, "redirect_request"):
            raise RuntimeError("yt-dlp RedirectHandler.redirect_request hook point is missing")
        YtdlpRedirectHandler._orig_redirect_request = (  # type: ignore[attr-defined]
            YtdlpRedirectHandler.redirect_request
        )

        def _safe_ytdlp_redirect(
            self: Any, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any
        ) -> Any:
            current_url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            try:
                validate_redirect(current_url, newurl)
            except (SSRFSecurityException, InvalidURLException) as exc:
                _raise_for_director(exc)
            return YtdlpRedirectHandler._orig_redirect_request(  # type: ignore[attr-defined]
                self, req, fp, code, msg, headers, newurl
            )

        YtdlpRedirectHandler.redirect_request = _safe_ytdlp_redirect  # type: ignore[method-assign]

    if not hasattr(UrllibRH, "_send"):
        raise RuntimeError("yt-dlp UrllibRH._send hook point is missing")
    if not hasattr(UrllibRH, "_orig_send"):
        orig_urllib_send = UrllibRH._send
        UrllibRH._orig_send = orig_urllib_send  # type: ignore[attr-defined]

        def _safe_urllib_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            req_url = _extract_request_url(request)
            try:
                if not req_url:
                    raise InvalidURLException("URL must be a non-empty string.")
                validate_url(req_url, resolve_dns=True)
                return orig_urllib_send(self, request, *args, **kwargs)
            except (SSRFSecurityException, InvalidURLException) as exc:
                _raise_for_director(exc)

        UrllibRH._send = _safe_urllib_send  # type: ignore[method-assign]

    if not hasattr(ytdlp_helper, "create_connection"):
        raise RuntimeError("yt-dlp _helper.create_connection hook point is missing")
    ytdlp_helper.create_connection = safe_create_connection  # type: ignore[attr-defined]

    if not hasattr(ytdlp_urllib, "create_connection") or not hasattr(
        ytdlp_urllib, "_create_http_connection"
    ):
        raise RuntimeError("yt-dlp _urllib connection factory hook point is missing")
    ytdlp_urllib.create_connection = safe_create_connection  # type: ignore[attr-defined]
    if not hasattr(ytdlp_urllib, "_orig_create_http_connection"):
        orig_create_http = ytdlp_urllib._create_http_connection
        ytdlp_urllib._orig_create_http_connection = orig_create_http  # type: ignore[attr-defined]

        def _safe_create_http(
            http_class: Any, source_address: Any, *args: Any, **kwargs: Any
        ) -> Any:
            hc = orig_create_http(http_class, source_address, *args, **kwargs)
            if hasattr(hc, "_create_connection"):
                hc._create_connection = safe_create_connection
            return hc

        ytdlp_urllib._create_http_connection = _safe_create_http  # type: ignore[attr-defined]

    if not hasattr(RequestsRH, "_send"):
        raise RuntimeError("yt-dlp RequestsRH._send hook point is missing")
    if not hasattr(RequestsRH, "_orig_send"):
        orig_requests_send = RequestsRH._send
        RequestsRH._orig_send = orig_requests_send  # type: ignore[attr-defined]

        def _safe_requests_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            req_url = _extract_request_url(request)
            try:
                if not req_url:
                    raise InvalidURLException("URL must be a non-empty string.")
                validate_url(req_url, resolve_dns=True)
                return orig_requests_send(self, request, *args, **kwargs)
            except (SSRFSecurityException, InvalidURLException) as exc:
                _raise_for_director(exc)

        RequestsRH._send = _safe_requests_send  # type: ignore[method-assign]

    if not hasattr(RequestsSession, "rebuild_method"):
        raise RuntimeError("yt-dlp RequestsSession.rebuild_method hook point is missing")
    if not hasattr(RequestsSession, "_orig_rebuild_method"):
        orig_rebuild_method = RequestsSession.rebuild_method
        RequestsSession._orig_rebuild_method = orig_rebuild_method  # type: ignore[attr-defined]

        def _safe_rebuild_method(
            self: Any, prepared_request: Any, response: Any, *args: Any, **kwargs: Any
        ) -> Any:
            result = orig_rebuild_method(self, prepared_request, response, *args, **kwargs)
            current_url = getattr(response, "url", None) or ""
            target_url = getattr(prepared_request, "url", None)
            try:
                if not target_url or not isinstance(target_url, str):
                    raise InvalidURLException("Redirect destination URL is empty.")
                validate_redirect(current_url, target_url)
            except (SSRFSecurityException, InvalidURLException) as exc:
                _raise_for_director(exc)
            return result

        RequestsSession.rebuild_method = _safe_rebuild_method  # type: ignore[method-assign]

    def _pin_safe_pool_classes(manager: Any) -> None:
        if hasattr(manager, "pool_classes_by_scheme"):
            manager.pool_classes_by_scheme = {
                "http": _SafeUrllib3HTTPConnectionPool,
                "https": _SafeUrllib3HTTPSConnectionPool,
            }

    if not hasattr(RequestsHTTPAdapter, "init_poolmanager"):
        raise RuntimeError("yt-dlp RequestsHTTPAdapter.init_poolmanager hook point is missing")
    if not hasattr(RequestsHTTPAdapter, "_orig_init_poolmanager"):
        orig_init_poolmanager = RequestsHTTPAdapter.init_poolmanager
        RequestsHTTPAdapter._orig_init_poolmanager = (  # type: ignore[attr-defined]
            orig_init_poolmanager
        )

        def _safe_init_poolmanager(self: Any, *args: Any, **kwargs: Any) -> Any:
            res = orig_init_poolmanager(self, *args, **kwargs)
            _pin_safe_pool_classes(self.poolmanager)
            return res

        RequestsHTTPAdapter.init_poolmanager = _safe_init_poolmanager  # type: ignore[method-assign]

    if not hasattr(RequestsHTTPAdapter, "proxy_manager_for"):
        raise RuntimeError("yt-dlp RequestsHTTPAdapter.proxy_manager_for hook point is missing")
    if not hasattr(RequestsHTTPAdapter, "_orig_proxy_manager_for"):
        orig_proxy_manager_for = RequestsHTTPAdapter.proxy_manager_for
        RequestsHTTPAdapter._orig_proxy_manager_for = (  # type: ignore[attr-defined]
            orig_proxy_manager_for
        )

        def _safe_proxy_manager_for(self: Any, proxy: str, **proxy_kwargs: Any) -> Any:
            manager = orig_proxy_manager_for(self, proxy, **proxy_kwargs)
            _pin_safe_pool_classes(manager)
            return manager

        RequestsHTTPAdapter.proxy_manager_for = _safe_proxy_manager_for  # type: ignore[method-assign]

    if not hasattr(ytdlp_requests, "create_connection"):
        raise RuntimeError("yt-dlp _requests.create_connection hook point is missing")
    ytdlp_requests.create_connection = safe_create_connection  # type: ignore[attr-defined]

    if not hasattr(FFmpegFD, "_call_downloader"):
        raise RuntimeError("yt-dlp FFmpegFD._call_downloader hook point is missing")
    if not hasattr(FFmpegFD, "_orig_call_downloader"):
        orig_ffmpeg_call = FFmpegFD._call_downloader
        FFmpegFD._orig_call_downloader = orig_ffmpeg_call  # type: ignore[attr-defined]

        def _safe_ffmpeg_call_downloader(
            self: Any, tmpfilename: str, info_dict: dict[str, Any]
        ) -> Any:
            selected_formats = info_dict.get("requested_formats") or [info_dict]
            for fmt in selected_formats:
                fmt_url = fmt.get("url")
                _validate_ffmpeg_fd_input(fmt_url)
            for frag in info_dict.get("fragments") or []:
                frag_url = frag.get("url") if isinstance(frag, dict) else None
                if frag_url is not None:
                    _validate_ffmpeg_fd_input(frag_url)
            return orig_ffmpeg_call(self, tmpfilename, info_dict)

        FFmpegFD._call_downloader = _safe_ffmpeg_call_downloader  # type: ignore[method-assign]


class DownloadCancelledException(Exception):
    """Raised when a download task is cooperatively cancelled via threading.Event."""


class MediaLimitExceededException(ValueError):
    """Raised when media duration or filesize exceeds configured M28 limits."""


_VIDEO_CONTAINER_VALUES: frozenset[str] = frozenset(c.value for c in VideoContainer)

_SAFE_FFMPEG_POSTPROCESSOR_ARGS: dict[str, list[str]] = {
    "extractaudio+ffmpeg_i": ["-protocol_whitelist", "file,pipe"],
    "thumbnailsconvertor+ffmpeg_i": ["-protocol_whitelist", "file,pipe"],
    "merger+ffmpeg_i": ["-protocol_whitelist", "file,pipe"],
    "videoremuxer+ffmpeg_i": ["-protocol_whitelist", "file,pipe"],
}


def _build_video_format_selector(container: str, max_height: int | None) -> str:
    """Builds container-specific yt-dlp format selector capped at max_height (M21)."""
    h_filter = f"[height<={max_height}]" if max_height is not None else ""
    if container == VideoContainer.MP4.value:
        if not h_filter:
            return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        return (
            f"bestvideo{h_filter}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{h_filter}+bestaudio/best{h_filter}"
        )
    if container == VideoContainer.WEBM.value:
        return (
            f"bestvideo{h_filter}[ext=webm]+bestaudio[ext=webm]/"
            f"bestvideo{h_filter}+bestaudio/best{h_filter}"
        )
    if container == VideoContainer.MKV.value:
        return f"bestvideo{h_filter}+bestaudio/best{h_filter}"
    raise ValueError(f"Unsupported video container: {container!r}")


@dataclass
class ProgressEvent:
    """Normalized progress update for consumption by job managers and future SSE."""

    job_id: str
    stage: str
    percent: float
    speed_bytes: float
    eta_seconds: int
    current_track: str
    track_index: int | None = None
    total_tracks: int | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    file_size: int | None = None
    queue_position: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serializes the progress event to a dictionary for SSE transmission."""
        return {
            "job_id": self.job_id,
            "stage": self.stage,
            "percent": self.percent,
            "speed_bytes": self.speed_bytes,
            "eta_seconds": self.eta_seconds,
            "current_track": self.current_track,
            "track_index": self.track_index,
            "total_tracks": self.total_tracks,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "file_size": self.file_size,
            "queue_position": self.queue_position,
        }


def build_ydl_options(
    job_id: str,
    temp_dir: Path,
    target_format: AudioFormat | str = AudioFormat.MP3_320,
    is_playlist: bool = False,
    selected_indices: list[int] | None = None,
    progress_callback: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
    profile: DownloadProfile | str | None = None,
    quality: str | None = None,
    video_container: VideoContainer | str | None = None,
    video_resolution: int | str | None = None,
    available_heights: list[int] | None = None,
    max_filesize_bytes: int | None = None,
    max_duration_seconds: int | None = None,
) -> dict[str, Any]:
    """Assembles safe, deterministic yt-dlp options.

    Configures audio/video extraction, resolution caps, FFmpeg protocol whitelisting,
    filesize/duration bounds, progress hooks, and cancellation checks.
    """
    ffmpeg_bin = get_ffmpeg_path()
    format_str = (
        target_format.value if isinstance(target_format, AudioFormat) else str(target_format)
    )
    filesize_limit = (
        settings.MAX_FILESIZE_BYTES if max_filesize_bytes is None else max_filesize_bytes
    )
    duration_limit = (
        settings.MAX_DURATION_SECONDS if max_duration_seconds is None else max_duration_seconds
    )

    # Isolated scratchpad template
    if is_playlist:
        outtmpl = str(temp_dir / "%(playlist_index)03d - %(title).100B.%(ext)s")
    else:
        outtmpl = str(temp_dir / "%(title).100B.%(ext)s")

    selected_pos_map = (
        {int(idx): pos for pos, idx in enumerate(selected_indices, start=1)}
        if is_playlist and selected_indices
        else {}
    )

    def _compute_playlist_progress(
        info_dict: dict[str, Any], track_percent: float
    ) -> tuple[float, int | None, int | None]:
        raw_p_idx = info_dict.get("playlist_index")
        playlist_index = int(raw_p_idx) if isinstance(raw_p_idx, int) and raw_p_idx >= 1 else 1
        raw_n = info_dict.get("n_entries")
        n_entries = int(raw_n) if isinstance(raw_n, int) and raw_n >= 1 else 1

        if not is_playlist:
            return min(100.0, round(track_percent, 1)), None, None

        if selected_pos_map:
            effective_total = len(selected_pos_map)
            pos = selected_pos_map.get(playlist_index)
            if pos is None:
                pos = min(effective_total, max(1, playlist_index))
        else:
            effective_total = n_entries
            pos = min(effective_total, max(1, playlist_index))

        if effective_total > 1:
            percent = min(
                100.0,
                round(((pos - 1) * 100.0 + track_percent) / effective_total, 1),
            )
        else:
            percent = min(100.0, round(track_percent, 1))
        return percent, playlist_index, effective_total

    def _progress_hook(d: dict[str, Any]) -> None:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledException(f"Job '{job_id}' was cancelled by user.")

        status_val = d.get("status")
        if status_val in ("downloading", "finished"):
            raw_total = d.get("total_bytes")
            track_downloaded = int(d.get("downloaded_bytes", 0) or 0)
            if status_val == "downloading" and filesize_limit > 0 and (
                track_downloaded > filesize_limit
                or (isinstance(raw_total, int | float) and raw_total > filesize_limit)
            ):
                raise MediaLimitExceededException(
                    f"Download exceeds maximum allowed filesize of {filesize_limit} bytes."
                )

            if progress_callback:
                raw_estimate = d.get("total_bytes_estimate")
                reported_total: int | None = None
                if isinstance(raw_total, int | float) and raw_total > 0:
                    reported_total = int(raw_total)
                elif isinstance(raw_estimate, int | float) and raw_estimate > 0:
                    reported_total = int(raw_estimate)
                if status_val == "finished":
                    track_percent = 100.0
                    if reported_total and track_downloaded == 0:
                        track_downloaded = reported_total
                else:
                    track_total = reported_total or 1
                    track_percent = min(100.0, (track_downloaded / track_total) * 100.0)

                info_dict = d.get("info_dict", {}) or {}
                percent, playlist_index, effective_total = _compute_playlist_progress(
                    info_dict, track_percent
                )

                speed = float(d.get("speed") or 0.0)
                eta = int(d.get("eta") or 0)
                filename = Path(d.get("filename", "")).name
                track_title = info_dict.get("title") or filename

                event = ProgressEvent(
                    job_id=job_id,
                    stage="downloading",
                    percent=percent,
                    speed_bytes=speed,
                    eta_seconds=eta,
                    current_track=track_title,
                    track_index=playlist_index,
                    total_tracks=effective_total,
                    downloaded_bytes=track_downloaded,
                    total_bytes=reported_total,
                )
                progress_callback(event)

    def _postprocessor_hook(d: dict[str, Any]) -> None:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledException(
                f"Job '{job_id}' was cancelled during post-processing."
            )

        if progress_callback and d.get("status") == "started":
            event = ProgressEvent(
                job_id=job_id,
                stage="converting",
                percent=95.0,
                speed_bytes=0.0,
                eta_seconds=0,
                current_track="Media processing in progress",
            )
            progress_callback(event)

    format_norm = format_str.strip().lower()
    quality_norm = (
        quality.strip().lower() if isinstance(quality, str) and quality.strip() else None
    )

    prof_enum: DownloadProfile | None = None
    if isinstance(profile, DownloadProfile):
        prof_enum = profile
    elif isinstance(profile, str):
        val = profile.strip().lower()
        if val and val != "custom":
            try:
                prof_enum = DownloadProfile(val)
            except ValueError as exc:
                raise ValueError(f"Unsupported download profile: {profile!r}") from exc

    # Explicit non-default formats or video container overrides must never be
    # silently overridden by the default STANDARD profile.
    if prof_enum == DownloadProfile.STANDARD and (
        video_container is not None
        or format_norm not in ("", "mp3_320", "mp3")
        or quality_norm in ("128", "192", "256", "v0", "0")
    ):
        prof_enum = None

    if prof_enum in (DownloadProfile.AUDIOPHILE, DownloadProfile.SPACE_SAVER) and (
        video_container is not None
    ):
        raise ValueError(
            f"Video container '{video_container}' is incompatible with profile '{prof_enum.value}'."
        )

    # Format selection and postprocessors
    postprocessors: list[dict[str, Any]] = []

    # Always add thumbnail converter to ensure WebP is converted to JPG for Mutagen
    postprocessors.append(
        {
            "key": "FFmpegThumbnailsConvertor",
            "format": "jpg",
            "when": "before_dl",
        }
    )

    merge_output_format: str | None = None

    def _resolve_video_selection(default_container: str) -> tuple[str, str]:
        chosen_cont: VideoContainer | str = (
            video_container
            if video_container is not None
            else (format_norm if format_norm in _VIDEO_CONTAINER_VALUES else default_container)
        )
        if video_resolution is not None:
            chosen_res: int | str | None = video_resolution
        elif quality_norm in (None, "", "best", "auto", "native", "lossless", "320"):
            chosen_res = None
        else:
            chosen_res = quality_norm
        cont, max_h = parse_and_validate_video_target(
            chosen_cont, chosen_res, available_heights=available_heights
        )
        return _build_video_format_selector(cont, max_h), cont

    if prof_enum == DownloadProfile.AUDIOPHILE:
        if format_norm not in ("", "mp3_320", "mp3", "flac", "flac_auto"):
            raise ValueError(
                f"Format '{format_str}' is incompatible with profile 'audiophile'."
            )
        format_selector = "bestaudio/best"
        postprocessors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "flac",
            }
        )
    elif prof_enum == DownloadProfile.STANDARD:
        format_selector = "bestaudio/best"
        postprocessors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        )
    elif prof_enum == DownloadProfile.SPACE_SAVER:
        if format_norm not in ("", "mp3_320", "mp3", "m4a", "native_m4a"):
            raise ValueError(
                f"Format '{format_str}' is incompatible with profile 'space_saver'."
            )
        format_selector = "bestaudio[ext=m4a]/bestaudio[acodec=aac]/bestaudio/best"
        postprocessors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "m4a",
                "preferredquality": "128",
            }
        )
    elif prof_enum == DownloadProfile.RAW_VIDEO:
        if format_norm not in ("", "mp3_320", "mp3", "mp4", "mkv", "webm"):
            raise ValueError(
                f"Format '{format_str}' is incompatible with profile 'raw_video'."
            )
        format_selector, merge_output_format = _resolve_video_selection(VideoContainer.MP4.value)
    elif video_container is not None or format_norm in _VIDEO_CONTAINER_VALUES:
        format_selector, merge_output_format = _resolve_video_selection(VideoContainer.MP4.value)
    else:
        if video_resolution is not None:
            raise ValueError(
                f"Video resolution '{video_resolution}' requires a video container target."
            )
        # Strict validation across all 7 codecs and selectable bitrates (M19/M20)
        base_codec, norm_q, _ = parse_and_validate_audio_target(target_format, quality)
        format_selector = "bestaudio/best"
        if base_codec == "mp3":
            pp_quality = "0" if norm_q == "v0" else norm_q
            postprocessors.append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": pp_quality,
                }
            )
        elif base_codec == "flac":
            postprocessors.append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "flac",
                }
            )
        elif base_codec == "wav":
            postprocessors.append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "wav",
                }
            )
        elif base_codec == "opus":
            format_selector = "bestaudio[acodec=opus]/bestaudio[ext=webm]/bestaudio/best"
            opus_pp: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "opus",
            }
            if norm_q.isdigit():
                opus_pp["preferredquality"] = norm_q
            postprocessors.append(opus_pp)
        elif base_codec == "m4a":
            format_selector = "bestaudio[ext=m4a]/bestaudio[acodec=aac]/bestaudio/best"
            m4a_pp: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "m4a",
            }
            if norm_q.isdigit():
                m4a_pp["preferredquality"] = norm_q
            postprocessors.append(m4a_pp)
        elif base_codec == "aac":
            format_selector = "bestaudio[acodec=aac]/bestaudio[ext=m4a]/bestaudio/best"
            aac_pp: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "aac",
            }
            if norm_q.isdigit():
                aac_pp["preferredquality"] = norm_q
            postprocessors.append(aac_pp)
        elif base_codec == "ogg":
            format_selector = "bestaudio[acodec=vorbis]/bestaudio[ext=ogg]/bestaudio/best"
            ogg_pp: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "vorbis",
            }
            if norm_q.isdigit():
                ogg_pp["preferredquality"] = norm_q
            postprocessors.append(ogg_pp)
        elif base_codec == "mp4":
            format_selector, merge_output_format = _resolve_video_selection(
                VideoContainer.MP4.value
            )

    effective_playlist_end = None
    if is_playlist:
        if selected_indices:
            effective_playlist_end = max(settings.MAX_PLAYLIST_ITEMS, max(selected_indices))
        else:
            effective_playlist_end = settings.MAX_PLAYLIST_ITEMS

    opts: dict[str, Any] = {
        "format": format_selector,
        "outtmpl": outtmpl,
        "ffmpeg_location": str(Path(ffmpeg_bin).parent),
        "writethumbnail": True,
        "noplaylist": not is_playlist,
        "playlistend": effective_playlist_end,
        "socket_timeout": settings.SOCKET_TIMEOUT,
        "allowed_protocols": ["http", "https"],
        "hls_prefer_native": True,
        "external_downloader": "native",
        "ignoreerrors": is_playlist,  # Skip failed tracks in a playlist without aborting whole job
        "quiet": True,
        "no_warnings": True,
        "cachedir": False,
        "progress_hooks": [_progress_hook],
        "postprocessor_hooks": [_postprocessor_hook],
        "postprocessors": postprocessors,
        "postprocessor_args": {k: list(v) for k, v in _SAFE_FFMPEG_POSTPROCESSOR_ARGS.items()},
    }

    if filesize_limit > 0:
        opts["max_filesize"] = filesize_limit

    if duration_limit > 0 or filesize_limit > 0:
        def _media_limits_filter(
            info_dict: dict[str, Any], incomplete: bool = False
        ) -> str | None:
            if incomplete:
                return None
            raw_duration = info_dict.get("duration")
            if (
                duration_limit > 0
                and isinstance(raw_duration, int | float)
                and not isinstance(raw_duration, bool)
                and raw_duration > duration_limit
            ):
                return (
                    f"Media duration ({int(raw_duration)}s) exceeds maximum limit "
                    f"of {duration_limit}s."
                )
            raw_size = info_dict.get("filesize") or info_dict.get("filesize_approx")
            if (
                filesize_limit > 0
                and isinstance(raw_size, int | float)
                and not isinstance(raw_size, bool)
                and raw_size > filesize_limit
            ):
                return (
                    f"Media filesize ({int(raw_size)} bytes) exceeds maximum limit "
                    f"of {filesize_limit} bytes."
                )
            return None

        opts["match_filter"] = _media_limits_filter

    if merge_output_format:
        opts["merge_output_format"] = merge_output_format

    if is_playlist:
        opts["download_archive"] = str(temp_dir / ".ytdlp_archive.txt")

    if is_playlist and selected_indices is not None:
        if len(selected_indices) == 0:
            opts["playlist_items"] = "0"
        else:
            dedup_indices = list(dict.fromkeys(int(i) for i in selected_indices if int(i) >= 1))
            opts["playlist_items"] = (
                ",".join(str(i) for i in dedup_indices) if dedup_indices else "0"
            )

    # Optional outbound proxy and cookies configuration (INF-01)
    if settings.YTDLP_PROXY:
        opts["proxy"] = settings.YTDLP_PROXY

    if settings.YTDLP_COOKIES_PATH:
        cookie_path = Path(settings.YTDLP_COOKIES_PATH)
        if not cookie_path.exists() or not cookie_path.is_file():
            raise FileNotFoundError(
                f"Configured YTDLP_COOKIES_PATH file not found: {cookie_path}"
            )
        opts["cookiefile"] = str(cookie_path)

    return opts


def execute_download(
    job_id: str,
    url: str,
    temp_dir: Path,
    target_format: AudioFormat | str = AudioFormat.MP3_320,
    is_playlist: bool = False,
    selected_indices: list[int] | None = None,
    progress_callback: Callable[[ProgressEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
    profile: DownloadProfile | str | None = None,
    quality: str | None = None,
    video_container: VideoContainer | str | None = None,
    video_resolution: int | str | None = None,
    available_heights: list[int] | None = None,
    max_filesize_bytes: int | None = None,
    max_duration_seconds: int | None = None,
) -> dict[str, Any]:
    """Executes media extraction and download within an isolated scratchpad.

    Returns:
        Extracted media info dictionary from yt-dlp.

    Raises:
        DownloadCancelledException: If user cancelled the task.
        Exception: If download fails.
    """
    install_ssrf_redirect_protection()
    opts = build_ydl_options(
        job_id=job_id,
        temp_dir=temp_dir,
        target_format=target_format,
        is_playlist=is_playlist,
        selected_indices=selected_indices,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        profile=profile,
        quality=quality,
        video_container=video_container,
        video_resolution=video_resolution,
        available_heights=available_heights,
        max_filesize_bytes=max_filesize_bytes,
        max_duration_seconds=max_duration_seconds,
    )

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return info or {}


def is_explicit_playlist_url(url: str) -> bool:
    """Returns True when the URL itself unambiguously identifies a playlist/album container."""
    from urllib.parse import parse_qs, urlparse

    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    qs = parse_qs(parsed.query or "")

    if "youtube.com" in host or "youtu.be" in host:
        if path.startswith("/playlist") and qs.get("list"):
            return True
        if "music.youtube.com" in host and path.startswith("/browse/vl"):
            return True
        return False

    if "soundcloud.com" in host and "/sets/" in path:
        return True
    if "bandcamp.com" in host and "/album/" in path:
        return True
    return False


def extract_media_info(
    url: str,
    is_playlist: bool = False,
    playlist_start: int | None = None,
    playlist_end: int | None = None,
) -> dict[str, Any]:
    """Extracts media metadata without downloading streams."""
    install_ssrf_redirect_protection()
    effective_playlist = bool(is_playlist or is_explicit_playlist_url(url))
    effective_end = (
        int(playlist_end)
        if playlist_end is not None and playlist_end > 0
        else settings.MAX_PLAYLIST_ITEMS
    )
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "cachedir": False,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "noplaylist": not effective_playlist,
        "playlistend": effective_end,
        "socket_timeout": settings.SOCKET_TIMEOUT,
        "allowed_protocols": ["http", "https"],
        "hls_prefer_native": True,
        "external_downloader": "native",
    }
    if playlist_start is not None and playlist_start >= 1:
        opts["playliststart"] = int(playlist_start)
    # Optional outbound proxy and cookies configuration (INF-01)
    if settings.YTDLP_PROXY:
        opts["proxy"] = settings.YTDLP_PROXY

    if settings.YTDLP_COOKIES_PATH:
        cookie_path = Path(settings.YTDLP_COOKIES_PATH)
        if not cookie_path.exists() or not cookie_path.is_file():
            raise FileNotFoundError(
                f"Configured YTDLP_COOKIES_PATH file not found: {cookie_path}"
            )
        opts["cookiefile"] = str(cookie_path)

    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False) or {}
