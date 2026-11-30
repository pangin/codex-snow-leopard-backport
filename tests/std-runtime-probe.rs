use std::collections::HashMap;
use std::env;
use std::fs;
use std::process::Command;
use std::thread;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

fn main() {
    let wall_seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system time before Unix epoch")
        .as_secs();

    let monotonic = Instant::now();
    let thread_value = thread::spawn(|| 40_u32 + 2)
        .join()
        .expect("thread panicked");

    let mut randomized = HashMap::new();
    randomized.insert("snow-leopard", thread_value);

    let base = env::temp_dir().join(format!("codex-sl-{}", std::process::id()));
    let source = base.with_extension("source");
    let destination = base.with_extension("copy");
    fs::write(&source, b"codex-snow-leopard-runtime-probe\n").expect("write failed");
    let copied = fs::copy(&source, &destination).expect("copy failed");
    let payload = fs::read(&destination).expect("read failed");

    let child = Command::new("/usr/bin/true")
        .current_dir(env::temp_dir())
        .status()
        .expect("process spawn failed");

    fs::remove_file(&source).expect("source cleanup failed");
    fs::remove_file(&destination).expect("destination cleanup failed");

    assert!(child.success());
    assert_eq!(randomized.get("snow-leopard"), Some(&42));
    assert_eq!(copied as usize, payload.len());

    println!(
        "snow-leopard-std-runtime-probe wall={wall_seconds} elapsed_ns={} bytes={} thread={thread_value}",
        monotonic.elapsed().as_nanos(),
        payload.len()
    );
}
