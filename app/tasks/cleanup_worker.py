"""分片清理定时任务（常驻循环）。

启动方式（任选其一）：
  python -m app.tasks.cleanup_worker            # 常驻，按 UPLOAD_CLEANUP_INTERVAL_SECONDS 周期执行
  python -m app.tasks.cleanup_worker --once     # 单次执行后退出，交给 cron / k8s CronJob

每轮都重新读配置并新建会话，异常只记录不退出循环；单轮失败不会影响下一轮。
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from ..bootstrap import build_context
from ..db import create_schema
from ..services.cleanup import purge_expired_uploads

logger = logging.getLogger("ip.audio.cleanup")


def run_once() -> dict:
    ctx = build_context()
    engine = ctx.session_factory.kw["bind"]
    create_schema(engine)
    session = ctx.session_factory()
    try:
        report = purge_expired_uploads(session, ctx=ctx)
        session.commit()
        return report
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def loop(interval_seconds: int) -> None:
    logger.info("cleanup worker started, interval=%ss", interval_seconds)
    while True:
        try:
            report = await asyncio.to_thread(run_once)
            logger.info(
                "cleanup round scanned=%s purged=%s failed=%s",
                report["scanned"],
                report["purged"],
                report["failed"],
            )
        except Exception:  # noqa: BLE001 - 定时任务不能因单轮异常退出
            logger.exception("cleanup round failed")
        await asyncio.sleep(interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="24 小时未完成分片清理任务")
    parser.add_argument("--once", action="store_true", help="只执行一轮")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ctx = build_context()
    if args.once:
        report = run_once()
        logger.info("cleanup once: %s", report)
        return 0
    asyncio.run(loop(ctx.settings.cleanup_interval_seconds))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["loop", "main", "run_once"]
