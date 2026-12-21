#![cfg(feature = "servo-render")]
use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[test]
fn test_viewportd_command_parsing() {
    let mut child = Command::new(env!("CARGO_BIN_EXE_viewportd"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("Failed to spawn viewportd process");

    let mut stdin = child.stdin.take().expect("Failed to open stdin");
    let mut stdout = child.stdout.take().expect("Failed to open stdout");
    let mut stderr = child.stderr.take().expect("Failed to open stderr");

    // A `data:` address keeps the test free of the network.
    let page = "data:text/html,<html><head><title>RV8%20host</title></head><body><h1>Hello%20host</h1></body></html>";
    for command in [
        format!("NAV {page}"),
        "SIZE 800 600".to_string(),
        "SCROLL 0 100".to_string(),
        "FIND test FWD".to_string(),
        "FINDSTOP".to_string(),
        "CLICK 10 20".to_string(),
        // Malformed commands must not crash the daemon.
        "INVALID_CMD args".to_string(),
        "SIZE abc def".to_string(),
        "SCROLL abc".to_string(),
        "CLICK - -".to_string(),
    ] {
        let _ = writeln!(stdin, "{command}");
    }
    let _ = stdin.flush();

    // The first frame follows the page load, so wait for it instead of a fixed
    // time. Give up after thirty seconds, also when the daemon goes silent.
    let deadline = Instant::now() + Duration::from_secs(30);
    let mut output = Vec::new();
    let mut has_frame = false;
    let (chunks, chunk_rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut buffer = [0u8; 8192];
        while let Ok(read) = stdout.read(&mut buffer) {
            if read == 0 || chunks.send(buffer[..read].to_vec()).is_err() {
                break;
            }
        }
    });
    while !has_frame {
        let Some(left) = deadline.checked_duration_since(Instant::now()) else {
            break;
        };
        let Ok(chunk) = chunk_rx.recv_timeout(left) else {
            break;
        };
        output.extend_from_slice(&chunk);
        has_frame = output.windows(4).any(|w| w == b"RV8F");
    }

    let _ = stdin.write_all(b"QUIT\n");
    let _ = stdin.flush();
    drop(stdin);

    // The daemon must quit on its own. One that cannot is killed, and that
    // fails the test instead of leaving it waiting.
    let (err_tx, err_rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut err_bytes = Vec::new();
        let _ = stderr.read_to_end(&mut err_bytes);
        let _ = err_tx.send(err_bytes);
    });
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if Instant::now() < deadline + Duration::from_secs(10) => {
                std::thread::sleep(Duration::from_millis(50));
            }
            Ok(None) => {
                let _ = child.kill();
                break child.wait().expect("Failed to wait for killed child");
            }
            Err(error) => panic!("failed to wait for viewportd: {error}"),
        }
    };
    let err_bytes = err_rx
        .recv_timeout(Duration::from_secs(5))
        .unwrap_or_default();
    let code = status.code().unwrap_or(-1);

    // Either it succeeded (0) or failed to init headless display (1).
    // The daemon must not panic or crash because of the input.
    assert!(
        code == 0 || code == 1,
        "viewportd exited with unexpected code: {}. stderr: {}",
        code,
        String::from_utf8_lossy(&err_bytes)
    );

    if code == 0 {
        assert!(
            has_frame,
            "viewportd exited successfully but produced no pixel frame within thirty seconds. Output length: {}. stderr: {}",
            output.len(),
            String::from_utf8_lossy(&err_bytes)
        );
    }
}
