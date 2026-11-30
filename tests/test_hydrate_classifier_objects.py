from __future__ import annotations

import csv
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
import uuid
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "hydrate-classifier-objects.py"
CLASSIFIER = ROOT / "scripts" / "classify-rust-releases.py"
TARGET_PATHS = (
    "codex-rs/Cargo.toml",
    "codex-rs/Cargo.lock",
    "codex-rs/exec-server/src/no_follow/unix.rs",
    "codex-rs/rmcp-client/src/macos_stdio.rs",
    "codex-rs/http-client/src/outbound_proxy/macos.rs",
)


def load_module() -> object:
    name = f"hydrate_classifier_objects_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load hydration helper")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


HELPER = load_module()


class HydrateClassifierObjectsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parent / f".hydration-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.source = self.root / "source"
        self.origin = self.root / "origin.git"
        self.partial = self.root / "partial clone"
        self.inventory = self.root / "inventory.tsv"
        self.git(self.root, "init", "-q", str(self.source))
        self.git(self.source, "config", "user.name", "Hydration Test")
        self.git(
            self.source,
            "config",
            "user.email",
            "hydration-test@example.invalid",
        )
        self.git(self.source, "config", "core.autocrlf", "false")

        (self.source / "README.md").write_text("before workspace\n", encoding="utf-8")
        self.git(self.source, "add", "README.md")
        self.git(self.source, "commit", "-q", "-m", "pre-workspace")
        self.git(self.source, "tag", "rust-v0.0.1")

        codex = self.source / "codex-rs"
        (codex / "exec-server" / "src" / "no_follow").mkdir(parents=True)
        (codex / "rmcp-client" / "src").mkdir(parents=True)
        (codex / "http-client" / "src" / "outbound_proxy").mkdir(parents=True)
        (codex / "Cargo.toml").write_text(
            "[workspace]\n[workspace.package]\nversion = \"0.1.0\"\n",
            encoding="utf-8",
        )
        (codex / "Cargo.lock").write_text(
            "version = 3\n\n[[package]]\nname = \"ring\"\nversion = \"0.17.14\"\n",
            encoding="utf-8",
        )
        for relative in TARGET_PATHS[2:]:
            (self.source / relative).write_text(
                f"// unique fixture: {relative}\n", encoding="utf-8"
            )
        self.git(self.source, "add", "codex-rs")
        self.git(self.source, "commit", "-q", "-m", "workspace")
        self.git(self.source, "tag", "-a", "rust-v0.1.0", "-m", "release")
        self.git(
            self.source,
            "tag",
            "-a",
            "rust-v0.1.0-alias",
            "-m",
            "release alias",
        )

        # A promisor-style fixture without any transport dependency.  Copying
        # preserves commits, tags, trees, index and checkout; below we remove
        # only the promised target blobs.  The fetch integration test supplies
        # those loose objects through a fake exact-object transport.
        shutil.copytree(self.source, self.partial)
        self.git(self.partial, "remote", "add", "origin", str(self.origin))
        self.git(self.partial, "config", "extensions.partialClone", "origin")
        self.git(self.partial, "config", "remote.origin.promisor", "true")
        self.git(self.partial, "config", "remote.origin.partialCloneFilter", "blob:none")
        self.write_inventory(
            [
                "rust-v0.1.0-alias",
                "rust-v0.0.1",
                "rust-v0.1.0",
                "rust-v0.1.0",
            ]
        )
        self.target_oids = {
            self.git(
                self.source,
                "rev-parse",
                f"refs/tags/rust-v0.1.0^{{commit}}:{path}",
            ).strip()
            for path in TARGET_PATHS
        }
        for oid in self.target_oids:
            loose_object = self.partial / ".git" / "objects" / oid[:2] / oid[2:]
            if not loose_object.is_file():
                raise AssertionError(f"fixture object is not loose: {oid}")
            os.chmod(loose_object, stat.S_IWRITE)
            loose_object.unlink()

    def tearDown(self) -> None:
        def remove_read_only(function: object, path: str, _error: object) -> None:
            os.chmod(path, stat.S_IWRITE)
            function(path)  # type: ignore[operator]

        shutil.rmtree(self.root, onerror=remove_read_only)

    @staticmethod
    def git(directory: Path, *arguments: str) -> str:
        process = subprocess.run(
            ["git", "-C", str(directory), *arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if process.returncode != 0:
            raise AssertionError(
                f"git {' '.join(arguments)} failed ({process.returncode}): "
                f"{process.stderr}"
            )
        return process.stdout

    def write_inventory(self, refs: list[str], destination: Path | None = None) -> Path:
        output = destination or self.inventory
        with output.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ["ref", "tag_object", "commit", "tag_date", "has_cargo_workspace"]
            )
            for ref in refs:
                tag_object = self.git(
                    self.source, "rev-parse", f"refs/tags/{ref}"
                ).strip()
                commit = self.git(
                    self.source, "rev-parse", f"refs/tags/{ref}^{{commit}}"
                ).strip()
                writer.writerow(
                    [
                        ref,
                        tag_object,
                        commit,
                        "2026-09-20T00:00:00+00:00",
                        "false" if ref == "rust-v0.0.1" else "true",
                    ]
                )
        return output

    def run_helper(
        self,
        *extra: str,
        inventory: Path | None = None,
        classifier: Path | None = None,
        environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo",
                str(self.partial),
                "--inventory",
                str(inventory or self.inventory),
                "--classifier",
                str(classifier or CLASSIFIER),
                *extra,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
            check=False,
        )

    def offline_object_type(self, oid: str) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "LC_ALL": "C",
            }
        )
        return subprocess.run(
            ["git", "-C", str(self.partial), "cat-file", "-t", oid],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
            check=False,
        )

    def repository_state(
        self, repository: Path | None = None
    ) -> tuple[str, str, str, bytes | None, bytes | None, tuple[str, ...]]:
        target = repository or self.partial
        index_path = Path(
            self.git(target, "rev-parse", "--git-path", "index").strip()
        )
        if not index_path.is_absolute():
            index_path = target / index_path
        fetch_head = Path(
            self.git(target, "rev-parse", "--git-path", "FETCH_HEAD").strip()
        )
        if not fetch_head.is_absolute():
            fetch_head = target / fetch_head
        worktree_paths = tuple(
            sorted(
                path.relative_to(target).as_posix()
                for path in target.rglob("*")
                if ".git" not in path.relative_to(target).parts
            )
        )
        return (
            self.git(target, "symbolic-ref", "HEAD"),
            self.git(target, "show-ref"),
            self.git(target, "status", "--porcelain=v1", "-uall"),
            index_path.read_bytes() if index_path.is_file() else None,
            fetch_head.read_bytes() if fetch_head.is_file() else None,
            worktree_paths,
        )

    def test_offline_plan_then_one_exact_fetch_hydrates_classifier_inputs(self) -> None:
        self.assertTrue(self.target_oids)
        for oid in self.target_oids:
            self.assertNotEqual(self.offline_object_type(oid).returncode, 0)

        state_before = self.repository_state()

        first = self.run_helper()
        second = self.run_helper()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        plan = json.loads(first.stdout)
        self.assertEqual(plan["mode"], "plan")
        self.assertEqual(plan["status"], "needs_fetch")
        self.assertFalse(plan["fetch"]["transport_invoked"])
        self.assertEqual(plan["fetch"]["process_count"], 0)
        self.assertEqual(set(plan["missing_blob_oids"]), self.target_oids)
        self.assertEqual(plan["inventory"]["row_count"], 4)
        self.assertEqual(plan["inventory"]["unique_physical_ref_count"], 3)
        self.assertEqual(self.repository_state(), state_before)

        def fake_fetch(repository: Path, remote: str, object_ids: list[str]) -> None:
            self.assertEqual(repository, self.partial.resolve())
            self.assertEqual(remote, "origin")
            self.assertEqual(set(object_ids), self.target_oids)
            for oid in object_ids:
                source = self.source / ".git" / "objects" / oid[:2] / oid[2:]
                destination = repository / ".git" / "objects" / oid[:2] / oid[2:]
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)

        report_path = self.root / "fetch-report.json"
        with mock.patch.object(HELPER, "fetch_blobs", side_effect=fake_fetch) as fetch:
            return_code = HELPER.main(
                [
                    "--repo",
                    str(self.partial),
                    "--inventory",
                    str(self.inventory),
                    "--classifier",
                    str(CLASSIFIER),
                    "--fetch",
                    "--remote",
                    "origin",
                    "--output",
                    str(report_path),
                ]
            )
        self.assertEqual(return_code, 0)
        fetch.assert_called_once()
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["mode"], "fetch")
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["missing_blob_count"], 0)
        self.assertTrue(report["fetch"]["transport_invoked"])
        self.assertEqual(report["fetch"]["process_count"], 1)
        self.assertEqual(
            set(report["fetch"]["requested_object_oids"]), self.target_oids
        )
        self.assertEqual(self.repository_state(), state_before)
        for oid in self.target_oids:
            object_type = self.offline_object_type(oid)
            self.assertEqual(object_type.returncode, 0, object_type.stderr)
            self.assertEqual(object_type.stdout.strip(), "blob")

        classification = subprocess.run(
            [
                sys.executable,
                str(CLASSIFIER),
                "--repo",
                str(self.partial),
                "--inventory",
                str(self.inventory),
                "--format",
                "jsonl",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(classification.returncode, 0, classification.stderr)
        rows = [json.loads(line) for line in classification.stdout.splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["classification_status"], "ok")
        self.assertEqual(rows[1]["classification_status"], "missing_workspace")

    def test_exact_inventory_identity_and_literal_ref_are_enforced(self) -> None:
        rows = list(csv.DictReader(self.inventory.read_text().splitlines(), delimiter="\t"))

        cases: list[tuple[str, str, str]] = []
        changed_tag = [dict(row) for row in rows]
        changed_tag[0]["tag_object"] = changed_tag[0]["commit"]
        cases.append(("tag-mismatch", "tag_object_mismatch", json.dumps(changed_tag)))
        changed_commit = [dict(row) for row in rows]
        changed_commit[0]["commit"] = "0" * 40
        cases.append(("commit-mismatch", "commit_object_mismatch", json.dumps(changed_commit)))
        changed_ref = [dict(row) for row in rows]
        changed_ref[0]["ref"] += "^{}"
        cases.append(("revision-expression", "invalid_inventory_ref", json.dumps(changed_ref)))

        for name, expected_code, encoded_rows in cases:
            with self.subTest(name=name):
                destination = self.root / f"{name}.tsv"
                values = json.loads(encoded_rows)
                with destination.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.DictWriter(
                        stream,
                        fieldnames=list(rows[0]),
                        delimiter="\t",
                        lineterminator="\n",
                    )
                    writer.writeheader()
                    writer.writerows(values)
                result = self.run_helper(inventory=destination)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                error = json.loads(result.stderr)
                self.assertEqual(error["status"], "error")
                self.assertEqual(error["error"]["code"], expected_code)

    def test_classifier_spec_is_parsed_but_never_executed(self) -> None:
        marker = self.root / "classifier-was-executed"
        specification = self.root / "classifier-spec.py"
        specification.write_text(
            "MANIFEST_PATH = 'codex-rs/Cargo.toml'\n"
            "LOCK_PATH = 'codex-rs/Cargo.lock'\n"
            "PATCH_TARGETS = {\n"
            "  'one': 'codex-rs/exec-server/src/no_follow/unix.rs',\n"
            "  'two': 'codex-rs/rmcp-client/src/macos_stdio.rs',\n"
            "  'three': 'codex-rs/http-client/src/outbound_proxy/macos.rs',\n"
            "}\n"
            f"open({str(marker)!r}, 'w').write('executed')\n",
            encoding="utf-8",
        )
        result = self.run_helper(classifier=specification)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())

    def test_repository_and_config_environment_poisoning_is_removed(self) -> None:
        baseline = self.run_helper()
        self.assertEqual(baseline.returncode, 0, baseline.stderr)

        poison = self.source / ".git"
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_DIR": str(poison),
                "GIT_WORK_TREE": str(self.source),
                "GIT_COMMON_DIR": str(poison),
                "GIT_OBJECT_DIRECTORY": str(poison / "objects"),
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(poison / "objects"),
                "GIT_INDEX_FILE": str(poison / "index"),
                "GIT_NAMESPACE": "poisoned",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "remote.origin.promisor",
                "GIT_CONFIG_VALUE_0": "false",
                "GIT_CONFIG_PARAMETERS": "'remote.origin.promisor=false'",
            }
        )
        poisoned = self.run_helper(environment=environment)
        self.assertEqual(poisoned.returncode, 0, poisoned.stderr)
        self.assertEqual(poisoned.stdout, baseline.stdout)

        poison_values = {
            name: value
            for name, value in environment.items()
            if (
                name in HELPER.GIT_CONTEXT_VARIABLES
                or name == "GIT_CONFIG_PARAMETERS"
                or name.startswith("GIT_CONFIG_")
            )
        }
        with mock.patch.dict(os.environ, poison_values, clear=False):
            cleaned = HELPER._git_environment()
        for name in poison_values:
            self.assertNotIn(name, cleaned)

    def test_fetch_uses_one_stdin_batch_for_all_exact_object_ids(self) -> None:
        object_ids = ["b" * 40, "a" * 40, "b" * 40]
        completed = subprocess.CompletedProcess([], 0, b"", b"")
        with (
            mock.patch.object(HELPER, "_remote_is_promisor") as promisor,
            mock.patch.object(HELPER.subprocess, "run", return_value=completed) as run,
        ):
            HELPER.fetch_blobs(self.partial, "origin", object_ids)

        promisor.assert_called_once_with(self.partial, "origin")
        run.assert_called_once()
        positional, keyword = run.call_args
        command = positional[0]
        self.assertIn("--stdin", command)
        self.assertIn("--no-write-fetch-head", command)
        self.assertIn("--no-tags", command)
        self.assertEqual(keyword["input"], ("a" * 40 + "\n" + "b" * 40 + "\n").encode())

    def test_real_local_partial_clone_exact_fetch(self) -> None:
        origin = self.root / "real-origin.git"
        partial = self.root / "real-partial"
        try:
            self.git(
                self.root, "clone", "-q", "--bare", str(self.source), str(origin)
            )
        except AssertionError as exc:
            # The managed Windows sandbox blocks Git's local upload-pack shell.
            # Normal CI and developer environments run this test by default.
            blocked_markers = (
                "couldn't create signal pipe",
                "Permission denied",
                "CreateFileMapping",
            )
            if any(marker in str(exc) for marker in blocked_markers):
                self.skipTest("sandbox blocks local Git upload-pack transport")
            raise
        self.git(origin, "config", "uploadpack.allowFilter", "true")
        self.git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.git(
            self.root,
            "clone",
            "-q",
            "--filter=blob:none",
            "--no-checkout",
            origin.resolve().as_uri(),
            str(partial),
        )
        environment = os.environ.copy()
        environment["GIT_NO_LAZY_FETCH"] = "1"
        for oid in self.target_oids:
            missing = subprocess.run(
                ["git", "-C", str(partial), "cat-file", "-t", oid],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=environment,
                check=False,
            )
            self.assertNotEqual(missing.returncode, 0)

        state_before = self.repository_state(partial)

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo",
                str(partial),
                "--inventory",
                str(self.inventory),
                "--classifier",
                str(CLASSIFIER),
                "--fetch",
                "--remote",
                "origin",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["fetch"]["process_count"], 1)
        self.assertEqual(
            set(report["fetch"]["requested_object_oids"]), self.target_oids
        )
        self.assertEqual(self.repository_state(partial), state_before)
        for oid in self.target_oids:
            present = subprocess.run(
                ["git", "-C", str(partial), "cat-file", "-t", oid],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=environment,
                check=False,
            )
            self.assertEqual(present.returncode, 0, present.stderr)
            self.assertEqual(present.stdout.strip(), "blob")


if __name__ == "__main__":
    unittest.main()
