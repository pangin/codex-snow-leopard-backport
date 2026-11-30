# Snow Leopard backport canary families

Generated from `rust-release-classification.tsv` (SHA-256 `994abe3ead57be9a662442132cd74703244619b0843f7f8e4665ac281cf99842`). 1,549 physical refs collapse into 18 compatibility-surface families. The newest ref in each family is a discovery-time representative; committed recipes pin their own immutable canaries. Passing a canary does not by itself mark the other physical refs complete. Current build and runtime evidence is tracked separately in `RELEASE_MATRIX.md`.

| Family | Refs | First | Canary | Dependency surface | macOS source surfaces |
| --- | ---: | --- | --- | --- | --- |
| `slf-01-ab6914c92c1f` | 44 | `rust-v0.0.2504291921` | `rust-v0.4.0` | ring=0.17.14; mio=1.0.3; tokio=1.44.2 | none |
| `slf-02-52eca26f8470` | 17 | `rust-v0.5.0` | `rust-v0.11.0` | ring=0.17.14; mio=1.0.4; tokio=1.46.1 | none |
| `slf-03-c8304e900672` | 36 | `rust-v0.12.0` | `rust-v0.24.0-alpha.2` | ring=0.17.14; mio=1.0.4; tokio=1.47.1 | none |
| `slf-04-5ac511930f1e` | 297 | `rust-v0.24.0-alpha.3` | `rust-v0.78.0-alpha.9` | ring=0.17.14; mio=1.0.4; tokio=1.47.1; serial2=0.2.31 | none |
| `slf-05-32d387289a9b` | 15 | `rust-v0.43.0-alpha.6` | `rust-v0.44.0` | ring=0.17.14; mio=1.0.4; tokio=1.47.1; serial2=0.2.33 | none |
| `slf-06-d826f44bf08c` | 45 | `rust-v0.78.0-alpha.10` | `rust-v0.88.0-alpha.3` | ring=0.17.14; mio=1.0.4; tokio=1.48.0; serial2=0.2.31 | none |
| `slf-07-33faabf3ba60` | 80 | `rust-v0.88.0-alpha.4` | `rust-v0.94.0` | ring=0.17.14; mio=1.0.4; tokio=1.49.0; serial2=0.2.31 | none |
| `slf-08-9d68770147bc` | 32 | `rust-v0.94.0-alpha.11` | `rust-v0.99.0-alpha.9` | ring=0.17.14; mio=1.1.1; tokio=1.49.0; serial2=0.2.33 | none |
| `slf-09-242ad012a8dc` | 178 | `rust-v0.99.0-alpha.10` | `rust-v0.117.0-alpha.5` | ring=0.17.14; aws-lc=0.37.0; mio=1.1.1; tokio=1.49.0; serial2=0.2.33 | none |
| `slf-10-05592d942f22` | 11 | `rust-v0.105.0-alpha.17` | `rust-v0.105.0` | ring=0.17.14; aws-lc=0.37.0; mio=1.1.1; tokio=1.49.0; serial2=0.2.34 | none |
| `slf-11-ecc68557868e` | 218 | `rust-v0.117.0-alpha.6` | `rust-v0.138.0` | ring=0.17.14; aws-lc=0.39.0; mio=1.1.1; tokio=1.49.0; serial2=0.2.33 | none |
| `slf-12-10729c42bf04` | 93 | `rust-v0.138.0-alpha.7` | `rust-v0.143.0-alpha.37` | ring=0.17.14; aws-lc=0.39.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | none |
| `slf-13-f6ed1e135af2` | 117 | `rust-v0.143.0-alpha.38` | `rust-v0.149.0-alpha.3` | ring=0.17.14; aws-lc=0.39.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | proxy |
| `slf-14-4f8b7c18934f` | 56 | `rust-v0.149.0-alpha.4` | `rust-v0.152.1` | ring=0.17.14; aws-lc=0.39.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | no-follow, proxy |
| `slf-15-52b2a119ea50` | 49 | `rust-v0.153.0-alpha.3` | `rust-v0.155.1` | ring=0.17.14; aws-lc=0.39.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | no-follow, rmcp-stdio, proxy |
| `slf-16-14321f7d339c` | 25 | `rust-v0.155.0-alpha.5` | `rust-v0.155.0-alpha.16.4` | ring=0.17.14; aws-lc=0.45.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | no-follow, rmcp-stdio, proxy |
| `slf-17-fcb79d629907` | 160 | `rust-v0.156.0-alpha.8` | `rust-v0.166.0` | ring=0.17.14; aws-lc=0.45.0; mio=1.2.0; tokio=1.52.3; serial2=0.2.33 | no-follow, proxy |
| `slf-18-3b4ffc69e815` | 76 | `rust-v0.167.0-alpha.1` | `rust-v0.174.0-alpha.9` | ring=0.17.14; aws-lc=0.45.0; mio=1.2.4; tokio=1.52.3; serial2=0.2.33 | no-follow, proxy |
