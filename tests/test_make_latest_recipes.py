"""Latest-track recipes are derived from the survey and routed by the monitor."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "make-latest-recipes.py"
ROUTER = ROOT / "scripts" / "automation" / "route-release-recipes.py"


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


maker = load(SCRIPT, "make_latest_recipes")
router = load(ROUTER, "release_recipe_router_for_recipes")

NEW_FAMILY = ("slf-18-3b4ffc69e815", "3b4ffc69e815" + "0" * 52)
OLD_FAMILY = ("slf-17-fcb79d629907", "fcb79d629907" + "0" * 52)
MODERN = "snow_leopard_api_patch=api-modern.patch;rustls_auth_patch=auth.patch;autorelease_patch=pool.patch;verification=cfg-rule"
NEWEST = MODERN.replace("cfg-rule", "i686-patch")
# ref, family, rust pin, mio, selection
RELEASES = (
    ("rust-v0.172.0", NEW_FAMILY, "1.99.1", "1.2.4", NEWEST),
    ("rust-v0.171.0", NEW_FAMILY, "1.99.1", "1.2.4", NEWEST),
    ("rust-v0.170.0", NEW_FAMILY, "1.95.0", "1.2.4", MODERN),
    ("rust-v0.169.1", NEW_FAMILY, "1.95.0", "1.2.4", MODERN),
    ("rust-v0.166.0", OLD_FAMILY, "1.95.0", "1.2.0", MODERN),
)


def oid(ref: str, salt: str) -> str:
    return hashlib.sha1(f"{salt}:{ref}".encode()).hexdigest()


class MakeLatestRecipes(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        for raw in (*maker.SCRIPTS, *maker.PATCH_FILES, "patches/latest/one.patch",
                    "patches/latest/serial2/src/lib.rs",
                    *(patch for _, patch in maker.TOOLCHAINS.values())):
            path = self.repo / raw
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"contents of {raw}\n", encoding="utf-8")
        automation = self.repo / "scripts/automation"
        automation.mkdir(parents=True, exist_ok=True)
        self.historical = {"recipe_id": "family-02-test", "recipe_kind": "historical"}
        self.write_json(automation / "backport-recipes.json",
                        {"schema_version": 1, "recipes": [self.historical]})
        self.write_json(automation / "canary-gates.json", {"schema_version": 1, "gates": []})

        self.layouts = self.repo / "layouts.tsv"
        self.classification = self.repo / "rust-release-classification.tsv"
        self.families = self.repo / "rust-release-families.tsv"
        self.write_tsv(
            self.layouts,
            ("ref", "commit", "rust_pin", "ring", "security_framework", "mio", "tokio",
             "serial2", "webbrowser", "os_info", "selection", "stage_source", "detail"),
            [(ref, oid(ref, "commit"), pin, "0.17.14", "2.11.1,3.5.1", mio, "1.52.3",
              "0.2.33", "1.2.4", "3.14.0", selection, "ok", "")
             for ref, _, pin, mio, selection in RELEASES],
        )
        self.write_tsv(
            self.classification,
            ("ref", "tag_object", "peeled_commit", "classification_status",
             "family_signature_sha256"),
            [(ref, oid(ref, "tag"), oid(ref, "commit"), "ok", family[1])
             for ref, family, *_ in RELEASES]
            + [("rust-v0.173.0", oid("rust-v0.173.0", "tag"), oid("rust-v0.173.0", "commit"),
                "ok", NEW_FAMILY[1])],
        )
        self.write_tsv(
            self.families,
            ("schema_version", "family_id", "family_signature_sha256", "representative_ref"),
            [("1", NEW_FAMILY[0], NEW_FAMILY[1], "rust-v0.172.0"),
             ("1", OLD_FAMILY[0], OLD_FAMILY[1], "rust-v0.166.0")],
        )

    @staticmethod
    def write_json(path: Path, value: object) -> None:
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def write_tsv(path: Path, header: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)

    def run_tool(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--layouts", str(self.layouts),
             "--classification", str(self.classification), "--families", str(self.families),
             "--repo-root", str(self.repo), *extra],
            capture_output=True, text=True, check=False,
        )

    def registry(self) -> list[dict[str, object]]:
        return json.loads(
            (self.repo / "scripts/automation/backport-recipes.json").read_text(encoding="utf-8")
        )["recipes"]

    def test_groups_releases_that_are_built_from_the_same_inputs(self) -> None:
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        recipes = self.registry()
        # The reviewed historical recipe is kept, and stays first.
        self.assertEqual(recipes[0], self.historical)
        latest = recipes[1:]
        self.assertEqual(
            [(r["canary_ref"], r["supported_refs"], r["follows_family"]) for r in latest],
            [
                ("rust-v0.172.0", ["rust-v0.171.0", "rust-v0.172.0"], True),
                ("rust-v0.170.0", ["rust-v0.169.1", "rust-v0.170.0"], False),
                ("rust-v0.166.0", ["rust-v0.166.0"], True),
            ],
        )
        for recipe in latest:
            manifest_path = self.repo / str(recipe["manifest_path"])
            self.assertEqual(
                recipe["recipe_digest"], hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["recipe_id"], recipe["recipe_id"])
            self.assertIn(recipe["stage_script"], [s["path"] for s in manifest["scripts"]])
            self.assertIn("patches/latest/serial2/src/lib.rs",
                          [p["path"] for p in manifest["patches"]])
            self.assertEqual(recipe["patched_packages"][0].split("@")[0], "mio")
        newest = json.loads((self.repo / str(latest[0]["manifest_path"])).read_text(encoding="utf-8"))
        self.assertEqual(newest["target"]["rust_pin"], "1.99.1")
        self.assertEqual(newest["target"]["compiler_commit"], maker.TOOLCHAINS["1.99.1"][0])
        self.assertEqual(newest["patch_selection"]["verification"], "i686-patch")
        self.assertEqual(newest["canary"]["commit"], oid("rust-v0.172.0", "commit"))

    def test_the_next_track_leaves_the_earlier_recipes_as_they_were(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        before = {r["recipe_id"]: r for r in self.registry()[1:]}
        for raw in (*maker.NEXT_SCRIPTS, "patches/latest-next/libc.patch"):
            path = self.repo / raw
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"contents of {raw}\n", encoding="utf-8")
        next_layouts = self.repo / "next-layouts.tsv"
        self.write_tsv(
            next_layouts,
            ("ref", "commit", "rust_pin", "ring", "security_framework", "mio", "tokio",
             "serial2", "webbrowser", "os_info", "selection", "stage_source", "detail"),
            [("rust-v0.173.0", oid("rust-v0.173.0", "commit"), "1.99.1", "0.17.14",
              "2.11.1,3.5.1", "1.2.4", "1.52.3", "0.2.33", "1.2.4", "3.14.0",
              NEWEST + ";libc_patch=libc.patch", "ok", "")],
        )
        result = self.run_tool("--next-layouts", str(next_layouts))
        self.assertEqual(result.returncode, 0, result.stderr)
        latest = self.registry()[1:]
        newest = latest[0]
        self.assertEqual(newest["canary_ref"], "rust-v0.173.0")
        self.assertEqual(newest["stage_script"], maker.NEXT_STAGE_SCRIPT)
        self.assertTrue(newest["follows_family"])
        manifest = json.loads((self.repo / str(newest["manifest_path"])).read_text(encoding="utf-8"))
        self.assertIn("patches/latest-next/libc.patch", [p["path"] for p in manifest["patches"]])
        self.assertIn(maker.NEXT_STAGE_SCRIPT, [s["path"] for s in manifest["scripts"]])
        # The earlier recipes keep their identifiers, manifests and stage step;
        # only the newest of the family now follows it.
        after = {r["recipe_id"]: r for r in latest[1:]}
        self.assertEqual(sorted(after), sorted(before))
        for recipe_id, recipe in after.items():
            expected = dict(before[recipe_id])
            if expected["canary_ref"] == "rust-v0.172.0":
                expected["follows_family"] = False
            self.assertEqual(recipe, expected)
            manifest = json.loads((self.repo / str(recipe["manifest_path"])).read_text(encoding="utf-8"))
            self.assertNotIn(maker.NEXT_STAGE_SCRIPT, [s["path"] for s in manifest["scripts"]])
        # A release surveyed for both tracks has no single recipe.
        self.write_tsv(
            next_layouts,
            ("ref", "commit", "rust_pin", "ring", "security_framework", "mio", "tokio",
             "serial2", "webbrowser", "os_info", "selection", "stage_source", "detail"),
            [("rust-v0.172.0", oid("rust-v0.172.0", "commit"), "1.99.1", "0.17.14",
              "2.11.1,3.5.1", "1.2.4", "1.52.3", "0.2.33", "1.2.4", "3.14.0",
              NEWEST, "ok", "")],
        )
        result = self.run_tool("--next-layouts", str(next_layouts), "--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("surveyed for more than one recipe", result.stderr)

    def test_the_monitor_routes_with_the_generated_registry(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        # The historical placeholder is not a complete recipe; route the rest.
        registry_path = self.repo / "scripts/automation/backport-recipes.json"
        self.write_json(registry_path, {"schema_version": 1, "recipes": self.registry()[1:]})
        routes = {
            route["ref"]: route
            for route in router.route(
                argparse.Namespace(
                    classification=self.classification, families=self.families,
                    recipes=registry_path,
                    gates=self.repo / "scripts/automation/canary-gates.json",
                    repo_root=self.repo, output=self.repo / "unused.json",
                )
            )["routes"]
        }
        # Every surveyed release has its recipe and waits for a physical canary.
        for ref, *_ in RELEASES:
            self.assertEqual(routes[ref]["route_status"], "canary_required", ref)
        self.assertNotEqual(routes["rust-v0.172.0"]["recipe_id"], routes["rust-v0.170.0"]["recipe_id"])
        # A release newer than the survey follows the newest recipe of its family.
        self.assertEqual(routes["rust-v0.173.0"]["recipe_id"], routes["rust-v0.172.0"]["recipe_id"])
        self.assertEqual(routes["rust-v0.173.0"]["recipe_scope"], "follows_family")

    def test_a_changed_input_gives_a_new_recipe_and_removes_the_old_one(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        before = {r["canary_ref"]: r["recipe_id"] for r in self.registry()[1:]}
        again = self.run_tool()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(before, {r["canary_ref"]: r["recipe_id"] for r in self.registry()[1:]})

        (self.repo / "scripts/build-latest-cross.sh").write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        after = {r["canary_ref"]: r["recipe_id"] for r in self.registry()[1:]}
        self.assertTrue(all(before[ref] != after[ref] for ref in before))
        present = sorted(path.name for path in (self.repo / "scripts/recipes").iterdir())
        self.assertEqual(present, sorted(after.values()))

    def test_check_writes_nothing_and_a_gated_recipe_is_never_dropped_silently(self) -> None:
        check = self.run_tool("--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(self.registry(), [self.historical])
        self.assertFalse((self.repo / "scripts/recipes").exists())

        self.assertEqual(self.run_tool().returncode, 0)
        gated = self.registry()[1]["recipe_id"]
        self.write_json(self.repo / "scripts/automation/canary-gates.json",
                        {"schema_version": 1, "gates": [{"recipe_id": gated}]})
        (self.repo / "scripts/build-latest-cross.sh").write_text("changed\n", encoding="utf-8")
        refused = self.run_tool()
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"still have a canary gate; remove the gate deliberately first: {gated}",
                      refused.stderr)
        self.assertIn(gated, [r["recipe_id"] for r in self.registry()])

    def test_refuses_releases_it_cannot_describe(self) -> None:
        rows = [(ref, oid(ref, "commit"), pin, "0.17.14", "2.11.1,3.5.1", mio, "1.52.3",
                 "0.2.33", "1.2.4", "3.14.0", selection, "ok", "")
                for ref, _, pin, mio, selection in RELEASES]
        header = ("ref", "commit", "rust_pin", "ring", "security_framework", "mio", "tokio",
                  "serial2", "webbrowser", "os_info", "selection", "stage_source", "detail")
        cases = {
            "did not stage": rows[0][:11] + ("failed", "patch does not apply"),
            "no patched toolchain for Rust 1.93.0": rows[0][:2] + ("1.93.0",) + rows[0][3:],
            "surveyed commit differs": (rows[0][0], "f" * 40) + rows[0][2:],
            "security-framework 2.11.1 is not locked": rows[0][:4] + ("3.5.1",) + rows[0][5:],
            "locked at no or several versions": rows[0][:5] + ("1.2.0,1.2.4",) + rows[0][6:],
        }
        for message, bad in cases.items():
            with self.subTest(message=message):
                self.write_tsv(self.layouts, header, [bad, *rows[1:]])
                result = self.run_tool("--check")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
