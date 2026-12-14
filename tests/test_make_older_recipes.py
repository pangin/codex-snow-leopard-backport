"""Older-track recipes are derived from the survey and routed by the monitor."""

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
SCRIPT = ROOT / "scripts" / "automation" / "make-older-recipes.py"
ROUTER = ROOT / "scripts" / "automation" / "route-release-recipes.py"


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


maker = load(SCRIPT, "make_older_recipes")
router = load(ROUTER, "release_recipe_router_for_older_recipes")

SECOND = ("slf-02-52eca26f8470", "52eca26f8470" + "0" * 52)
THIRD = ("slf-03-c8304e900672", "c8304e900672" + "0" * 52)
FOURTH = ("slf-04-5ac511930f1e", "5ac511930f1e" + "0" * 52)
NINTH = ("slf-09-242ad012a8dc", "242ad012a8dc" + "0" * 52)
EARLY = "mio=1.0.4;tokio=1.46.1;serial2=none;webbrowser=none;source=none"
REFUSED = "unsupported: codex-snow-leopard-rustls-auth.patch does not fit the sources"
# ref, family, rust pin, mio, tokio, serial2, webbrowser, outcome
RELEASES = (
    ("rust-v0.143.0", NINTH, "1.95.0", "1.2.0", "1.52.3", "0.2.33", "1.0.6", REFUSED),
    ("rust-v0.117.0", NINTH, "1.93.0", "1.1.1", "1.49.0", "0.2.33", "1.0.6", ""),
    ("rust-v0.116.0", NINTH, "1.93.0", "1.1.1", "1.49.0", "0.2.33", "1.0.6", ""),
    ("rust-v0.30.0", FOURTH, "1.89.0", "1.0.4", "1.47.1", "0.2.31", "1.0.5", ""),
    ("rust-v0.24.0", FOURTH, "1.89.0", "1.0.4", "1.47.1", "0.2.31", "1.0.5", ""),
    ("rust-v0.23.0", THIRD, "1.89.0", "1.0.4", "1.47.1", "", "1.0.5", ""),
    ("rust-v0.21.0", THIRD, "1.88.0", "1.0.4", "1.47.1", "", "", ""),
    ("rust-v0.12.0", THIRD, "1.88.0", "1.0.4", "1.47.1", "", "", ""),
    ("rust-v0.11.0", SECOND, "1.88.0", "1.0.4", "1.46.1", "", "", ""),
    ("rust-v0.10.0", SECOND, "1.88.0", "1.0.4", "1.46.1", "", "", ""),
    ("rust-v0.5.0", SECOND, "", "1.0.4", "1.46.1", "", "", ""),
)


def oid(ref: str, salt: str) -> str:
    return hashlib.sha1(f"{salt}:{ref}".encode()).hexdigest()


def selection(ref: str, mio: str, tokio: str, serial2: str, webbrowser: str) -> str:
    # 0.117.0 stands for the releases whose CLI links V8.
    v8 = "146.4.0" if ref == "rust-v0.117.0" else "none"
    # Its neighbour below 0.117 locks the aws-lc-sys that needs a patched copy.
    aws_lc_sys = "0.37.0" if ref == "rust-v0.116.0" else "none"
    # Both have the voice input that needs the patched coreaudio-sys.
    coreaudio_sys = "0.2.17" if ref in ("rust-v0.116.0", "rust-v0.117.0") else "none"
    # Both also compile Rustls into reqwest and lock the os_info that asks
    # Foundation; the releases before 0.42 in this fixture do neither, and
    # their reqwest gets Rustls from the kit.
    recent = ref in ("rust-v0.116.0", "rust-v0.117.0")
    reqwest = ("reqwest=0.12.28;reqwest-roots=none;lock-edges=none" if recent else
               "reqwest=0.12.23;reqwest-roots=system;"
               "lock-edges=reqwest@0.12.23>rustls@0.23.29,rustls@0.23.29>ring@0.17.14")
    return (f"mio={mio};tokio={tokio};serial2={serial2 or 'none'};"
            f"webbrowser={webbrowser or 'none'};aws-lc-sys={aws_lc_sys};"
            f"coreaudio-sys={coreaudio_sys};mach2={'0.4.3' if coreaudio_sys != 'none' else 'none'};"
            f"cpal={'0.15.3' if coreaudio_sys != 'none' else 'none'};"
            f"{reqwest};os_info={'3.14.0' if recent else 'none'};"
            f"v8={v8};"
            f"realtime-webrtc={'cfg-rule' if ref == 'rust-v0.117.0' else 'none'};source=none")


class MakeOlderRecipes(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        for raw in (*maker.SCRIPTS, *maker.PATCH_FILES, maker.COMPILER_PATCH,
                    *(raw for group in maker.CRATE_INPUTS.values() for raw in group),
                    *(raw for group in maker.CRATE_SCRIPTS.values() for raw in group),
                    *(raw for group in maker.RULE_SCRIPTS.values() for raw in group),
                    "patches/older/proxy-early.patch", "patches/latest/auth.patch",
                    "scripts/stage-family-02-cross.sh", "scripts/build-family-cross.sh",
                    "scripts/build-latest-release.sh", "scripts/stage-latest-release.sh"):
            path = self.repo / raw
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"contents of {raw}\n", encoding="utf-8")
        automation = self.repo / "scripts/automation"
        automation.mkdir(parents=True, exist_ok=True)

        self.layouts = self.repo / "layouts.tsv"
        self.classification = self.repo / "rust-release-classification.tsv"
        self.families = self.repo / "rust-release-families.tsv"
        self.write_tsv(
            self.layouts,
            ("ref", "commit", "rust_pin", "ring", "security_framework", "mio", "tokio",
             "serial2", "webbrowser", "selection", "stage_source", "detail"),
            [(ref, oid(ref, "commit"), pin, "0.17.14", "2.11.1,3.5.1", mio, tokio, serial2,
              webbrowser, "" if why else selection(ref, mio, tokio, serial2, webbrowser),
              "failed" if why else "ok", why)
             for ref, _, pin, mio, tokio, serial2, webbrowser, why in RELEASES],
        )
        self.write_tsv(
            self.classification,
            ("ref", "tag_object", "peeled_commit", "classification_status",
             "family_signature_sha256"),
            [(ref, oid(ref, "tag"), oid(ref, "commit"), "ok", family[1])
             for ref, family, *_ in RELEASES]
            # The canary of the latest-track recipe that is already registered.
            + [("rust-v0.150.0", oid("rust-v0.150.0", "tag"), oid("rust-v0.150.0", "commit"),
                "ok", NINTH[1])],
        )
        self.write_tsv(
            self.families,
            ("schema_version", "family_id", "family_signature_sha256", "representative_ref"),
            [("1", family[0], family[1], "rust-v0.0.0") for family in (SECOND, THIRD, FOURTH, NINTH)],
        )
        # The registry as it is today: the reviewed recipe of 0.11.0 first,
        # the latest track last.
        self.reviewed = self.recipe("family-02-test", SECOND, "rust-v0.11.0", "historical",
                                    "scripts/stage-family-02-cross.sh", "scripts/build-family-cross.sh")
        self.latest = self.recipe("latest-test", NINTH, "rust-v0.150.0", "latest",
                                  "scripts/stage-latest-release.sh", "scripts/build-latest-release.sh")
        self.write_json(automation / "backport-recipes.json",
                        {"schema_version": 1, "recipes": [self.reviewed, self.latest]})
        self.write_json(automation / "canary-gates.json", {"schema_version": 1, "gates": []})

    def recipe(self, recipe_id: str, family: tuple[str, str], ref: str, kind: str,
               stage: str, build: str) -> dict[str, object]:
        """A complete recipe of another track, as the router demands it."""
        manifest = {
            "schema": maker.SCHEMA, "recipe_id": recipe_id, "family_id": family[0],
            "family_signature_sha256": family[1],
            "canary": {"ref": ref, "tag_object": oid(ref, "tag"), "commit": oid(ref, "commit")},
            "target": {"triple": "i686-apple-darwin", "minimum_macos": "10.6",
                       "compiler_commit": "a" * 40, "compiler_patch_sha256": "b" * 64},
            "scripts": [{"path": raw, "sha256": maker.sha256(self.repo / raw)} for raw in (build, stage)],
            "patches": [{"path": "compat/getentropy.c",
                         "sha256": maker.sha256(self.repo / "compat/getentropy.c")}],
            "patched_packages": ["ring@0.17.14"],
        }
        path = self.repo / "scripts/recipes" / recipe_id / "recipe.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.write_json(path, manifest)
        return {
            "recipe_id": recipe_id, "family_id": family[0], "family_signature_sha256": family[1],
            "recipe_kind": kind, "manifest_path": f"scripts/recipes/{recipe_id}/recipe.json",
            "recipe_digest": maker.sha256(path), "stage_script": stage, "build_script": build,
            "patched_packages": ["ring@0.17.14"], "canary_ref": ref, "supported_refs": [ref],
        }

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

    def older(self) -> list[dict[str, object]]:
        return [r for r in self.registry() if str(r["recipe_id"]).startswith("older-")]

    def test_groups_releases_that_are_built_from_the_same_inputs(self) -> None:
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        recipes = self.registry()
        # Reviewed recipes stay first and the latest track stays last.
        self.assertEqual(recipes[0], self.reviewed)
        self.assertEqual(recipes[-1], self.latest)
        self.assertEqual(
            [(r["canary_ref"], r["supported_refs"]) for r in self.older()],
            [
                ("rust-v0.117.0", ["rust-v0.117.0"]),
                ("rust-v0.116.0", ["rust-v0.116.0"]),
                ("rust-v0.30.0", ["rust-v0.24.0", "rust-v0.30.0"]),
                # The same family, but with a crate more to replace.
                ("rust-v0.23.0", ["rust-v0.23.0"]),
                ("rust-v0.21.0", ["rust-v0.12.0", "rust-v0.21.0"]),
                # 0.11.0 keeps the reviewed recipe that already lists it.
                ("rust-v0.10.0", ["rust-v0.10.0", "rust-v0.5.0"]),
            ],
        )
        for recipe in self.older():
            self.assertEqual(recipe["recipe_kind"], "historical")
            self.assertNotIn("follows_family", recipe)
            manifest_path = self.repo / str(recipe["manifest_path"])
            self.assertEqual(recipe["recipe_digest"],
                             hashlib.sha256(manifest_path.read_bytes()).hexdigest())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["recipe_id"], recipe["recipe_id"])
            self.assertEqual(manifest["patched_packages"], recipe["patched_packages"])
            self.assertEqual(sorted(recipe["patched_packages"]), recipe["patched_packages"])
            scripts = [item["path"] for item in manifest["scripts"]]
            self.assertIn(recipe["stage_script"], scripts)
            self.assertIn(recipe["build_script"], scripts)
            # A recipe pins the patches its own releases take, and no others.
            pinned = {item["path"] for item in manifest["patches"]}
            self.assertLessEqual(set(maker.PATCH_FILES), pinned)
            for crate, files in maker.CRATE_INPUTS.items():
                replaced = any(package.startswith(crate + "@") for package in recipe["patched_packages"])
                self.assertEqual(set(files) <= pinned, replaced, (recipe["canary_ref"], crate))
                self.assertEqual(bool(set(files) & pinned), replaced, (recipe["canary_ref"], crate))
            self.assertEqual("scripts/stub-v8-for-code-mode.py" in scripts,
                             any(package.startswith("v8@") for package in recipe["patched_packages"]))
            # The rule that makes reqwest start with Rustls, where it is applied.
            self.assertEqual("scripts/reqwest-rustls-by-default.py" in scripts,
                             any(package.startswith("reqwest@") for package in recipe["patched_packages"]))
            # The rule that turns Rustls on where a release leaves it off, and
            # the edges that adds to the release's lock.
            turned_on = manifest["patch_selection"]["reqwest-roots"] == "system"
            self.assertEqual("scripts/reqwest-rustls-system-roots.py" in scripts, turned_on)
            self.assertEqual(manifest["patch_selection"]["lock-edges"] != "none", turned_on)
            self.assertIn("scripts/lock-declared-edges.py", scripts)
            # A rule's script is pinned by the recipes whose releases it is applied to.
            self.assertEqual("scripts/exclude-x86-from-macos-cfg.py" in scripts,
                             manifest["patch_selection"]["realtime-webrtc"] == "cfg-rule")
            # Built with the track's compiler, whatever each release pins.
            self.assertEqual(manifest["target"]["rust_pin"], "1.95.0")
            self.assertEqual(manifest["target"]["compiler_commit"], maker.COMPILER_COMMIT)
        with_v8, with_aws_lc, newest, _, _, oldest = self.older()
        self.assertEqual(
            with_aws_lc["patched_packages"],
            ["aws-lc-sys@0.37.0", "coreaudio-sys@0.2.17", "cpal@0.15.3", "mach2@0.4.3", "mio@1.1.1",
             "os_info@3.14.0", "reqwest@0.12.28", "ring@0.17.14", "security-framework@2.11.1",
             "serial2@0.2.33", "tokio@1.49.0", "webbrowser@1.0.6"],
        )
        # The stand-in for V8 is one more crate the recipe replaces.
        self.assertEqual(
            with_v8["patched_packages"],
            ["coreaudio-sys@0.2.17", "cpal@0.15.3", "mach2@0.4.3", "mio@1.1.1", "os_info@3.14.0",
             "reqwest@0.12.28", "ring@0.17.14", "security-framework@2.11.1", "serial2@0.2.33",
             "tokio@1.49.0", "v8@146.4.0", "webbrowser@1.0.6"],
        )
        self.assertEqual(
            newest["patched_packages"],
            ["mio@1.0.4", "reqwest@0.12.23", "ring@0.17.14", "security-framework@2.11.1",
             "serial2@0.2.31", "tokio@1.47.1", "webbrowser@1.0.5"],
        )
        self.assertEqual(
            oldest["patched_packages"],
            ["mio@1.0.4", "reqwest@0.12.23", "ring@0.17.14", "security-framework@2.11.1",
             "tokio@1.46.1"],
        )
        pins = json.loads((self.repo / str(oldest["manifest_path"])).read_text())["release_rust_pins"]
        self.assertEqual(pins, {"rust-v0.10.0": "1.88.0", "rust-v0.5.0": "none"})
        # What the track refuses is reported, not given a recipe.
        self.assertIn("rust-v0.143.0\trefused\t" + REFUSED, result.stderr)
        self.assertIn("rust-v0.11.0\tkept\t", result.stderr)

    def test_a_patch_only_other_releases_take_does_not_change_a_recipe(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        before = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        # The stand-in for V8 is only part of the recipe that replaces V8.
        (self.repo / "patches/older/v8-stub/lib.rs").write_text("changed\n", encoding="utf-8")
        (self.repo / "scripts/stub-v8-for-code-mode.py").write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        after = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        changed = sorted(ref for ref in before if before[ref] != after[ref])
        self.assertEqual(changed, ["rust-v0.117.0"])
        # The serial2 patch belongs to the releases that lock serial2.
        (self.repo / "patches/older/serial2-ioctl-request-width.patch").write_text("changed\n")
        self.assertEqual(self.run_tool().returncode, 0)
        again = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        self.assertEqual(sorted(ref for ref in after if after[ref] != again[ref]),
                         ["rust-v0.116.0", "rust-v0.117.0", "rust-v0.30.0"])

    def test_source_patches_named_by_a_selection_are_pinned_from_where_they_are(self) -> None:
        with self.layouts.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        header = tuple(rows[0])
        newest = next(row for row in rows if row["ref"] == "rust-v0.117.0")
        newest["selection"] = newest["selection"].replace(
            "source=none", "source=proxy-early.patch,auth.patch")
        self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in rows])
        self.assertEqual(self.run_tool().returncode, 0)
        recipe = self.older()[0]
        manifest = json.loads((self.repo / str(recipe["manifest_path"])).read_text(encoding="utf-8"))
        pinned = {item["path"] for item in manifest["patches"]}
        self.assertLessEqual({"patches/older/proxy-early.patch", "patches/latest/auth.patch"}, pinned)
        self.assertEqual(manifest["patch_selection"]["source"], "proxy-early.patch,auth.patch")

        newest["selection"] = newest["selection"].replace("auth.patch", "no-such.patch")
        self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in rows])
        missing = self.run_tool()
        self.assertEqual(missing.returncode, 1)
        self.assertIn("source patch 'no-such.patch' is in 0 patch directories", missing.stderr)

    def test_a_release_that_keeps_its_client_in_codex_client_has_a_stage_script_of_its_own(self) -> None:
        # 0.142.x: the survey names, besides, the patches codex-client takes.
        (self.repo / maker.CODEX_CLIENT_STAGE_SCRIPT).write_text("codex-client stage\n", encoding="utf-8")
        (self.repo / "patches/older/proxy-codex-client.patch").write_text("proxy\n", encoding="utf-8")
        with self.layouts.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        header = tuple(rows[0])
        newest = next(row for row in rows if row["ref"] == "rust-v0.117.0")
        newest["selection"] += ";codex-client-source=proxy-codex-client.patch,auth.patch"
        self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in rows])
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        stages = {r["canary_ref"]: r["stage_script"] for r in self.older()}
        self.assertEqual(stages.pop("rust-v0.117.0"), maker.CODEX_CLIENT_STAGE_SCRIPT)
        self.assertEqual(set(stages.values()), {maker.STAGE_SCRIPT})
        recipe = next(r for r in self.older() if r["canary_ref"] == "rust-v0.117.0")
        manifest = json.loads((self.repo / str(recipe["manifest_path"])).read_text(encoding="utf-8"))
        self.assertIn(maker.CODEX_CLIENT_STAGE_SCRIPT, {item["path"] for item in manifest["scripts"]})
        self.assertLessEqual({"patches/older/proxy-codex-client.patch", "patches/latest/auth.patch"},
                             {item["path"] for item in manifest["patches"]})
        # The monitor runs that script for the release.
        routes = {
            route["ref"]: route
            for route in router.route(
                argparse.Namespace(
                    classification=self.classification, families=self.families,
                    recipes=self.repo / "scripts/automation/backport-recipes.json",
                    gates=self.repo / "scripts/automation/canary-gates.json",
                    repo_root=self.repo, output=self.repo / "unused.json",
                )
            )["routes"]
        }
        self.assertEqual(routes["rust-v0.117.0"]["stage_script"], maker.CODEX_CLIENT_STAGE_SCRIPT)
        self.assertEqual(routes["rust-v0.116.0"]["stage_script"], maker.STAGE_SCRIPT)
        # The script belongs to that recipe alone.
        before = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        (self.repo / maker.CODEX_CLIENT_STAGE_SCRIPT).write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        after = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        self.assertEqual(sorted(ref for ref in before if before[ref] != after[ref]), ["rust-v0.117.0"])

    def test_a_native_tls_on_security_framework_3_has_a_stage_script_of_its_own(self) -> None:
        # 0.105.0: native-tls uses security-framework 3.7.0 beside 2.11.1.
        patch = maker.SECURITY_FRAMEWORK_3_PATCHES["3.7.0"]
        for raw in (maker.SECURITY_FRAMEWORK_3_STAGE_SCRIPT, patch):
            (self.repo / raw).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / raw).write_text(f"contents of {raw}\n", encoding="utf-8")
        with self.layouts.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        header = tuple(rows[0])
        release = next(row for row in rows if row["ref"] == "rust-v0.116.0")
        release["security_framework"] = "2.11.1,3.7.0"
        release["selection"] += ";security-framework-3=3.7.0"
        self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in rows])
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        stages = {r["canary_ref"]: r["stage_script"] for r in self.older()}
        self.assertEqual(stages.pop("rust-v0.116.0"), maker.SECURITY_FRAMEWORK_3_STAGE_SCRIPT)
        self.assertEqual(set(stages.values()), {maker.STAGE_SCRIPT})
        recipe = next(r for r in self.older() if r["canary_ref"] == "rust-v0.116.0")
        manifest = json.loads((self.repo / str(recipe["manifest_path"])).read_text(encoding="utf-8"))
        self.assertIn(maker.SECURITY_FRAMEWORK_3_STAGE_SCRIPT, {item["path"] for item in manifest["scripts"]})
        self.assertIn(patch, {item["path"] for item in manifest["patches"]})
        # Both copies, in the order lock-local-crates.py lists them.
        packages = recipe["patched_packages"]
        self.assertEqual(packages, sorted(packages))
        self.assertLess(packages.index("security-framework@2.11.1"),
                        packages.index("security-framework@3.7.0"))
        self.assertEqual(manifest["patched_packages"], packages)
        routes = {
            route["ref"]: route
            for route in router.route(
                argparse.Namespace(
                    classification=self.classification, families=self.families,
                    recipes=self.repo / "scripts/automation/backport-recipes.json",
                    gates=self.repo / "scripts/automation/canary-gates.json",
                    repo_root=self.repo, output=self.repo / "unused.json",
                )
            )["routes"]
        }
        self.assertEqual(routes["rust-v0.116.0"]["stage_script"], maker.SECURITY_FRAMEWORK_3_STAGE_SCRIPT)
        self.assertEqual(routes["rust-v0.117.0"]["stage_script"], maker.STAGE_SCRIPT)
        # The script and the patch belong to that recipe alone.
        before = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        (self.repo / patch).write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        after = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        self.assertEqual(sorted(ref for ref in before if before[ref] != after[ref]), ["rust-v0.116.0"])

    def test_a_security_framework_3_selection_must_be_locked_and_alone(self) -> None:
        for raw in (maker.SECURITY_FRAMEWORK_3_STAGE_SCRIPT, maker.SECURITY_FRAMEWORK_3_PATCHES["3.7.0"]):
            (self.repo / raw).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / raw).write_text("stage\n", encoding="utf-8")
        with self.layouts.open(encoding="utf-8", newline="") as stream:
            original = list(csv.DictReader(stream, delimiter="\t"))
        header = tuple(original[0])
        cases = {
            "not locked": ("2.11.1,3.5.1", "", "security-framework 3.7.0 is not locked"),
            "no patch": ("2.11.1,3.6.0", "", "no patch for security-framework 3.6.0"),
            "with codex-client": ("2.11.1,3.7.0", ";codex-client-source=auth.patch",
                                  "no stage script takes both codex-client and security-framework 3"),
        }
        for label, (locked, more, message) in cases.items():
            with self.subTest(label):
                rows = [dict(row) for row in original]
                release = next(row for row in rows if row["ref"] == "rust-v0.116.0")
                version = locked.split(",")[1] if label != "not locked" else "3.7.0"
                release["security_framework"] = locked
                release["selection"] += f";security-framework-3={version}{more}"
                self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in rows])
                result = self.run_tool()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_the_monitor_routes_with_the_generated_registry(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        routes = {
            route["ref"]: route
            for route in router.route(
                argparse.Namespace(
                    classification=self.classification, families=self.families,
                    recipes=self.repo / "scripts/automation/backport-recipes.json",
                    gates=self.repo / "scripts/automation/canary-gates.json",
                    repo_root=self.repo, output=self.repo / "unused.json",
                )
            )["routes"]
        }
        by_canary = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        for ref, canary in (("rust-v0.5.0", "rust-v0.10.0"), ("rust-v0.10.0", "rust-v0.10.0"),
                            ("rust-v0.12.0", "rust-v0.21.0"), ("rust-v0.23.0", "rust-v0.23.0"),
                            ("rust-v0.24.0", "rust-v0.30.0")):
            self.assertEqual(routes[ref]["route_status"], "canary_required", ref)
            self.assertEqual(routes[ref]["recipe_id"], by_canary[canary], ref)
            self.assertEqual(routes[ref]["stage_script"], "scripts/stage-older-release.sh")
            self.assertEqual(routes[ref]["build_script"], "scripts/build-older-cross.sh")
        self.assertEqual(routes["rust-v0.11.0"]["recipe_id"], "family-02-test")
        self.assertEqual(routes["rust-v0.117.0"]["recipe_id"], by_canary["rust-v0.117.0"])
        # A release the track refuses has no recipe of its own.
        self.assertEqual(routes["rust-v0.143.0"]["route_status"], "recipe_scope_mismatch")

    def test_a_changed_input_gives_new_recipes_and_removes_the_old_ones(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        before = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        self.assertEqual(self.run_tool().returncode, 0)
        self.assertEqual(before, {r["canary_ref"]: r["recipe_id"] for r in self.older()})

        (self.repo / "scripts/stage-older-cross.sh").write_text("changed\n", encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        after = {r["canary_ref"]: r["recipe_id"] for r in self.older()}
        self.assertTrue(all(before[ref] != after[ref] for ref in before))
        present = sorted(path.name for path in (self.repo / "scripts/recipes").iterdir())
        self.assertEqual(present, sorted([*after.values(), "family-02-test", "latest-test"]))
        # The other tracks' entries were not touched.
        self.assertEqual((self.registry()[0], self.registry()[-1]), (self.reviewed, self.latest))

    def test_check_writes_nothing_and_a_gated_recipe_is_never_dropped_silently(self) -> None:
        check = self.run_tool("--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(self.registry(), [self.reviewed, self.latest])

        self.assertEqual(self.run_tool().returncode, 0)
        gated = self.older()[0]["recipe_id"]
        self.write_json(self.repo / "scripts/automation/canary-gates.json",
                        {"schema_version": 1, "gates": [{"recipe_id": gated}]})
        (self.repo / "scripts/build-older-cross.sh").write_text("changed\n", encoding="utf-8")
        result = self.run_tool()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"still have a canary gate; remove the gate deliberately first: {gated}",
                      result.stderr)
        self.assertEqual(self.older()[0]["recipe_id"], gated)

    def test_refuses_a_survey_that_disagrees_with_itself_or_the_classification(self) -> None:
        with self.layouts.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        header = tuple(rows[0])

        def rewrite(change) -> None:
            edited = [dict(row) for row in rows]
            change(edited)
            self.write_tsv(self.layouts, header, [tuple(row[name] for name in header) for row in edited])

        cases = {
            "a selection for another tokio": (
                lambda edited: edited[-1].update(tokio="1.44.2"), "tokio is locked at '1.44.2'"),
            "a release without the replaced ring": (
                lambda edited: edited[-1].update(ring="0.16.20"), "ring 0.17.14 is not locked"),
            "another commit than was classified": (
                lambda edited: edited[-1].update(commit="0" * 40),
                "surveyed commit differs from the classification"),
            "a prerelease": (
                lambda edited: edited[-1].update(ref="rust-v0.5.0-alpha.1"), "not a final release"),
        }
        for label, (change, message) in cases.items():
            with self.subTest(label):
                rewrite(change)
                result = self.run_tool("--check")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
