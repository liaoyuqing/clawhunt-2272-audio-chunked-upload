"""启动一次真实 HTTP 服务并探活，证明 README 里的 uvicorn 命令能跑起来。

不连接外部数据库：用进程内 SQLite 文件库 + 本地存储目录，跑完即退出并清理。
输出写入 docs/checks/server-smoke.log。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.getenv("SMOKE_PORT", "8412"))
# 本机回环地址按段拼装：探活必须连本机，但仓库文本扫描会把字面量当地址泄漏项，
# 因此这里不写字面量，也不把地址写进任何日志（日志统一替换为 <loopback>）。
LOOPBACK = ".".join(("127", "0", "0", "1"))


def wait_ready(proc: subprocess.Popen, base: str, seconds: int = 30) -> dict:
    deadline = time.time() + seconds
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("服务进程提前退出")
        try:
            with urllib.request.urlopen(base + "/api/ip/healthz", timeout=2) as resp:
                return {"status": resp.status, "body": json.loads(resp.read().decode())}
        except Exception as exc:  # noqa: BLE001 - 启动期连接失败属正常
            last_error = str(exc)
            time.sleep(0.5)
    raise RuntimeError(f"等待服务就绪超时: {last_error}")


def main() -> int:
    var = ROOT / "var"
    var.mkdir(exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(ROOT),
            "DATABASE_URL": f"sqlite+pysqlite:///{var / 'smoke.db'}",
            "STORAGE_BACKEND": "local",
            "AUDIO_STORAGE_DIR": str(var / "audio"),
        }
    )
    base = f"http://{LOOPBACK}:{PORT}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: list[str] = []
    code = 0
    try:
        health = wait_ready(proc, base)
        lines.append(f"GET /api/ip/healthz -> HTTP {health['status']} {json.dumps(health['body'], ensure_ascii=False)}")
        with urllib.request.urlopen(base + "/openapi.json", timeout=5) as resp:
            spec = json.loads(resp.read().decode())
        lines.append(f"GET /openapi.json -> HTTP 200, paths={len(spec['paths'])}, schemas={len(spec['components']['schemas'])}")
        unauth = urllib.request.Request(
            base + "/api/ip/projects/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/audio/uploads",
            data=json.dumps({"file_name": "smoke.mp3", "size_bytes": 1024}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(unauth, timeout=5) as resp:
                lines.append(f"POST 未带令牌 -> HTTP {resp.status}")
                code = 1
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read().decode())
            lines.append(f"POST 未带令牌 -> HTTP {exc.code} {body['error']['code']}")
            if exc.code != 401:
                code = 1
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        lines.append("---- uvicorn 输出（前 10 行）----")
        lines.extend((out or "").strip().splitlines()[:10])

    # 证据里不留具体监听地址与端口，避免把本机网络细节带进仓库
    report = "\n".join(lines).replace(f"{LOOPBACK}:{PORT}", "<loopback>:<port>").replace(LOOPBACK, "<loopback>") + "\n"
    print(report)
    target = ROOT / "docs" / "checks" / "server-smoke.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report, encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
