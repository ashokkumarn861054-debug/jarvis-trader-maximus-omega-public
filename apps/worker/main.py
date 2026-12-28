"""Run the background jobs in their own process: ``python -m apps.worker.main``.

The web server runs them itself unless ``JARVIS_WORKER_ENABLED=false``. Every job holds a lease, so running both,
or several workers, never does the same work twice at once. ``--once`` runs what is due and exits, for cron.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from collections.abc import Sequence

from apps.api.container import AppContainer
from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError
from core.observability import configure_logging, get_logger

log = get_logger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JARVIS TRADER background jobs.")
    parser.add_argument("--once", action="store_true", help="run the jobs that are due, then exit")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env(environment())
        configure_logging(settings.log_level, as_json=settings.log_json, secrets=settings.secret_values())
        container = AppContainer(settings)
        container.settings.storage_dir.mkdir(parents=True, exist_ok=True)
        container.prepare_database()
    except ConfigurationError as exc:
        print(f"The worker cannot start: {exc.message}", file=sys.stderr)
        return 2
    try:
        if args.once:
            for name, detail in container.worker.run_due().items():
                print(f"{name}: {detail}")
            return 0
        stopping = threading.Event()
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: stopping.set())
        container.worker.start()
        log.info("worker_started", extra={"jobs": [j.name for j in container.worker.jobs]})
        stopping.wait()
        return 0
    finally:
        container.stop()


if __name__ == "__main__":
    raise SystemExit(main())
