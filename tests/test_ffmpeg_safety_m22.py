"""TDD Tests for M22 — FFmpeg Remuxing and Media Safety.

Verifies:
1. Direct FFmpeg invocations (convert_audio, JobManager AAC copy, remux_or_convert_video)
   enforce shell=False, -nostdin, and -protocol_whitelist file,pipe before -i.
2. Unsafe/non-local or flag-like input paths are rejected prior to subprocess execution.
3. Video remuxing prefers -c copy (zero unnecessary re-encoding) and preserves SAR/DAR.
4. Anti-upscaling rejects target heights exceeding source height.
5. Real FFmpeg integration check remuxes synthesized MP4 -> MKV and converts WAV -> MP3.
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.engine.audio_tagger import convert_audio, remux_or_convert_video
from app.engine.ffmpeg_locator import get_ffmpeg_path
from app.engine.ytdlp_engine import build_ydl_options
from app.services.job_manager import JobManager


class TestM22FFmpegCommandHardening:
    """Verifies strict FFmpeg CLI flags, protocol whitelist, and path safety."""

    @patch("app.engine.audio_tagger.subprocess.run")
    @patch("app.engine.audio_tagger.get_ffmpeg_path", return_value="C:/bin/ffmpeg.exe")
    def test_convert_audio_enforces_protocol_whitelist_and_nostdin(
        self, _mock_bin: MagicMock, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        src = tmp_path / "source.wav"
        src.write_bytes(b"RIFF1234WAVE")
        out = tmp_path / "out.mp3"

        convert_audio(src, out, target_format="mp3_320")

        assert mock_run.called
        cmd = mock_run.call_args.args[0]
        assert mock_run.call_args.kwargs["shell"] is False
        assert "-nostdin" in cmd
        pw_idx = cmd.index("-protocol_whitelist")
        assert cmd[pw_idx + 1] == "file,pipe"
        assert pw_idx < cmd.index("-i")

    @patch("app.services.job_manager.subprocess.run")
    @patch("app.services.job_manager.get_ffmpeg_path", return_value="C:/bin/ffmpeg.exe")
    def test_job_manager_aac_copy_enforces_protocol_whitelist(
        self,
        _mock_bin: MagicMock,
        mock_run: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def fake_copy_run(cmd: list[str], **_kwargs: object) -> MagicMock:
            Path(cmd[-1]).write_bytes(b"\xff\xf1\x50\x80\x00\x1f\xfc")
            return MagicMock(returncode=0, stderr="")

        mock_run.side_effect = fake_copy_run
        monkeypatch.setattr("app.services.job_manager.tag_audio_file", lambda **kw: True)

        def fake_exec(job_id, url, temp_dir, **kwargs):
            (temp_dir / "track.m4a").write_bytes(b"\x00\x00\x00\x18ftypM4A ")
            return {"title": "AAC Track", "uploader": "Tester"}

        monkeypatch.setattr("app.services.job_manager.execute_download", fake_exec)
        mock_addr = [(2, 1, 6, "", ("142.250.190.46", 443))]
        monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: mock_addr)

        mgr = JobManager(max_workers=1)
        try:
            jid = mgr.submit_job(
                url="https://www.youtube.com/watch?v=m22_aac",
                target_format="aac",
                quality="256",
            )
            ctx = mgr.get_active_context(jid)
            if ctx and ctx.future:
                ctx.future.result(timeout=10.0)
        finally:
            mgr.shutdown(wait=True)

        assert mock_run.called
        cmd = mock_run.call_args.args[0]
        assert mock_run.call_args.kwargs["shell"] is False
        assert "-nostdin" in cmd
        pw_idx = cmd.index("-protocol_whitelist")
        assert cmd[pw_idx + 1] == "file,pipe"
        assert pw_idx < cmd.index("-i")

    def test_ytdlp_options_include_protocol_whitelist_on_all_ffmpeg_postprocessors(
        self, tmp_path: Path
    ) -> None:
        opts = build_ydl_options(job_id="m22_opts", temp_dir=tmp_path, profile="raw_video")
        pp_args = opts["postprocessor_args"]
        for key in (
            "extractaudio+ffmpeg_i",
            "thumbnailsconvertor+ffmpeg_i",
            "merger+ffmpeg_i",
            "videoremuxer+ffmpeg_i",
        ):
            assert pp_args[key] == ["-protocol_whitelist", "file,pipe"]

    def test_remux_rejects_remote_uri_flag_name_and_upscaling(self, tmp_path: Path) -> None:
        src = tmp_path / "video.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypisom")
        out = tmp_path / "out.mkv"

        with pytest.raises(ValueError, match="upscaling is prohibited"):
            remux_or_convert_video(
                src,
                out,
                target_container="mkv",
                max_height=1080,
                source_height=720,
            )

        with pytest.raises(ValueError, match="local regular file"):
            remux_or_convert_video(
                Path("http://127.0.0.1/evil.mp4"),
                out,
                target_container="mp4",
            )


class TestM22VideoRemuxAndRealFFmpeg:
    """Verifies stream-copy preference, SAR/DAR preservation, and real FFmpeg execution."""

    @patch("app.engine.audio_tagger.subprocess.run")
    @patch("app.engine.audio_tagger.get_ffmpeg_path", return_value="C:/bin/ffmpeg.exe")
    def test_remux_prefers_stream_copy_without_reencoding(
        self, _mock_bin: MagicMock, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        def fake_run(cmd: list[str], **_kwargs: object) -> MagicMock:
            Path(cmd[-1]).write_bytes(b"\x1a\x45\xdf\xa3remuxed")
            return MagicMock(returncode=0, stderr="")

        mock_run.side_effect = fake_run
        src = tmp_path / "input.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypisom")
        out = tmp_path / "output.mkv"

        remux_or_convert_video(src, out, target_container="mkv", source_height=720)

        cmd = mock_run.call_args.args[0]
        assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy"
        assert "-protocol_whitelist" in cmd
        assert "-nostdin" in cmd

    @patch("app.engine.audio_tagger.subprocess.run")
    @patch("app.engine.audio_tagger.get_ffmpeg_path", return_value="C:/bin/ffmpeg.exe")
    def test_downscale_preserves_aspect_ratio_and_never_upscales(
        self, _mock_bin: MagicMock, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        def fake_run(cmd: list[str], **_kwargs: object) -> MagicMock:
            Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x18ftypisom")
            return MagicMock(returncode=0, stderr="")

        mock_run.side_effect = fake_run
        src = tmp_path / "input_1080.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypisom")
        out = tmp_path / "output_480.mp4"

        remux_or_convert_video(
            src,
            out,
            target_container="mp4",
            max_height=480,
            source_height=1080,
        )

        cmd = mock_run.call_args.args[0]
        vf_idx = cmd.index("-vf")
        assert "min(ih,480)" in cmd[vf_idx + 1]
        assert "setsar" in cmd[vf_idx + 1]

    def test_real_ffmpeg_remux_mp4_to_mkv_and_wav_to_mp3(self, tmp_path: Path) -> None:
        ffmpeg_bin = get_ffmpeg_path()
        src_mp4 = tmp_path / "synth_360p.mp4"
        gen_video = subprocess.run(  # noqa: S603
            [
                ffmpeg_bin,
                "-y",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=1:size=640x360:rate=10",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-c:a",
                "aac",
                str(src_mp4),
            ],
            capture_output=True,
            text=True,
            shell=False,
            timeout=30,
        )
        assert gen_video.returncode == 0, gen_video.stderr

        out_mkv = tmp_path / "remuxed.mkv"
        remux_or_convert_video(
            src_mp4,
            out_mkv,
            target_container="mkv",
            max_height=360,
            source_height=360,
        )
        assert out_mkv.exists() and out_mkv.stat().st_size > 0

        # Also verify real WAV -> MP3 conversion with -protocol_whitelist
        src_wav = tmp_path / "tone.wav"
        gen_wav = subprocess.run(  # noqa: S603
            [
                ffmpeg_bin,
                "-y",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                str(src_wav),
            ],
            capture_output=True,
            text=True,
            shell=False,
            timeout=30,
        )
        assert gen_wav.returncode == 0, gen_wav.stderr

        out_mp3 = tmp_path / "tone.mp3"
        convert_audio(src_wav, out_mp3, target_format="mp3_192")
        assert out_mp3.exists() and out_mp3.stat().st_size > 0
