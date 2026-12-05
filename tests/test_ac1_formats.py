"""AC1：mp3 / m4a / wav 三个样例上传成功，duration_ms 与 ffprobe 误差 < 1 秒。"""
from __future__ import annotations

import pytest

from .conftest import (
    PROJECT_ALPHA,
    Env,
    ffprobe_duration_ms,
    init_upload,
    put_parts,
    sha256_of,
    upload_file,
)

AC1_CASES = [
    ("editor", "sample-speech.mp3"),
    ("editor", "sample-interview.m4a"),
    ("supervisor", "sample-room.wav"),
]


@pytest.mark.parametrize(("who", "sample_name"), AC1_CASES)
def test_ac1_upload_succeeds_and_duration_matches_ffprobe(env: Env, samples, who: str, sample_name: str) -> None:
    path = samples[sample_name]
    headers = env.headers(who)
    result = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert result["complete"].status_code == 201, result["complete"].text
    body = result["complete"].json()

    probe_ms = ffprobe_duration_ms(path)
    assert body["duration_ms"] == pytest.approx(probe_ms, abs=1000)
    # 同时对「接口自报值」与「独立 ffprobe 值」做硬断言，避免只比较自己
    assert abs(body["duration_ms"] - probe_ms) < 1000
    assert body["size_bytes"] == path.stat().st_size
    assert body["sha256"] == sha256_of(path)
    assert body["format"] == path.suffix.lstrip(".").lower()
    assert body["bucket"] == "member-space-audio-test"
    assert body["storage_backend"] == "local"
    assert body["object_key"].startswith("org/")


@pytest.mark.parametrize(("who", "sample_name"), [("editor", "sample-stream.aac"), ("editor", "sample-archive.flac")])
def test_ac1_extra_formats_also_accepted(env: Env, samples, who: str, sample_name: str) -> None:
    """aac 与 flac 属于白名单，虽不在 AC1 三样例内，也一并验证。"""
    path = samples[sample_name]
    result = upload_file(env.client, env.headers(who), PROJECT_ALPHA, path)
    assert result["complete"].status_code == 201, result["complete"].text
    assert abs(result["complete"].json()["duration_ms"] - ffprobe_duration_ms(path)) < 1000


def test_init_returns_part_size_and_upload_id(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    response = init_upload(env.client, env.headers("editor"), PROJECT_ALPHA, path)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["part_size_bytes"] == 8 * 1024 * 1024
    assert body["total_parts"] == 1
    assert body["upload_id"]
    assert body["part_url_template"].endswith(f"/{body['upload_id']}/parts/{{n}}")
    assert body["complete_url"].endswith(f"/audio/uploads/{body['upload_id']}/complete")


def test_init_requires_auth(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    response = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json={"file_name": path.name, "size_bytes": path.stat().st_size},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


def test_status_endpoint_reports_progress(env: Env, samples) -> None:
    path = samples["sample-multipart.wav"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    assert init.json()["total_parts"] >= 2
    put_parts(env.client, headers, upload_id, path)
    status = env.client.get(f"/api/ip/audio/uploads/{upload_id}", headers=headers)
    assert status.status_code == 200
    body = status.json()
    assert body["uploaded_parts"] == body["total_parts"]
    assert body["missing_parts"] == []
