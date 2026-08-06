"""Process-tree termination.

Killing only the direct child is not enough: ``npm.cmd`` spawns ``node``,
``mvnw.cmd`` spawns a JVM, and an agent CLI spawns whatever it likes. On a
timeout or a cancellation FlowMarshal must leave nothing running.
"""

from __future__ import annotations

import contextlib
import logging

import psutil

__all__ = ["terminate_process_tree"]

logger = logging.getLogger(__name__)


def terminate_process_tree(pid: int, *, grace_seconds: float = 3.0) -> int:
    """Terminate ``pid`` and all of its descendants.

    Sends a terminate first, waits ``grace_seconds``, then kills whatever
    survived. On Windows both map to ``TerminateProcess``; the two-step dance
    still matters for future cross-platform use and for children that exit on
    their own once the parent is gone.

    Args:
        pid: Root process id.
        grace_seconds: How long to wait before escalating to a hard kill.

    Returns:
        Number of processes that were signalled. Zero means the tree had
        already exited, which is a normal race, not an error.
    """
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return 0
    except psutil.Error:
        logger.warning("Could not inspect process %s for termination", pid, exc_info=True)
        return 0

    victims: list[psutil.Process] = []
    with contextlib.suppress(psutil.Error):
        victims.extend(parent.children(recursive=True))
    victims.append(parent)

    for process in victims:
        with contextlib.suppress(psutil.Error):
            process.terminate()

    _, alive = psutil.wait_procs(victims, timeout=grace_seconds)
    for process in alive:
        logger.debug("Escalating to kill for pid %s", process.pid)
        with contextlib.suppress(psutil.Error):
            process.kill()

    if alive:
        psutil.wait_procs(alive, timeout=grace_seconds)

    return len(victims)
