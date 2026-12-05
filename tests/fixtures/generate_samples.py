"""用 ffmpeg 生成虚构音频样例（无任何真实人物/企业信息）。

样例全部是合成正弦波，只用于验证接口行为；生成结果缓存在 tests/.cache/samples，
重复运行不会重复编码。超时长样例 4 小时 6 分 30 秒，用 8kHz 单声道 FLAC 压缩后约 48MB。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CACHE = Path(__file__).resolve().parent.parent / ".cache" / "samples"

# 名称 -> (ffmpeg 参数, 期望时长秒)
SPECS: dict[str, tuple[list[str], float]] = {
    "sample-speech.mp3": ([
        "-f", "lavfi", "-i", "sine=frequency=330:duration=10",
        "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "96k",
    ], 10.0),
    "sample-interview.m4a": ([
        "-f", "lavfi", "-i", "sine=frequency=392:duration=12",
        "-ac", "1", "-ar", "44100", "-c:a", "aac", "-b:a", "96k",
    ], 12.0),
    "sample-room.wav": ([
        "-f", "lavfi", "-i", "sine=frequency=440:duration=15",
        "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
    ], 15.0),
    "sample-stream.aac": ([
        "-f", "lavfi", "-i", "sine=frequency=523:duration=7",
        "-ac", "1", "-ar", "8000", "-c:a", "aac", "-b:a", "32k", "-f", "adts",
    ], 7.0),
    "sample-archive.flac": ([
        "-f", "lavfi", "-i", "sine=frequency=261:duration=9",
        "-ac", "1", "-c:a", "flac",
    ], 9.0),
    "sample-video.mp4": ([
        "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=5",
        "-c:a", "aac", "-c:v", "libx264", "-shortest",
    ], 5.0),
    "sample-long.flac": ([
        "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=8000:duration=14790",
        "-ac", "1", "-c:a", "flac", "-compression_level", "8",
    ], 14790.0),
    "sample-multipart.wav": ([
        "-f", "lavfi", "-i", "sine=frequency=300:duration=150",
        "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
    ], 150.0),
}


def build(name: str, force: bool = False) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    target = CACHE / name
    if target.exists() and target.stat().st_size > 0 and not force:
        return target
    args, _ = SPECS[name]
    command = ["ffmpeg", "-y", "-v", "error", *args, str(target)]
    completed = subprocess.run(command, capture_output=True, check=False)
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace")
        raise RuntimeError(f"生成样例 {name} 失败: {detail}")
    return target


def build_all(force: bool = False) -> dict[str, Path]:
    return {name: build(name, force=force) for name in SPECS}


def main() -> int:
    for name, path in build_all().items():
        print(f"{name}\t{path.stat().st_size}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
