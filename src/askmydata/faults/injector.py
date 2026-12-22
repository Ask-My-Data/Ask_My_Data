"""Decides, call by call, whether a fault of the plan fires (#25).

Nothing is random: each fault counts the calls it made fail, so the same plan and the same
calls fail the same way on every run.
"""

import logging

from askmydata.faults.plan import FaultKind, FaultPlan

logger = logging.getLogger(__name__)


class FaultInjector:
    """Shared by every wrapper of a run, so a fault's count covers all of them.

    Create one per run (or per benchmark case): the counts are not reset.
    """

    def __init__(self, plan: FaultPlan | None = None) -> None:
        self.plan = plan or FaultPlan()
        self._fired = [0] * len(self.plan.faults)

    @property
    def enabled(self) -> bool:
        return bool(self.plan.faults)

    @property
    def injected(self) -> int:
        """How many calls were made to fail so far."""
        return sum(self._fired)

    def fires(self, kind: FaultKind, target: str) -> bool:
        """Whether this call of `target` must fail with a fault of `kind`.

        The first fault of the plan that matches and has calls left fires, and counts the call.
        """
        for index, fault in enumerate(self.plan.faults):
            if fault.kind != kind or fault.target not in (None, target):
                continue
            if fault.times is not None and self._fired[index] >= fault.times:
                continue
            self._fired[index] += 1
            logger.warning("Injected fault %s on %s (%d)", kind, target, self._fired[index])
            return True
        return False
