"""AC2：mp4 → 422 UNSUPPORTED_FORMAT；超 4 小时 → 422 AUDIO_TOO_LONG。

两个错误都在「写 ip_audio_files 之前」发生，且失败后合并出来的对象会被删掉，
不会留下半成品文件——test_ac2_long_upload_is_not_persisted 专门验证这一点。
"""
from __future__ import annotations

import shutil

from .conftest import (
    PART_SIZE,
    PROJECT_ALPHA,
    Env,
    init_upload,
    put_parts,
    sha256_of,
    upload_file,
)


def _objects(env: Env) -> list[str]:
    root = env.tmp / "objects" / "member-space-audio-test"
    if not root.exists():
        return []
    return [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()]


def test_ac2_mp4_file_rejected_with_unsupported_format(env: Env, samples) -> None:
    """扩展名就是 mp4：初始化阶段直接 422，连分片都不该开始。"""
    path = samples["sample-video.mp4"]
    response = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json={"file_name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_of(path)},
        headers=env.headers("editor"),
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "UNSUPPORTED_FORMAT"
    assert error["details"]["allowed_formats"] == ["mp3", "m4a", "wav", "aac", "flac"]


def test_ac2_mp4_disguised_as_m4a_rejected_at_complete(env: Env, samples) -> None:
    """把 mp4 改名成 .m4a：初始化放行，但 ffprobe 看到视频流后必须拒绝。"""
    source = samples["sample-video.mp4"]
    disguised = env.tmp / "disguised-interview.m4a"
    shutil.copyfile(source, disguised)
    result = upload_file(env.client, env.headers("editor"), PROJECT_ALPHA, disguised)
    assert result["complete"].status_code == 422, result["complete"].text
    error = result["complete"].json()["error"]
    assert error["code"] == "UNSUPPORTED_FORMAT"
    assert "视频流" in error["details"]["detail"]


def test_ac2_renamed_text_file_rejected(env: Env) -> None:
    """不是音频的字节流改名成 .mp3，ffprobe 解析失败 → UNSUPPORTED_FORMAT。"""
    fake = env.tmp / "not-audio.mp3"
    fake.write_bytes(b"this is not an audio container\n" * 200)
    result = upload_file(env.client, env.headers("editor"), PROJECT_ALPHA, fake)
    assert result["complete"].status_code == 422, result["complete"].text
    assert result["complete"].json()["error"]["code"] == "UNSUPPORTED_FORMAT"


def test_ac2_audio_longer_than_four_hours_rejected(env: Env, samples) -> None:
    """4 小时 6 分 30 秒的样例：分片全部收齐、sha256 正确，仍然必须 422 AUDIO_TOO_LONG。"""
    path = samples["sample-long.flac"]
    headers = env.headers("editor")
    result = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert result["complete"].status_code == 422, result["complete"].text
    error = result["complete"].json()["error"]
    assert error["code"] == "AUDIO_TOO_LONG"
    assert error["details"]["duration_ms"] > 4 * 60 * 60 * 1000
    assert error["details"]["limit_ms"] == 4 * 60 * 60 * 1000


def test_ac2_long_upload_is_not_persisted(env: Env, samples) -> None:
    """被拒的超长文件不能进 ip_audio_files，也不能在对象存储里留下 raw 对象。"""
    path = samples["sample-long.flac"]
    headers = env.headers("editor")
    result = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert result["complete"].status_code == 422
    listing = env.client.get(f"/api/ip/projects/{PROJECT_ALPHA}/audio/files", headers=headers)
    assert listing.status_code == 200
    assert listing.json() == []
    leftovers = [key for key in _objects(env) if key.endswith("/raw")]
    assert leftovers == []


def test_ac2_file_over_two_gigabytes_rejected_at_init(env: Env) -> None:
    response = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json={"file_name": "huge-session.wav", "size_bytes": 2 * 1024 * 1024 * 1024 + 1},
        headers=env.headers("editor"),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_ac2_incomplete_parts_rejected(env: Env, samples) -> None:
    path = samples["sample-multipart.wav"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    total = init.json()["total_parts"]
    assert total >= 2
    data = path.read_bytes()
    for index in range(1, total):
        start = (index - 1) * PART_SIZE
        response = env.client.put(
            f"/api/ip/audio/uploads/{upload_id}/parts/{index}",
            content=data[start : start + PART_SIZE],
            headers={**headers, "Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    done = env.client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=headers,
    )
    assert done.status_code == 422
    error = done.json()["error"]
    assert error["code"] == "INCOMPLETE_PARTS"
    assert error["details"]["missing_parts"] == [total]


def test_ac2_checksum_mismatch_rejected(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    put_parts(env.client, headers, upload_id, path)
    done = env.client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": "0" * 64},
        headers=headers,
    )
    assert done.status_code == 422
    assert done.json()["error"]["code"] == "CHECKSUM_MISMATCH"


def test_ac2_part_size_mismatch_rejected(env: Env) -> None:
    """非最后一片必须是满 8MB，少一个字节也必须拒。"""
    fake = env.tmp / "partial.wav"
    fake.write_bytes(b"\x00" * (PART_SIZE + 10))
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, fake)
    upload_id = init.json()["upload_id"]
    response = env.client.put(
        f"/api/ip/audio/uploads/{upload_id}/parts/1",
        content=b"\x00" * 1024,
        headers={**headers, "Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PART_SIZE_MISMATCH"
    assert response.json()["error"]["details"]["expected_bytes"] == PART_SIZE


def test_ac2_part_number_out_of_range_rejected(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    response = env.client.put(
        f"/api/ip/audio/uploads/{upload_id}/parts/9",
        content=b"0",
        headers={**headers, "Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_PART_NUMBER"
