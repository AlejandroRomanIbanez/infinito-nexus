# covers: roles/svc-swarm-node/meta/services.yml
from __future__ import annotations

import unittest

from jinja2.nativetypes import NativeEnvironment

from utils.cache.yaml import load_yaml
from utils.failover.targets import ENGINES
from utils.roles.mapping import ROLE_FILE_META_SERVICES

from . import PROJECT_ROOT

SERVICES = PROJECT_ROOT / "roles/svc-swarm-node" / ROLE_FILE_META_SERVICES
MISSED_REPORTS = 3


def _heartbeat(managers: int) -> int:
    """Args:
        managers: how many managers the inventory lists.

    Returns:
        The seconds between two reports of a node.
    """
    value = load_yaml(str(SERVICES))["node"]["heartbeat_seconds"]
    groups = {"svc-swarm-manager": [f"m{number}" for number in range(managers)]}
    return NativeEnvironment().from_string(value).render(groups=groups)


class TestHeartbeat(unittest.TestCase):
    def test_a_lost_node_is_noticed_within_every_failover_budget(self) -> None:
        shortest = min(engine["node"] for engine in ENGINES.values())
        for managers in (3, 5):
            with self.subTest(managers):
                self.assertLess(MISSED_REPORTS * _heartbeat(managers), shortest)

    def test_a_swarm_without_a_spare_manager_is_more_patient(self) -> None:
        self.assertGreater(_heartbeat(1), _heartbeat(3))


if __name__ == "__main__":
    unittest.main()
