from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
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


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "classify-rust-releases.py"


def load_classifier_module() -> object:
    module_name = f"classify_rust_releases_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load release classifier")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


CLASSIFIER = load_classifier_module()


class ReleaseClassifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_root = (
            Path(__file__).resolve().parent / f".classifier-test-{uuid.uuid4().hex}"
        )
        self.test_root.mkdir()
        self.repo = self.test_root / "repository with spaces"
        self.work_tree = self.test_root / "work tree"
        self.work_tree.mkdir()
        subprocess.run(
            ["git", "init", "--bare", "-q", str(self.repo)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "release-test@example.invalid")

        (self.work_tree / "README.md").write_text("pre-workspace\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "pre-workspace")
        self.git("tag", "rust-v0.0.1")

        codex = self.work_tree / "codex-rs"
        (codex / "exec-server" / "src" / "no_follow").mkdir(parents=True)
        (codex / "rmcp-client" / "src").mkdir(parents=True)
        (codex / "http-client" / "src" / "outbound_proxy").mkdir(parents=True)
        (codex / "Cargo.toml").write_text(
            "[workspace]\n"
            "members = []\n\n"
            "[workspace.package]\n"
            'version = "0.1.0"\n',
            encoding="utf-8",
        )
        self.lock_bytes = (
            "version = 3\n\n"
            "[[package]]\nname = \"ring\"\nversion = \"0.17.14\"\n\n"
            "[[package]]\nname = \"aws-lc-sys\"\nversion = \"0.38.0\"\n\n"
            "[[package]]\nname = \"mio\"\nversion = \"1.2.0\"\n\n"
            "[[package]]\nname = \"tokio\"\nversion = \"1.52.3\"\n\n"
            "[[package]]\nname = \"tokio\"\nversion = \"0.2.25\"\n\n"
            "[[package]]\nname = \"serial2\"\nversion = \"0.2.33\"\n"
        ).encode("utf-8")
        (codex / "Cargo.lock").write_bytes(self.lock_bytes)
        for relative in (
            "exec-server/src/no_follow/unix.rs",
            "rmcp-client/src/macos_stdio.rs",
            "http-client/src/outbound_proxy/macos.rs",
        ):
            (codex / relative).write_text("// compatibility surface\n", encoding="utf-8")
        self.git("add", "codex-rs")
        self.git("commit", "-q", "-m", "workspace")
        self.git("tag", "-a", "rust-v0.1.0", "-m", "release 0.1.0")
        self.git("tag", "-a", "rust-v0.1.0-alias", "-m", "physical alias")

        self.inventory = self.test_root / "inventory.tsv"
        refs = (
            "rust-v0.1.0-alias",
            "rust-v0.0.1",
            "rust-v0.1.0",
            "rust-v0.1.0",
        )
        self.write_inventory(refs)

    def write_inventory(
        self,
        refs: tuple[str, ...] | list[str],
        path: Path | None = None,
    ) -> Path:
        destination = self.inventory if path is None else path
        object_ids: dict[str, tuple[str, str]] = {}
        for ref in dict.fromkeys(refs):
            object_ids[ref] = (
                self.git("rev-parse", f"refs/tags/{ref}").strip(),
                self.git("rev-parse", f"refs/tags/{ref}^{{commit}}").strip(),
            )
        with destination.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ["ref", "tag_object", "commit", "tag_date", "has_cargo_workspace"]
            )
            for index, ref in enumerate(refs):
                tag_date = (
                    "2026-01-03T00:00:00+00:00"
                    if ref == "rust-v0.1.0"
                    else f"2026-01-0{index + 1}T00:00:00+00:00"
                )
                writer.writerow(
                    [
                        ref,
                        object_ids[ref][0],
                        object_ids[ref][1],
                        tag_date,
                        "false" if ref == "rust-v0.0.1" else "true",
                    ]
                )
        return destination

    def tearDown(self) -> None:
        def remove_read_only(
            function: object, path: str, _error_info: object
        ) -> None:
            os.chmod(path, stat.S_IWRITE)
            function(path)  # type: ignore[operator]

        shutil.rmtree(self.test_root, onerror=remove_read_only)

    def git(self, *arguments: str) -> str:
        process = subprocess.run(
            [
                "git",
                f"--git-dir={self.repo}",
                f"--work-tree={self.work_tree}",
                *arguments,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return process.stdout

    def run_classifier(
        self,
        output_format: str,
        inventory: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repo",
                str(self.repo),
                "--inventory",
                str(self.inventory if inventory is None else inventory),
                "--format",
                output_format,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    def test_tsv_preserves_rows_and_classifies_compatibility_surfaces(self) -> None:
        head_before = self.git("rev-parse", "HEAD")
        status_before = self.git("status", "--porcelain=v1", "-uall")
        branch_before = self.git("symbolic-ref", "--short", "HEAD")

        process = self.run_classifier("tsv")

        self.assertEqual(process.returncode, 0, process.stderr)
        rows = list(csv.DictReader(io.StringIO(process.stdout), delimiter="\t"))
        self.assertEqual(
            [row["ref"] for row in rows],
            [
                "rust-v0.1.0-alias",
                "rust-v0.0.1",
                "rust-v0.1.0",
                "rust-v0.1.0",
            ],
        )
        self.assertEqual(len(rows), 4)

        release = rows[0]
        self.assertEqual(release["classification_status"], "ok")
        self.assertEqual(release["has_cargo_workspace"], "true")
        self.assertEqual(release["has_workspace_table"], "true")
        self.assertEqual(release["has_workspace_version"], "true")
        self.assertEqual(release["workspace_version"], "0.1.0")
        self.assertEqual(release["has_cargo_lock"], "true")
        self.assertEqual(
            release["cargo_lock_sha256"], hashlib.sha256(self.lock_bytes).hexdigest()
        )
        self.assertEqual(json.loads(release["ring_versions"]), ["0.17.14"])
        self.assertEqual(json.loads(release["aws_lc_sys_versions"]), ["0.38.0"])
        self.assertEqual(json.loads(release["mio_versions"]), ["1.2.0"])
        self.assertEqual(
            json.loads(release["tokio_versions"]), ["0.2.25", "1.52.3"]
        )
        self.assertEqual(json.loads(release["serial2_versions"]), ["0.2.33"])
        self.assertEqual(release["has_exec_server_no_follow_unix"], "true")
        self.assertEqual(release["has_rmcp_client_macos_stdio"], "true")
        self.assertEqual(release["has_http_client_outbound_proxy_macos"], "true")
        self.assertRegex(release["family_signature_sha256"], r"^[0-9a-f]{64}$")

        lock_oid = self.git(
            "rev-parse", f"{release['peeled_commit']}:codex-rs/Cargo.lock"
        ).strip()
        self.assertEqual(release["cargo_lock_blob"], lock_oid)

        missing = rows[1]
        self.assertEqual(missing["classification_status"], "missing_workspace")
        # A lightweight tag names the commit object directly; keep that exact
        # physical identity instead of synthesising an annotated-tag identity.
        self.assertEqual(missing["tag_object"], missing["peeled_commit"])
        self.assertEqual(
            missing["tag_object"],
            self.git("rev-parse", "refs/tags/rust-v0.0.1").strip(),
        )
        self.assertEqual(missing["has_cargo_workspace"], "false")
        self.assertEqual(missing["has_cargo_lock"], "false")
        self.assertEqual(json.loads(missing["ring_versions"]), [])
        self.assertNotEqual(
            missing["family_signature_sha256"],
            release["family_signature_sha256"],
        )

        # Distinct annotated tag objects at the same commit are retained, and
        # compatibility-equivalent refs receive the same family signature.
        self.assertEqual(
            rows[0]["tag_object"],
            self.git("rev-parse", "refs/tags/rust-v0.1.0-alias").strip(),
        )
        self.assertNotEqual(rows[0]["tag_object"], rows[0]["peeled_commit"])
        self.assertNotEqual(rows[0]["tag_object"], rows[2]["tag_object"])
        self.assertEqual(rows[0]["peeled_commit"], rows[2]["peeled_commit"])
        self.assertEqual(
            rows[0]["family_signature_sha256"],
            rows[2]["family_signature_sha256"],
        )
        self.assertEqual(rows[2], rows[3])

        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertEqual(self.git("status", "--porcelain=v1", "-uall"), status_before)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), branch_before)

    def test_jsonl_is_deterministic_and_keeps_version_arrays(self) -> None:
        first = self.run_classifier("jsonl")
        second = self.run_classifier("jsonl")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stdout, second.stdout)

        rows = [json.loads(line) for line in first.stdout.splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["ring_versions"], ["0.17.14"])
        self.assertEqual(rows[0]["tokio_versions"], ["0.2.25", "1.52.3"])
        self.assertIs(rows[0]["has_cargo_workspace"], True)
        self.assertIs(rows[1]["has_cargo_workspace"], False)
        self.assertEqual(rows[2], rows[3])

    def test_revision_expression_is_rejected_instead_of_resolved(self) -> None:
        inventory = self.test_root / "revision-expression.tsv"
        physical_ref = "rust-v0.1.0"
        # This is the exact accidental revision expression that motivated the
        # physical-ref lookup requirement.  It peels successfully if handed to
        # rev-parse, but it is not itself a tag name.
        expression = physical_ref + "^{}"
        with inventory.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(["ref", "tag_object", "commit"])
            writer.writerow(
                [
                    expression,
                    self.git("rev-parse", f"refs/tags/{physical_ref}").strip(),
                    self.git(
                        "rev-parse", f"refs/tags/{physical_ref}^{{commit}}"
                    ).strip(),
                ]
            )

        process = self.run_classifier("jsonl", inventory)

        self.assertEqual(process.returncode, 0, process.stderr)
        row = json.loads(process.stdout)
        self.assertEqual(row["classification_status"], "invalid_ref")
        self.assertEqual(row["tag_object"], "")
        self.assertEqual(row["peeled_commit"], "")
        self.assertFalse(row["has_cargo_workspace"])

    def test_unavailable_promised_blob_fails_instead_of_becoming_missing_path(
        self,
    ) -> None:
        manifest_oid = self.git(
            "rev-parse", "refs/tags/rust-v0.1.0^{commit}:codex-rs/Cargo.toml"
        ).strip()
        loose_object = self.repo / "objects" / manifest_oid[:2] / manifest_oid[2:]
        self.assertTrue(loose_object.is_file(), "fixture blob should be loose")
        self.git("config", "extensions.partialClone", "origin")
        self.git("config", "remote.origin.promisor", "true")
        self.git("config", "remote.origin.partialCloneFilter", "blob:none")
        self.git(
            "config",
            "remote.origin.url",
            str(self.test_root / "remote-must-not-be-contacted"),
        )
        os.chmod(loose_object, stat.S_IWRITE)
        loose_object.unlink()

        process = self.run_classifier("jsonl")

        self.assertEqual(process.returncode, 2)
        self.assertEqual(process.stdout, "")
        self.assertIn(manifest_oid, process.stderr)
        self.assertIn("unavailable locally or corrupt", process.stderr)
        self.assertIn("lazy fetching is disabled", process.stderr)
        self.assertNotIn("missing_workspace", process.stderr)

    def test_git_process_count_is_constant_for_full_release_inventory(self) -> None:
        large_inventory = self.test_root / "large-inventory.tsv"
        self.write_inventory(["rust-v0.1.0"] * 1294, large_inventory)
        output = self.test_root / "large-output.jsonl"
        real_popen = subprocess.Popen
        invocations: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def counted_popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
            invocations.append((args, kwargs))
            return real_popen(*args, **kwargs)

        with mock.patch.object(
            CLASSIFIER.subprocess, "Popen", side_effect=counted_popen
        ):
            return_code = CLASSIFIER.main(
                [
                    "--repo",
                    str(self.repo),
                    "--inventory",
                    str(large_inventory),
                    "--format",
                    "jsonl",
                    "--output",
                    str(output),
                ]
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(len(output.read_text(encoding="utf-8").splitlines()), 1294)
        # Two one-shot discovery commands plus two persistent cat-file
        # processes, regardless of the inventory row count.
        self.assertEqual(len(invocations), 4)
        for _args, kwargs in invocations:
            environment = kwargs.get("env")
            self.assertIsInstance(environment, dict)
            self.assertEqual(environment.get("GIT_NO_LAZY_FETCH"), "1")


if __name__ == "__main__":
    unittest.main()
