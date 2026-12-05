"""导出 OpenAPI 描述到 docs/openapi.json（交付物之一，也是相邻工单生成客户端的输入）。

不连接数据库、不读存储配置：只装配路由与 schema，因此可以在 CI 里离线运行。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import create_app  # noqa: E402


def main() -> int:
    app = create_app()
    spec = app.openapi()
    target = ROOT / "docs" / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    paths = len(spec.get("paths", {}))
    schemas = len(spec.get("components", {}).get("schemas", {}))
    print(f"wrote {target} paths={paths} schemas={schemas}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
