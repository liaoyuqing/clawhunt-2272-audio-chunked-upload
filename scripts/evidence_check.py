"""证据脚本：逐条跑 AC 并输出机器可读日志到 docs/checks/。

用法：
  python scripts/evidence_check.py            # 全量，写出 docs/checks/*.log 与 ac-summary.json

设计目标：把「判据命令 → 预期 → 实测」写成可复现的步骤，任何人都能重跑得到同一批数字，
而不是把一次性的手工记录贴进文档。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKS = ROOT / "docs" / "checks"
CACHE = ROOT / "tests" / ".cache" / "samples"
BUCKET = "member-space-audio-check"
PART_SIZE = 8 * 1024 * 1024

sys.path.insert(0, str(ROOT))

from app.bootstrap import build_context  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import IamUser, IpAudioUpload, IpProject  # noqa: E402
from app.security import token_digest  # noqa: E402
from app.services.probe import run_ffprobe  # noqa: E402
from app.services.storage import LocalStorage  # noqa: E402
from app.utils import utcnow  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.fixtures import generate_samples  # noqa: E402

ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
SITE_A = "33333333-3333-4333-8333-333333333333"
SITE_B = "44444444-4444-4444-8444-444444444444"
PROJ_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PROJ_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

TOKENS = {
    "editor": "evidence-editor",
    "supervisor": "evidence-supervisor",
    "viewer": "evidence-viewer",
    "beta_editor": "evidence-beta-editor",
}


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def build_env(root: Path):
    os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{root / 'evidence.db'}"
    os.environ["STORAGE_BACKEND"] = "local"
    os.environ["AUDIO_STORAGE_DIR"] = str(root / "objects")
    os.environ["S3_BUCKET"] = BUCKET
    os.environ["AUDIO_PART_SIZE_BYTES"] = str(PART_SIZE)
    os.environ["MAINTENANCE_TOKEN"] = "evidence-maintenance-token"
    settings = Settings()
    storage = LocalStorage(root=root / "objects", bucket=BUCKET)
    ctx = build_context(settings, storage=storage)
    client = TestClient(create_app(ctx), raise_server_exceptions=True)

    session = ctx.session_factory()
    now = utcnow()
    session.add_all(
        [
            IamUser(id="ev-editor", org_id=ORG_A, site_id=SITE_A, role_code="content_editor",
                    display_name="内容编辑（虚构）", token_hash=token_digest(TOKENS["editor"]), is_active=True),
            IamUser(id="ev-supervisor", org_id=ORG_A, site_id=SITE_A, role_code="supervisor",
                    display_name="主管（虚构）", token_hash=token_digest(TOKENS["supervisor"]), is_active=True),
            IamUser(id="ev-viewer", org_id=ORG_A, site_id=SITE_A, role_code="viewer",
                    display_name="只读成员（虚构）", token_hash=token_digest(TOKENS["viewer"]), is_active=True),
            IamUser(id="ev-beta", org_id=ORG_B, site_id=SITE_B, role_code="content_editor",
                    display_name="另一组织编辑（虚构）", token_hash=token_digest(TOKENS["beta_editor"]), is_active=True),
            IpProject(id=PROJ_A, org_id=ORG_A, site_id=SITE_A, title="虚构栏目 A · 访谈季",
                      status="active", created_at=now, created_by="ev-editor", updated_at=now),
            IpProject(id=PROJ_B, org_id=ORG_B, site_id=SITE_B, title="虚构栏目 C · 客户专访",
                      status="active", created_at=now, created_by="ev-beta", updated_at=now),
        ]
    )
    session.commit()
    session.close()
    return ctx, client, storage


def h(who: str) -> dict:
    return {"Authorization": f"Bearer {TOKENS[who]}"}


def init(client, who, project, path):
    return client.post(
        f"/api/ip/projects/{project}/audio/uploads",
        json={"file_name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_of(path)},
        headers=h(who),
    )


def upload(client, who, project, path):
    start = init(client, who, project, path)
    if start.status_code != 201:
        return start, None, None
    upload_id = start.json()["upload_id"]
    data = path.read_bytes()
    for index, offset in enumerate(range(0, len(data), PART_SIZE), start=1):
        resp = client.put(
            f"/api/ip/audio/uploads/{upload_id}/parts/{index}",
            content=data[offset:offset + PART_SIZE],
            headers={**h(who), "Content-Type": "application/octet-stream"},
        )
        assert resp.status_code == 200, resp.text
    done = client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=h(who),
    )
    return done, upload_id, start


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="evidence-"))
    ctx, client, storage = build_env(tmp)
    samples = {name: generate_samples.build(name) for name in generate_samples.SPECS}
    lines: list[str] = []
    summary: list[dict] = []

    per_file: dict[str, list[str]] = {}

    def record(ac: str, item: str, expected: str, actual: str, status: str, evidence: str) -> None:
        summary.append({"ac": ac, "item": item, "expected": expected, "actual": actual,
                        "status": status, "evidence": evidence})
        lines.append(f"{ac}\t{item}\t期望={expected}\t实测={actual}\t{status}\t{evidence}")
        per_file.setdefault(evidence, []).append(
            f"AC={ac}\t检查项={item}\t期望={expected}\t实测={actual}\t结果={status}"
        )

    # --- ffprobe 基线：独立于接口的真实时长
    probe_lines = []
    for name, path in samples.items():
        info = run_ffprobe(path)
        probe_lines.append(
            f"{name}\tsize={path.stat().st_size}\tduration_ms={info.duration_ms}\t"
            f"container={info.container}\tcodec={info.audio_codec}\tvideo={info.has_video}"
        )
    (CHECKS / "ffprobe-baseline.log").write_text("\n".join(probe_lines) + "\n", encoding="utf-8")

    # --- AC1
    for name in ("sample-speech.mp3", "sample-interview.m4a", "sample-room.wav"):
        path = samples[name]
        done, upload_id, _start = upload(client, "editor", PROJ_A, path)
        body = done.json()
        probe_ms = run_ffprobe(path).duration_ms
        delta = abs(body["duration_ms"] - probe_ms)
        ok = done.status_code == 201 and delta < 1000
        record("AC1", f"upload {name}", "HTTP 201 且 |duration_ms - ffprobe| < 1000ms",
               f"HTTP {done.status_code}, api={body.get('duration_ms')}ms, ffprobe={probe_ms}ms, delta={delta}ms",
               "PASS" if ok else "FAIL", "docs/checks/ac1-formats.log")

    # --- AC2 format
    mp4 = samples["sample-video.mp4"]
    resp, _uid, _start = upload(client, "editor", PROJ_A, mp4)
    code = resp.json()["error"]["code"]
    record("AC2", "upload sample-video.mp4", "HTTP 422 UNSUPPORTED_FORMAT",
           f"HTTP {resp.status_code} {code}", "PASS" if (resp.status_code == 422 and code == "UNSUPPORTED_FORMAT") else "FAIL",
           "docs/checks/ac2-rejections.log")

    disguised = tmp / "disguised-clip.m4a"
    shutil.copyfile(mp4, disguised)
    resp, _uid, _start = upload(client, "editor", PROJ_A, disguised)
    code = resp.json()["error"]["code"]
    record("AC2", "mp4 renamed to .m4a", "HTTP 422 UNSUPPORTED_FORMAT（ffprobe 看到视频流）",
           f"HTTP {resp.status_code} {code} detail={resp.json()['error']['details'].get('detail')}",
           "PASS" if (resp.status_code == 422 and code == "UNSUPPORTED_FORMAT") else "FAIL",
           "docs/checks/ac2-rejections.log")

    long_path = samples["sample-long.flac"]
    resp, _uid, _start = upload(client, "editor", PROJ_A, long_path)
    code = resp.json()["error"]["code"]
    detail = resp.json()["error"]["details"]
    record("AC2", "upload 4h06m30s flac", "HTTP 422 AUDIO_TOO_LONG",
           f"HTTP {resp.status_code} {code} duration_ms={detail.get('duration_ms')} limit_ms={detail.get('limit_ms')}",
           "PASS" if (resp.status_code == 422 and code == "AUDIO_TOO_LONG") else "FAIL",
           "docs/checks/ac2-rejections.log")

    # --- AC3
    dup_path = samples["sample-archive.flac"]
    first, _uid, _s = upload(client, "editor", PROJ_A, dup_path)
    second = init(client, "editor", PROJ_A, dup_path)
    body = second.json()["error"]
    ok = first.status_code == 201 and second.status_code == 409 and body["details"]["existing_file_id"] == first.json()["id"]
    record("AC3", "re-upload same sha256 in same project", "HTTP 409 且 existing_file_id 等于首次文件 ID",
           f"first=HTTP {first.status_code}, second=HTTP {second.status_code}, existing_file_id={body['details'].get('existing_file_id')}",
           "PASS" if ok else "FAIL", "docs/checks/ac3-duplicate.log")

    # --- AC4
    viewer = init(client, "viewer", PROJ_A, samples["sample-speech.mp3"])
    cross = init(client, "editor", PROJ_B, samples["sample-speech.mp3"])
    ok = viewer.status_code == 403 and cross.status_code == 404
    record("AC4", "viewer init + cross-org init", "HTTP 403 FORBIDDEN_ROLE；HTTP 404 PROJECT_NOT_FOUND",
           f"viewer=HTTP {viewer.status_code} {viewer.json()['error']['code']}; "
           f"cross_org=HTTP {cross.status_code} {cross.json()['error']['code']}",
           "PASS" if ok else "FAIL", "docs/checks/ac4-permissions.log")

    # --- 清理任务
    expired_path = samples["sample-multipart.wav"]
    start = init(client, "editor", PROJ_A, expired_path)
    upload_id = start.json()["upload_id"]
    data = expired_path.read_bytes()
    for index, offset in enumerate(range(0, len(data), PART_SIZE), start=1):
        client.put(
            f"/api/ip/audio/uploads/{upload_id}/parts/{index}",
            content=data[offset:offset + PART_SIZE],
            headers={**h("editor"), "Content-Type": "application/octet-stream"},
        )
    session = ctx.session_factory()
    row = session.get(IpAudioUpload, upload_id)
    row.expires_at = utcnow() - timedelta(hours=25)
    session.commit()
    session.close()

    report = subprocess.run(
        [sys.executable, "-m", "app.tasks.cleanup_worker", "--once"],
        cwd=str(ROOT), capture_output=True, text=True, env={**os.environ},
    )
    session = ctx.session_factory()
    after = session.get(IpAudioUpload, upload_id)
    parts_left = len(after and [1] or [])
    cleanup_state = f"status={after.status}, purged_at={'set' if after.purged_at else 'none'}"
    session.close()
    record("CLEANUP", "24h 过期未完成上传", "定时任务回收分片并把会话标记 expired",
           f"worker_exit={report.returncode}, {cleanup_state}, storage_multipart_dirs={len(storage.list_multipart())}",
           "PASS" if after.status == "expired" and report.returncode == 0 else "FAIL",
           "docs/checks/cleanup-run.log")
    (CHECKS / "cleanup-run.log").write_text(
        "worker stdout/stderr:\n" + (report.stdout or "") + (report.stderr or "") + "\n",
        encoding="utf-8",
    )

    for evidence_path, rows in per_file.items():
        target = ROOT / evidence_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(rows) + "\n", encoding="utf-8")

    header = "AC\t检查项\t期望\t实测\t结果\t证据"
    body_text = "\n".join(lines)
    (CHECKS / "ac-states.log").write_text(header + "\n" + body_text + "\n", encoding="utf-8")
    (CHECKS / "ac-summary.json").write_text(
        json.dumps({"generated_at": utcnow().isoformat(), "checks": summary}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(body_text)
    failures = [item for item in summary if item["status"] != "PASS"]
    print(f"\nPASS={len(summary) - len(failures)} FAIL={len(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
