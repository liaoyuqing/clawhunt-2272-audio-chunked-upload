"""从已发布仓库的 codeload tar.gz 解包，在干净目录里跑一遍测试。

用途：证明评审者按 README 拉下来的东西本身能跑，而不是只有本机工作副本能跑。
输出写入 docs/checks/clone-verify.log。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "https://codeload.github.com/liaoyuqing/clawhunt-2272-audio-chunked-upload/tar.gz/refs/heads/main"


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="clone-verify-"))
    lines: list[str] = []
    code = 0
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "clawhunt-clone-verify"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = resp.read()
        lines.append(f"GET {URL} -> HTTP {resp.status}, {len(data)} 字节")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            tf.extractall(workdir)
        root = workdir / members[0].name.split("/")[0]
        lines.append(f"解包文件数={len(members)}，顶层目录={members[0].name.split('/')[0]}")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root)
        env.pop("PG_TEST_URL", None)  # 干净环境不提供 PG 连接，PG 用例按设计跳过
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        tail = [ln.rstrip() for ln in (proc.stdout + proc.stderr).strip().splitlines() if ln.strip()][-6:]
        lines.extend(tail)
        lines.append(f"pytest 退出码={proc.returncode}（未提供 PG_TEST_URL 时 PG 集成用例跳过属预期）")
        if proc.returncode != 0:
            code = 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    report = "\n".join(lines) + "\n"
    report = re.sub(r"[A-Za-z]:\\[^\r\n]*", "<workdir>", report)
    print(report)
    target = ROOT / "docs" / "checks" / "clone-verify.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report, encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
