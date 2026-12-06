"""ops-watch: operator alerts by email (runs as its own compose service).

Every OPS_WATCH_INTERVAL seconds (default 300) it runs app.admin.report.run_once:
health checks, stuck queues, failed dispatches, disk space. An alert is emailed to
OPS_ALERT_EMAIL once when it starts and once when it clears; the daily report is
sent only when OPS_REPORT_HOUR is set (Algiers time).
"""
from __future__ import annotations

import logging
import os
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("ops_watch")


def main() -> None:
    from app.admin.report import alert_recipient, run_once
    from app.db.database import SessionLocal

    interval = max(60, int(os.environ.get("OPS_WATCH_INTERVAL", "300") or 300))
    if not alert_recipient():
        logger.warning("OPS_ALERT_EMAIL is not set: alerts are tracked but not emailed")
    while True:
        db = SessionLocal()
        try:
            result = run_once(db)
            if result["started"] or result["cleared"] or result.get("error"):
                logger.info("ops-watch %s", result)
            open("/tmp/ops_watch.heartbeat", "w").write(str(int(time.time())))
        except Exception:  # noqa: BLE001 - keep watching
            logger.exception("ops-watch cycle failed")
            db.rollback()
        finally:
            db.close()
        time.sleep(interval)


if __name__ == "__main__":
    main()
