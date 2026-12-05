"""ffprobe 封装：用真实 ffprobe 读容器格式、流类型与时长。

设计要点：
1. 只看容器/编码，不信任文件名后缀——把 mp4 改名成 .m4a 仍会被判定为含视频流而拒绝。
2. 时长优先取 format.duration，缺失时回退到音频流的 duration，再回退到 duration_ts/time_base。
3. 子进程超时、可执行文件缺失、输出非 JSON 都转成 ProbeError，由上层映射成 422。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class ProbeError(RuntimeError):
    """ffprobe 无法识别文件或执行失败。"""

    def __init__(self, message: str, *, unreadable: bool = True) -> None:
        super().__init__(message)
        self.unreadable = unreadable


@dataclass(frozen=True)
class ProbeResult:
    duration_ms: int
    container: str
    audio_codec: str
    has_video: bool
    audio_streams: int
    raw_format: dict = field(default_factory=dict)


# ffprobe 的 format_name 是一个逗号分隔的候选列表；这里把「可接受的容器」与
# 「该容器下可接受的音频编码」分开声明，避免 aac 文件被 mov 容器规则误放行。
CONTAINER_RULES: dict[str, set[str]] = {
    "mp3": {"mp3", "mp3float", "mp2"},
    "wav": {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le", "pcm_f64le", "pcm_s16be"},
    "flac": {"flac"},
    "aac": {"aac", "aac_latm"},
    "m4a": {"aac", "alac", "mp3"},
}

MP4_FAMILY = {"mov", "mp4", "m4a", "3gp", "3g2", "mj2", "m4b", "ismv", "isma"}


def _ffprobe_path(binary: str) -> str:
    resolved = shutil.which(binary)
    if not resolved:
        raise ProbeError(f"找不到 ffprobe 可执行文件（{binary}），请安装 ffmpeg 或设置 FFPROBE_BIN", unreadable=False)
    return resolved


def _duration_ms_from(payload: dict) -> int | None:
    fmt = payload.get("format") or {}
    for candidate in (fmt.get("duration"),):
        value = _to_seconds(candidate)
        if value is not None:
            return int(round(value * 1000))
    for stream in payload.get("streams") or []:
        if stream.get("codec_type") != "audio":
            continue
        value = _to_seconds(stream.get("duration"))
        if value is not None:
            return int(round(value * 1000))
        ts = stream.get("duration_ts")
        time_base = stream.get("time_base")
        if ts and time_base and "/" in str(time_base):
            num, _, den = str(time_base).partition("/")
            try:
                total = int(ts) / int(den) * int(num)
            except (ValueError, ZeroDivisionError):
                continue
            return int(round(total * 1000))
    return None


def _to_seconds(value: object) -> float | None:
    if value in (None, "", "N/A"):
        return None
    try:
        seconds = float(str(value))
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return seconds


def run_ffprobe(
    path: Path,
    *,
    binary: str = "ffprobe",
    timeout_seconds: int = 30,
) -> ProbeResult:
    """对本地文件跑一次 ffprobe 并归一化结果。"""
    if not path.is_file():
        raise ProbeError("待探测的文件不存在")
    executable = _ffprobe_path(binary)
    command = [
        executable,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        completed = subprocess.run(  # noqa: S603 - 参数全部来自可信配置与临时文件路径
            command,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProbeError("ffprobe 探测超时") from exc
    except OSError as exc:
        raise ProbeError(f"ffprobe 无法启动: {exc}", unreadable=False) from exc

    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", "replace").strip().splitlines()
        detail = stderr[-1] if stderr else f"退出码 {completed.returncode}"
        raise ProbeError(f"ffprobe 无法解析该文件: {detail}")

    try:
        payload = json.loads(completed.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError("ffprobe 输出不是合法 JSON") from exc

    streams = payload.get("streams") or []
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not audio_streams:
        raise ProbeError("文件中没有音频流")
    has_video = any(s.get("codec_type") == "video" for s in streams)

    duration_ms = _duration_ms_from(payload)
    if duration_ms is None:
        raise ProbeError("无法从文件读取音频时长")

    fmt = payload.get("format") or {}
    container = str(fmt.get("format_name") or "").split(",")[0].strip().lower()
    audio_codec = str(audio_streams[0].get("codec_name") or "").strip().lower()
    return ProbeResult(
        duration_ms=duration_ms,
        container=container,
        audio_codec=audio_codec,
        has_video=has_video,
        audio_streams=len(audio_streams),
        raw_format=fmt,
    )


def container_is_acceptable(declared_format: str, result: ProbeResult) -> tuple[bool, str]:
    """容器与编码是否与声明格式一致。返回 (是否通过, 原因)。"""
    if result.has_video:
        return False, f"包含视频流（容器 {result.container or 'unknown'}）"
    allowed = CONTAINER_RULES.get(declared_format)
    if allowed is None:
        return False, f"未知的声明格式 {declared_format}"
    if result.audio_codec not in allowed:
        return False, f"音频编码 {result.audio_codec or 'unknown'} 与 {declared_format} 不符"
    if declared_format == "m4a" and result.container not in MP4_FAMILY:
        return False, f"容器 {result.container} 不是 m4a/mp4 家族"
    if declared_format in {"mp3", "wav", "flac", "aac"} and result.container in MP4_FAMILY:
        return False, f"容器 {result.container} 与 {declared_format} 不符"
    return True, ""


__all__ = [
    "CONTAINER_RULES",
    "ProbeError",
    "ProbeResult",
    "container_is_acceptable",
    "run_ffprobe",
]
