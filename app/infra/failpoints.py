"""Process failpoints for crash and zombie-replica tests."""

import os
import signal


def fp(name: str) -> None:
    """Crash or stop when FAILPOINT names this point."""

    if os.getenv("TEST_MODE", "0") != "1":
        return
    if os.getenv("FAILPOINT") != name:
        return
    print(f"FAILPOINT_HIT {name} mode={os.getenv('FAILPOINT_MODE', 'crash')}", flush=True)
    if os.getenv("FAILPOINT_MODE") == "pause":
        # A zombie test must pause exactly once.  Clearing the process-local
        # switch lets the resumed request continue to its fencing check.
        os.environ["FAILPOINT"] = ""
        os.kill(os.getpid(), signal.SIGSTOP)
        return
    os._exit(137)
