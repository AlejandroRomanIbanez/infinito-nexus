# covers: utils/failover/swarm/topology.py
from __future__ import annotations

import unittest
import unittest.mock as mock

from utils.failover.swarm import SwarmLab, shell, topology


def _once(predicate, **_):
    return predicate()


class TestTopologyCleanup(unittest.TestCase):
    def _lab(self) -> SwarmLab:
        return SwarmLab(
            engine="redis",
            managers=["m1", "m2"],
            spare="w1",
            network="lab",
            node_ips={},
        )

    def test_wipe_engine_tolerates_a_network_still_in_use(self):
        def answer(argv, *, stdin=None, timeout=None):
            if argv[-3:] == ["stack", "rm", "redis"]:
                return mock.Mock(
                    returncode=1, stdout="", stderr="network redis is in use"
                )
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            mock.patch.object(shell, "execute", answer),
            mock.patch.object(shell, "wait_until", _once),
        ):
            self._lab().wipe_engine()

    def _purge(self, consumers: list[str], rc: int, engine: str) -> mock.Mock:
        lab = SwarmLab(
            engine=engine,
            managers=["m1", "m2"],
            spare="w1",
            network="lab",
            node_ips={},
            inventory=mock.Mock(load=mock.Mock(return_value={})),
        )
        stream = mock.Mock(return_value=rc)
        with (
            mock.patch.object(topology, "engine_consumers", return_value=consumers),
            mock.patch.object(shell, "stream", stream),
        ):
            lab.purge_consumers()
        return stream

    def test_consumers_go_through_the_round_purge(self):
        stream = self._purge(["web-app-stalwart", "web-app-keycloak"], 0, "postgres")
        self.assertEqual(stream.call_args.args[0], ["bash", str(topology.PURGE_STACKS)])
        self.assertEqual(
            stream.call_args.kwargs["env"]["apps"], "web-app-stalwart,web-app-keycloak"
        )

    def test_the_apps_of_a_cache_keep_their_data(self):
        kept = {
            engine: self._purge(["web-app-matomo"], 0, engine).call_args.kwargs["env"][
                "data"
            ]
            for engine in ("postgres", "redis")
        }
        self.assertEqual(kept, {"postgres": "wipe", "redis": "keep"})

    def test_no_consumer_purges_nothing(self):
        self.assertFalse(self._purge([], 0, "postgres").called)

    def test_a_failed_purge_stops_the_case(self):
        with self.assertRaises(RuntimeError):
            self._purge(["web-app-stalwart"], 1, "postgres")

    def test_volume_removal_prunes_exited_stack_containers_first(self):
        cluster = mock.Mock(return_value=mock.Mock(returncode=0, stdout="", stderr=""))
        with (
            mock.patch.object(shell, "execute", cluster),
            mock.patch.object(shell, "wait_until", _once),
        ):
            self._lab()._remove_stack_volumes("etcd")
        first = cluster.call_args_list[0].args[0]
        self.assertEqual(first[3:7], ["docker", "container", "prune", "--force"])
        self.assertEqual(first[-1], "label=com.docker.stack.namespace=etcd")

    def test_spare_gets_the_engine_image_copied_when_missing(self):
        lab = self._lab()
        calls = []

        def answer(argv, *, stdin=None, timeout=None):
            calls.append(argv)
            rc = 1 if argv[-3:-1] == ["image", "inspect"] else 0
            return mock.Mock(returncode=rc, stdout="", stderr="")

        with mock.patch.object(shell, "execute", answer):
            lab._seed_spare("reg/redis:8")
        self.assertEqual(calls[-1][:2], ["sh", "-c"])
        self.assertIn("docker save reg/redis:8", calls[-1][2])
        self.assertIn("docker exec -i w1 docker load", calls[-1][2])


if __name__ == "__main__":
    unittest.main()
