"""
main.py - Jarvis entry point. Run it with:  python -m jarvis.main

For now it only loads the config and logging, to prove the setup works.
The listen -> route -> speak loop will be added in later steps.
"""

from jarvis.config import load_config
from jarvis.logger import get_logger, LOG_FILE
from jarvis.os_helper import os_name

log = get_logger(__name__)


def main() -> None:
    cfg = load_config()
    log.info("Jarvis starting on %s", os_name())
    print(f"Jarvis scaffold OK on {os_name()}. Hello, {cfg['user_title']}.")
    print(f"Projects folder: {cfg['projects_dir']}")
    print(f"Log file:        {LOG_FILE}")


if __name__ == "__main__":
    main()
