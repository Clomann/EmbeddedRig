"""An agent session that stops using the target does not block a test run for long."""

from __future__ import annotations

import threading
import time

from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab


def test_idle_lease_is_released_but_not_during_an_operation(env, state_dir):
    agent = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="agent", lease_idle_s=0.3)
    ci = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="ci-run")
    try:
        assert agent.acquire("dummy-device").ok
        assert agent.describe_target("dummy-device").data["lease"]["idle_release_s"] == 0.3

        # a 1 s wait on the console is an operation: the lease stays although idle time passes
        waiting = threading.Thread(target=agent.console_expect, args=("dummy-device", "never", 1.0))
        waiting.start()
        time.sleep(0.7)
        assert ci.acquire("dummy-device").error["code"] == "target_busy"
        waiting.join()

        # idle afterwards: released, so the test run gets the target
        time.sleep(0.8)
        assert ci.acquire("dummy-device").ok
        assert agent.reset("dummy-device").error["code"] == "target_busy"

        # once the test run is done, the agent's next operation takes the lease again
        ci.release("dummy-device")
        assert agent.reset("dummy-device").ok
        assert agent.describe_target("dummy-device").data["lease"]["holder"] == "agent"
    finally:
        agent.close()
        ci.close()
