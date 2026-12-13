# Release backport matrix

The authoritative release set is every physical Git ref matching `refs/tags/rust-v*` in the official OpenAI Codex repository. The inventory script records the tag object and peeled commit so annotated and lightweight tags are handled without aliases disappearing.

At the current snapshot (2026-11-30) there are 1,549 physical refs. That count must be regenerated immediately before the final audit; it is not a permanent constant.

The current immutable inventory has SHA-256
`57eaa4e7ccf77bce9682514cd3343512341a7ce7470c630c5bfbc2998d5ecf87`.
All 1,549 rows passed object-identity and source-surface classification. The
classification TSV has SHA-256
`994abe3ead57be9a662442132cd74703244619b0843f7f8e4665ac281cf99842`
and collapses to 18 dependency/source-surface canary families documented in
`BACKPORT_FAMILIES.md`. These families schedule representative builds; they do
not replace the per-ref completion evidence required below.

## Official releases among the tags

A tag is not a release. `rust-release-catalog.tsv` (SHA-256 `9faffe7849f45faa0ebbc7a99de8ec912c13bf6972cfe21fef8426445b0ccda6`)
joins every physical tag with the GitHub Releases of the official repository
as published on 2026-11-30:

| Kind | Tags | Notes |
| --- | ---: | --- |
| Final release | 187 | `rust-v0.2.0` to `rust-v0.172.0`; `releases/latest` is `rust-v0.172.0` |
| Prerelease | 1,098 | alpha and beta builds, published as GitHub prereleases |
| Tag without a release | 264 | includes the 46 date-versioned `rust-v0.0.YYMMDDhhmm` tags of April and May 2025 |

Eighteen tags are spelled outside the usual pattern (`rust-v.0.0.*`,
`rust-vv*`, `rust-vrust-v*`, and the bare `-alpha`/`-beta` tags of 0.9 and
0.11); they are inventoried and classified like every other tag. The CLI
written in TypeScript that preceded the Rust rewrite was never tagged
`rust-v*` and is outside this matrix.

The final releases are the ones the backport targets first. By family:
slf-01 3, slf-02 7, slf-03 10, slf-04 47, slf-05 1, slf-06 8, slf-07 7,
slf-08 4, slf-09 15, slf-10 1, slf-11 20, slf-12 9, slf-13 13, slf-14 7,
slf-15 8, slf-17 18, slf-18 9 (slf-16 has prereleases only).

## Status of every final release

`rust-release-status.tsv` has one row for each of the 187 final releases:
its commit and family, the Rust release it pins, the recipe the registry
routes it to, whether it was built and the digest of the binary, how far it
was verified, and otherwise what stands in the way. It is written from the
records only and can be regenerated at any time:

```sh
python scripts/automation/physical-rows.py --receipts artifacts/receipts \
    --db artifacts/release-state.sqlite3 --table rust-release-physical.tsv
python scripts/automation/route-release-recipes.py \
    --classification rust-release-classification.tsv --families rust-release-families.tsv \
    --recipes scripts/automation/backport-recipes.json --gates scripts/automation/canary-gates.json \
    --output routes.json
python scripts/automation/release-status-report.py --catalog rust-release-catalog.tsv \
    --routes routes.json --survey rust-release-latest-layouts.tsv \
    --survey rust-release-older-layouts.tsv --physical rust-release-physical.tsv \
    --ledger /path/to/backports/ledger.tsv --ledger /path/to/backports-older/ledger.tsv \
    --output rust-release-status.tsv
python scripts/automation/status-sentences.py
```

The last command writes the counts into this file and the README, between
their markers; a test fails when the documents and the tables disagree.

A build counts for a release only when it was made with the recipe the
registry names today. Builds made with an earlier version of a recipe stay in
the ledger as history.

Every final release routes to a recipe.
<!-- gates:begin -->36 recipes have a physical canary and route their 186 releases as `ready`; the canaries are `rust-v0.4.0`, `rust-v0.10.0`, `rust-v0.11.0`, `rust-v0.21.0`, `rust-v0.23.0`, `rust-v0.41.0`, `rust-v0.44.0`, `rust-v0.63.0`, `rust-v0.77.0`, `rust-v0.87.0`, `rust-v0.94.0`, `rust-v0.98.0`, `rust-v0.104.0`, `rust-v0.116.0`, `rust-v0.118.0`, `rust-v0.132.0`, `rust-v0.138.0`, `rust-v0.139.0`, `rust-v0.142.1`, `rust-v0.142.5`, `rust-v0.143.0`, `rust-v0.144.6`, `rust-v0.145.0`, `rust-v0.146.1`, `rust-v0.147.0`, `rust-v0.148.0`, `rust-v0.152.1`, `rust-v0.154.0`, `rust-v0.155.1`, `rust-v0.156.1`, `rust-v0.157.1`, `rust-v0.163.0`, `rust-v0.165.0`, `rust-v0.166.0`, `rust-v0.170.0` and `rust-v0.172.0`.<!-- gates:end -->
The counts in this section are written by `scripts/automation/status-sentences.py`
from the tables. The table reads:

| Releases | State |
| ---: | --- |
| 42 | 0.149.0 to 0.172.0, latest track. `rust-v0.172.0` is built with every client on Rustls, passed every device check and is installed on the Mac. <!-- latest-progress:begin -->Built with the current recipes: 28 of 42 (0.152.1 to 0.153.0, 0.153.2, 0.153.4 to 0.154.0, 0.155.1 to 0.156.1, 0.157.1 to 0.158.0, 0.159.1, 0.159.3 to 0.163.0, 0.165.0 to 0.166.0, 0.167.1 to 0.172.0); run on the Mac: 22 (0.152.1, 0.154.0, 0.155.1, 0.156.1, 0.157.1 to 0.158.0, 0.159.1, 0.159.3, 0.160.1, 0.162.0 to 0.163.0, 0.165.0 to 0.166.0, 0.167.1 to 0.172.0). 2 did not build (0.164.0, 0.167.0): `rust-release-status.tsv` has the step and the first error.<!-- latest-progress:end --> Every recipe of the track changed on 2026-12-01 with the fixes for the three faults the first device run of 0.172.0 found, and again on 2026-12-02 with Rustls for every client and the `os_info` change; the builds made before are history. The batch builds the track again, newest first. `rust-v0.155.1` also has the earlier binary that was the Mac's default until 2026-12-01 |
| 145 | 0.2.0 to 0.148.0, older track, 27 recipes. All stage against their own commits and one release of every layout type-checks (below). <!-- older-progress:begin -->Built: 130 of 145 (0.2.0 to 0.50.0, 0.53.0 to 0.98.0, 0.102.0, 0.104.0, 0.107.0, 0.112.0, 0.115.0 to 0.116.0, 0.118.0 to 0.120.0, 0.122.0 to 0.123.0, 0.125.0 to 0.134.0, 0.136.0 to 0.148.0); run on the Mac: 116 (0.2.0 to 0.50.0, 0.53.0 to 0.98.0, 0.102.0, 0.104.0, 0.116.0, 0.118.0, 0.128.0, 0.131.0 to 0.132.0, 0.137.0 to 0.140.0, 0.142.0 to 0.148.0). 3 did not build (0.52.0, 0.105.0, 0.135.0): `rust-release-status.tsv` has the step and the first error.<!-- older-progress:end --> A release counts as run on the Mac when its binary passed the device checks that apply to it, the request to the API among them. From 0.42 the builds start their clients with the Rustls the release compiles in; before 0.42 the kit turns Rustls on in the local `reqwest` and a client trusts the Mac's own trust settings (README, "What the kit changes"). Every recipe of the track changed with that on 2026-12-02, and the builds made before are history. `rust-v0.11.0` is built by this track like its neighbours; the reviewed recipe that first built it is history as well |

What the older track has been checked with, each for i686-apple-darwin with
the patched Rust 1.95. A type-check (`build-older-cross.sh --check`) compiles
every crate of the CLI without generating code or linking:

| Release | Stands for | Result |
| --- | --- | --- |
| `rust-v0.3.0` | 0.2 to 0.21: four replaced crates | type-checks; builds; static verification passes. Checked before `reqwest` became the fifth |
| `rust-v0.4.0` | 0.2 to 0.4: Rustls turned on in `reqwest` 0.12.15, five declared lock edges | type-checks; the lock is the release's own with those five edges |
| `rust-v0.10.0` | 0.5 to 0.23: the same in `reqwest` 0.12.22, four edges | type-checks; the lock is the release's own with those four edges |
| `rust-v0.41.0` | 0.24 to 0.41: the same in `reqwest` 0.12.23, four edges | type-checks; builds (26,391,228 bytes, SHA-256 `c2ab342e7e6a2fc5a058dce84ad4b6d70429f07b9aa88921ea5523a14bb4aa60`); static verification passes; on the Mac every device check passes, the request to the API among them (401 over HTTPS, device logs `0.41.0-20261202-061744`). A trial build outside the batch |
| `rust-v0.23.0` | `webbrowser` 1.0 | type-checks |
| `rust-v0.63.0` | `serial2`, clipboard and keyring crates | type-checks |
| `rust-v0.105.0` | first voice input; `serial2` 0.2.34, `webbrowser` 1.1 | type-checks |
| `rust-v0.116.0` | `aws-lc-sys` 0.37, voice input | type-checks |
| `rust-v0.117.0` | first V8 layout | type-checks |
| `rust-v0.119.0`, `rust-v0.130.0`, `rust-v0.139.0` | V8, voice input and WebRTC together: first, middle and last release that links WebRTC | type-check |
| `rust-v0.142.5` | V8 layout with the proxy source still in `codex-client` (0.142.2 to 0.142.5) | type-checks; its first build stopped at the link (below) |
| `rust-v0.143.0`, `0.144.0`, `0.145.0` | proxy factory builds the clients (two auth layouts) | type-check |
| `rust-v0.146.1` | V8 stand-in, proxy source, client builder without a Rustls switch | type-checks; builds (252,596,040 bytes, SHA-256 `f2e4c2d799c297ffd4732452e35709f33f5179f9a09667e77b9ad6f73947b4b6`); static verification passes. A trial build outside the batch, made before the last change to the staging script |
| `rust-v0.148.0` | proxy source without V8 in the CLI | type-checks |

The first checks of 0.116, 0.117, 0.130 and the first link of 0.146.1 each
stopped at one more thing 10.6 lacks; those are the patches for `aws-lc-sys`,
`coreaudio-sys`, `mach2`, `cpal`, WebRTC and `SecTrustSetOCSPResponse`
described in the README. The first link of 0.142.5 (2026-12-02) stopped at two
CFNetwork constants of OS X 10.7 that its proxy source in `codex-client` reads;
those four releases are staged by `scripts/stage-older-release-codex-client.sh`.

"Verification" in that table is `physical` only for the exact binary that ran
on the Mac, `static` for a binary that passed the verifier here, and `none`
otherwise.

## Current verified milestones

The releases that have run on the Mac, and what each run consisted of, are in
`rust-release-physical.tsv`; every one of those runs sent a request to the API
that the service answered. The Mac's default `codex` is this one:

| Ref | Family | Highest validated stage | Exact binary SHA-256 | Remaining gates |
| --- | --- | --- | --- | --- |
| `rust-v0.172.0` | `slf-18-3b4ffc69e815` | `complete` on 2026-12-02: locked cross-build with patched Rust 1.99.1 and every HTTP client on Rustls, static verification, and on the physical Mac the probes, version, help, terminal UI, the sign-in checks, a request to the API that the service refused with 401 over HTTPS and over the WebSocket, and completion. Installed as the default `codex`. A second build in the same paths, five hours later, gave the same file | `803c6ef265e1caf94ebfa8712d573a2911f221b73392114e80faaa59e6554533` (recipe `latest-slf18-rust1.99.1-172f680f`) | None for this physical ref. Signing in to an account is the owner's step |

### Milestones from before the checks sent a request to the API

These rows summarize state-database evidence of runs that were complete by
what the checks consisted of then: version, help and the functional probes,
and for 0.172.0 the terminal UI and the sign-in checks as well. None of these
binaries reaches the service from the Mac (README, "Status"). They are
history; all 45 such runs are in `rust-release-physical-before-api-check.tsv`.

| Ref | Family | Highest validated stage | Exact binary SHA-256 | Remaining gates |
| --- | --- | --- | --- | --- |
| `rust-v0.172.0` | `slf-18-3b4ffc69e815` | `complete` on 2026-12-01: locked cross-build with patched Rust 1.99.1, static verification, and on the physical Mac the probes, version, help, terminal UI, sign-in and completion checks. Installed as the default `codex` | `5ed7bbb050e7e0dc21b7ff531ce3b8320f527799ed13b0ca0bf7910677bdd950` (recipe `latest-slf18-rust1.99.1-3e769783`) | None for this physical ref. Signing in to an account is the owner's step |
| `rust-v0.155.1` | `slf-15-52b2a119ea50` | `complete`: locked build, static verification, and authenticated version/help/functional probes on physical Mac OS X 10.6.8 | `a25c392d1bc5f45674575bbb8504ae12491e42c778b672c6ccdae5d33f1681d8` | None for this physical ref |
| `rust-v0.4.0` | `slf-01-ab6914c92c1f` | `complete`: provenance-bound byte-identical rebuild, static verification, and authenticated version/help/functional probes on physical Mac OS X 10.6.8 | `e699bd2303e91afa8eda626a1f59ac8a5ff5a125982bb9215e60a40bdf7ecb3b` | None for this physical ref |
| `rust-v0.11.0` | `slf-02-52eca26f8470` | `complete`: recipe-bound byte-identical locked/offline rebuild, static verification, and authenticated i386 version/help/functional probes on physical Mac OS X 10.6.8 | `e4012df44e482b4f0ad90ef7cb15983fea08ba912085d2945d17e523899d6847` | None for this physical ref |

On 2026-11-30 `rust-v0.11.0` was rebuilt on a new builder through the same pinned recipe. The result passes static verification but is a different file (17,972,316 bytes, SHA-256 `660dcc106e52177a377161ae6853a0d03588dc4beee851e1a1d5158a9f223552`): builds are byte-identical only within one builder, because source paths are embedded. The completed evidence above belongs to the binary named in the table.

The `rust-v0.4.0` canary result does not complete the other 43 physical refs in
Family 01. The `rust-v0.11.0` canary result unlocks only its exact version-bound
recipe. The other 16 Family 02 refs remain fail-closed until version-correct
recipe variants are built and verified.

## Evidence required per ref

Each row in the generated TSV must contain:

| Field | Required evidence |
| --- | --- |
| `ref` | Exact physical `rust-v*` ref name |
| `tag_object` | Object ID stored by the tag ref |
| `commit` | Peeled source commit built |
| `source_version` | Workspace package version after lock normalization |
| `patch_family` | Named, versioned compatibility patch family |
| `compiler_commit` | Exact patched Rust compiler source commit |
| `build_status` | Successful locked `i686-apple-darwin` release build |
| `binary_sha256` | Hash of the exact binary tested |
| `macho_status` | i386, minimum 10.6, and no forbidden unresolved symbols |
| `runtime_host` | Real Snow Leopard machine identity and OS build |
| `version_status` | `codex --version` exited zero and matched the ref version |
| `help_status` | `codex --help` exited zero with nonempty output |
| `functional_status` | Version-appropriate functional probes: the terminal UI started in a pseudo-terminal, shown its first screen and left again; one request to the API that the service itself answered over HTTPS; and shell completion where the release has it |
| `log_paths` | Immutable build and runtime logs for the row |

No row may be marked complete from `cargo check`, a successful link alone, another tag at the same commit, or emulation-only execution. Exact-commit deduplication can reuse compilation artifacts, but every physical ref must still have an explicit row and version-output evidence.

## Global completion gates

1. Reinventory the official repository and prove that matrix ref count and set equal the current physical `rust-v*` ref set.
2. Require every row to have all evidence fields above and no pending, skipped, or expected-failure state.
3. Recompute every stored binary hash before publication.
4. Run the complete runtime batch on the real Mac OS X 10.6.8 host, not QEMU alone.
5. Publish the patch families, toolchain commit, scripts, matrix, and logs without credentials, Apple SDK files, Cargo caches, or proprietary binaries.
