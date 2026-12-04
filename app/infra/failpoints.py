"""Process failpoints for crash and zombie-replica tests."""

import os
import signal


def fp(name: str) -> None:
    """Crash or stop when FAILPOINT names this point."""

    if os.getenv("FAILPOINT") != name:
        return
    if os.getenv("FAILPOINT_MODE") == "pause":
        os.kill(os.getpid(), signal.SIGSTOP)
        return
    os._exit(137)
