"""Workspace layout: hard-linked world copies, run naming, CURRENT_RUN pointer and the standard BMC4 base."""

import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import UUID, uuid4

from src.construction.__main__ import default_config
from tools import mc_paths
from tools import world_copy
from tools.mcai_launcher import isolated_pack, local_game

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".cache" / "tmp"  # same NTFS volume as mc-test, so hard links are possible


def links(path):
    return os.stat(path).st_nlink


class WorldCopyLayoutTests(TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.temporary = TemporaryDirectory(prefix="layout-", dir=SCRATCH)
        self.root = Path(self.temporary.name).resolve()
        self.test_root = self.root / "mc-test"
        self.runs = self.test_root / "runs"
        instance = self.root / "pcl" / "BMC4"
        world = instance / "saves" / "Survival World"
        for folder in (world / "region", instance / "mods" / ".connector", instance / "config"):
            folder.mkdir(parents=True)
        (world / "level.dat").write_bytes(b"level")
        (world / "region" / "r.0.0.mca").write_bytes(b"region")
        for name in ("alpha.jar", "beta.JAR"):
            (instance / "mods" / name).write_bytes(name.encode() * 64)
        (instance / "mods" / ".connector" / "remapped.jar").write_bytes(b"mutable cache")
        (instance / "config" / "settings.toml").write_text("value = 1\n", encoding="utf-8")
        (instance / "options.txt").write_text("renderDistance:8\n", encoding="utf-8")
        self.instance, self.world = instance, world
        owner = UUID("01234567-89ab-cdef-0123-456789abcdef")
        self.patches = [
            patch.object(world_copy, "TEST_ROOT", self.test_root),
            patch.object(world_copy, "COPIES", self.runs),
            patch.object(mc_paths, "COPY_PARENTS", (self.runs,)),
            patch.object(mc_paths, "CURRENT_RUN", self.test_root / "CURRENT_RUN.md"),
            patch.object(mc_paths, "LATEST", self.test_root / "latest"),
            patch.object(world_copy, "discover_player", return_value=(owner, "Tester", None)),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        latest = self.test_root / "latest"
        if mc_paths.is_junction(latest):
            os.rmdir(latest)  # junction entry only
        self.temporary.cleanup()

    def test_mod_jars_are_hard_linked_and_mutable_files_stay_independent(self):
        probe = self.root / "probe"
        probe.write_bytes(b"probe")
        try:
            os.link(probe, self.root / "probe-link")
        except OSError as error:
            self.skipTest(f"this process cannot create NTFS hard links here: {error}")
        game = world_copy.create_copy(self.instance, self.world, tag="M11 Active!", purpose="layout test")
        self.assertEqual(game.parent, self.runs)
        self.assertRegex(game.name, r"^\d{8}-\d{4}_m11-active_[0-9a-f]{8}$")
        for name in ("alpha.jar", "beta.JAR"):
            self.assertGreaterEqual(links(game / "mods" / name), 2, name)
            self.assertTrue(os.path.samefile(game / "mods" / name, self.instance / "mods" / name))
        for relative in ("mods/.connector/remapped.jar", "config/settings.toml", "options.txt",
                         "saves/bmc4-copy/level.dat", "saves/bmc4-copy/region/r.0.0.mca",
                         ".mcaibuilder-world-copy.json", "copy-integrity.json"):
            self.assertEqual(links(game / relative), 1, relative)
        self.assertEqual(links(self.instance / "config" / "settings.toml"), 1)
        record = world_copy.read_copy(game)
        self.assertEqual((record["tag"], record["purpose"], record["directory"], record["hardlinked_jars"]),
                         ("m11-active", "layout test", game.name, 2))
        self.assertTrue(game.name.endswith("_" + UUID(record["copy_id"]).hex[:8]))
        self.assertRegex(record["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
        self.assertEqual(world_copy.find_copy(UUID(record["copy_id"]).hex), game)
        current = (self.test_root / "CURRENT_RUN.md").read_text(encoding="utf-8")
        self.assertIn(f"`mc-test/runs/{game.name}`", current)
        self.assertIn("layout test", current)
        # Editing the copy's config never reaches the source instance.
        (game / "config" / "settings.toml").write_text("value = 2\n", encoding="utf-8")
        self.assertEqual((self.instance / "config" / "settings.toml").read_text(encoding="utf-8"), "value = 1\n")

    def test_failed_hard_link_falls_back_to_an_independent_copy(self):
        with patch.object(world_copy.os, "link", side_effect=OSError("cross-volume")):
            game = world_copy.create_copy(self.instance, self.world)
        self.assertEqual(links(game / "mods" / "alpha.jar"), 1)
        self.assertEqual((game / "mods" / "alpha.jar").read_bytes(), (self.instance / "mods" / "alpha.jar").read_bytes())
        self.assertEqual(world_copy.read_copy(game)["hardlinked_jars"], 0)
        self.assertRegex(game.name, r"_survival-world_[0-9a-f]{8}$")

    def test_copy_folder_names(self):
        identity = uuid4()
        hexed = identity.hex
        for name in (hexed, f"{hexed}_20261122-0347", f"20261129_m11-active_{hexed[:8]}"):
            self.assertTrue(world_copy.name_matches(name, str(identity)), name)
        for name in ("other", f"{hexed[:8]}", f"20261129_m11_{uuid4().hex[:8]}"):
            self.assertFalse(world_copy.name_matches(name, str(identity)), name)


class BaseResolutionTests(TestCase):
    def test_standard_base_locations(self):
        self.assertEqual(mc_paths.BMC4_PACK, ROOT / "mc-test" / "base" / "bmc4-pack")
        self.assertEqual(mc_paths.CLIENT_RUNTIME, ROOT / "mc-test" / "base" / "client-runtime")
        self.assertEqual(local_game("m5-player"), (ROOT / "mc-test" / "runs" / "m5-player").resolve())
        with self.assertRaises(ValueError):
            local_game("../escape")

    def test_isolated_pack_accepts_only_a_complete_marked_base(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="pack-", dir=SCRATCH) as temporary:
            test_root = Path(temporary).resolve()
            pack = test_root / "base" / "bmc4-pack"
            (pack / "mods").mkdir(parents=True)
            (pack / "acceptance.json").write_text(json.dumps({"passed": True, "bmc4_mod_jars": 387}), encoding="utf-8")
            (pack / ".mcaibuilder-test").touch()
            for index in range(388):
                (pack / "mods" / f"mod-{index}.jar").touch()
            with patch("tools.mcai_launcher.TEST_ROOT", test_root):
                self.assertIsNone(isolated_pack(pack))
                (pack / "mods" / "mod-388.jar").touch()
                self.assertEqual(isolated_pack(pack), pack)
                (pack / ".mcaibuilder-test").unlink()
                self.assertIsNone(isolated_pack(pack))

    @skipUnless(mc_paths.BMC4_PACK.is_dir(), "local mc-test/base/bmc4-pack is not present")
    def test_launcher_resolves_the_local_base(self):
        try:
            list((mc_paths.BMC4_PACK / "mods").glob("*.jar"))
            (mc_paths.BMC4_PACK / "acceptance.json").read_text(encoding="utf-8")
        except PermissionError:
            self.skipTest("local mc-test/base/bmc4-pack is OS-locked (PermissionError)")
        self.assertEqual(isolated_pack(), mc_paths.BMC4_PACK)

    def test_construction_default_config_follows_the_active_run(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="config-", dir=SCRATCH) as temporary:
            test_root = Path(temporary)
            fallback = test_root / "runs" / "forge-client" / "config" / "mcaibuilder.json"
            self.assertEqual(default_config(test_root, {}), fallback)
            copy = test_root / "latest" / "config" / "mcaibuilder-copy.json"
            copy.parent.mkdir(parents=True)
            copy.write_text("{}", encoding="utf-8")
            self.assertEqual(default_config(test_root, {}), copy)
            self.assertEqual(default_config(test_root, {"MC_AI_BUILDER_CONFIG": "x.json"}), Path("x.json"))
            self.assertFalse(re.search(r"forge-client", str(default_config(test_root, {}))))
