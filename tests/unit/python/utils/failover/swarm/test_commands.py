# covers: compose/swarm/failover/lab-sizes.yml utils/failover/swarm/commands.py
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from utils.failover.swarm import commands as swarm
from utils.roles.mapping import ROLE_FILE_META_SERVICES


class TestNodeListings(unittest.TestCase):
    def test_raft_leader_and_status(self):
        listing = "m1 Reachable\nm2 Leader\nw1\n"
        self.assertEqual(swarm.raft_leader(listing), "m2")
        self.assertIsNone(swarm.raft_leader("m1 Reachable\n"))
        self.assertEqual(swarm.node_status("m1 Ready\nm2 Down\n", "m2"), "Down")
        self.assertIsNone(swarm.node_status("m1 Ready\n", "m9"))

    def test_in_container_argv_keeps_stdin_on_both_hops(self):
        self.assertEqual(
            swarm.in_container_argv(
                "n1", "c1", ["psql"], user="postgres", interactive=True
            ),
            [
                "docker",
                "exec",
                "-i",
                "n1",
                "docker",
                "exec",
                "-i",
                "--user",
                "postgres",
                "c1",
                "psql",
            ],
        )


class TestInstanceServices(unittest.TestCase):
    def test_sentinels_and_the_endpoint_are_no_instances(self):
        self.assertTrue(swarm.is_instance_service("redis", "redis_redis-m1"))
        self.assertFalse(swarm.is_instance_service("redis", "redis_redis-sentinel-m1"))
        self.assertFalse(swarm.is_instance_service("redis", "redis_redis"))
        self.assertFalse(swarm.is_instance_service("redis", "redis_haproxy"))

    def test_primary_probe_runs_the_deployed_probe_on_the_node(self):
        for engine in ("postgres", "mariadb", "redis", "openldap"):
            with self.subTest(engine):
                argv = swarm.primary_probe_argv(
                    engine, node="n1", service=f"{engine}_{engine}-m1"
                )
                self.assertEqual(
                    argv,
                    [
                        "docker",
                        "exec",
                        "n1",
                        f"/usr/bin/primary-probe-{engine}",
                        engine,
                        f"{engine}-m1",
                    ],
                )


class TestCheckerService(unittest.TestCase):
    def test_checker_is_pinned_to_the_spare_worker_and_reads_a_secret(self):
        argv = swarm.checker_service_argv(
            engine="postgres",
            manager="m1",
            spare="w1",
            image="registry/postgres:18",
            network="postgres",
            run_id="r1",
            duration_s=60,
        )
        self.assertEqual(argv[:5], ["docker", "exec", "m1", "docker", "service"])
        self.assertIn("node.hostname==w1", argv)
        self.assertIn(
            f"source={swarm.secret_name('postgres')},target=failover-checker", argv
        )
        self.assertIn("ENGINE=postgres", argv)
        self.assertIn("RUN_ID=r1", argv)
        self.assertIn("DURATION_S=60", argv)
        self.assertIn("INTERVAL_S=0.2", argv)
        self.assertIn("TIMEOUT_S=1", argv)
        self.assertEqual(argv[-2:], ["registry/postgres:18", swarm.CHECKER_PATH])
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "sh")

    def test_probe_service_shares_the_secret_and_placement(self):
        argv = swarm.oneshot_service_argv(
            name="failover-probe-redis",
            manager="m1",
            spare="w1",
            image="redis:8",
            network="redis",
            engine="redis",
            config="cfg",
            script_path=swarm.PROBE_PATH,
            helper_configs={"helper": swarm.PROBE_HELPER_PATH},
            env={"MODE": "idle", "ARG": "960"},
        )
        self.assertIn("node.hostname==w1", argv)
        self.assertIn(f"source=helper,target={swarm.PROBE_HELPER_PATH},mode=0444", argv)
        self.assertLess(
            argv.index(f"source=helper,target={swarm.PROBE_HELPER_PATH},mode=0444"),
            argv.index("redis:8"),
        )
        self.assertIn(
            f"source={swarm.secret_name('redis')},target=failover-checker", argv
        )
        self.assertIn("MODE=idle", argv)
        self.assertEqual(argv[-2:], ["redis:8", swarm.PROBE_PATH])
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "sh")

    def test_declared_volumes_become_tmpfs_mounts(self):
        argv = swarm.checker_service_argv(
            engine="postgres",
            manager="m1",
            spare="w1",
            image="registry/postgres:18",
            network="postgres",
            run_id="r1",
            duration_s=60,
            scratch_dirs=["/var/lib/postgresql/data"],
        )
        mount = argv.index("type=tmpfs,destination=/var/lib/postgresql/data")
        self.assertEqual(argv[mount - 1], "--mount")
        self.assertLess(mount, argv.index("registry/postgres:18"))


class TestLabOverrides(unittest.TestCase):
    def test_entries_for_absent_roles_and_undeclared_services_are_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            roles = Path(td)
            services_file = roles / "svc-db-postgres" / ROLE_FILE_META_SERVICES
            services_file.parent.mkdir(parents=True)
            services_file.write_text("postgres:\n  image: postgres\n")
            raw = {
                "applications": {
                    "svc-db-postgres": {
                        "services": {
                            "postgres": {"mem_limit": "768m"},
                            "haproxy": {"mem_limit": "64m"},
                        }
                    },
                    "svc-dcs-etcd": {"services": {"etcd": {"mem_limit": "256m"}}},
                }
            }
            out = swarm.filter_lab_overrides(raw, roles_dir=roles)
        self.assertEqual(
            out,
            {
                "applications": {
                    "svc-db-postgres": {"services": {"postgres": {"mem_limit": "768m"}}}
                }
            },
        )

    def test_shipped_lab_sizes_match_the_documented_limits(self):
        sizes = swarm.load_lab_sizes()["applications"]
        expect = {
            ("svc-db-postgres", "postgres"): "768m",
            ("svc-db-mariadb", "mariadb"): "512m",
            ("svc-db-openldap", "openldap"): "256m",
            ("svc-db-redis", "redis"): "128m",
            ("svc-dcs-etcd", "etcd"): "256m",
            ("svc-db-postgres", "haproxy"): "64m",
        }
        for (app, svc), limit in expect.items():
            self.assertEqual(
                sizes[app]["services"][svc]["mem_limit"], limit, (app, svc)
            )


if __name__ == "__main__":
    unittest.main()
