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
    // time, and ask for a page read once a frame has arrived. Give up after
    // thirty seconds, also when the daemon goes silent.
    let deadline = Instant::now() + Duration::from_secs(30);
    let mut output = Vec::new();
    let mut asked_for_read = false;
    let mut frame_count = 0usize;
    let mut page_read: Option<serde_json::Value> = None;
    let (chunks, chunk_rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut buffer = [0u8; 8192];
        while let Ok(read) = stdout.read(&mut buffer) {
            if read == 0 || chunks.send(buffer[..read].to_vec()).is_err() {
                break;
            }
        }
    });
    while frame_count == 0 || (asked_for_read && page_read.is_none()) {
        let Some(left) = deadline.checked_duration_since(Instant::now()) else {
            break;
        };
        let Ok(chunk) = chunk_rx.recv_timeout(left) else {
            break;
        };
        output.extend_from_slice(&chunk);
        (frame_count, page_read) = read_output(&output);
        if frame_count > 0 && !asked_for_read {
            let _ = writeln!(stdin, "READ");
            let _ = stdin.flush();
            asked_for_read = true;
        }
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
            frame_count > 0,
            "viewportd exited successfully but produced no pixel frame within thirty seconds. Output length: {}. stderr: {}",
            output.len(),
            String::from_utf8_lossy(&err_bytes)
        );
        let page_read = page_read.unwrap_or_else(|| {
            panic!(
                "viewportd produced no page read within thirty seconds. stderr: {}",
                String::from_utf8_lossy(&err_bytes)
            )
        });
        let items = page_read["items"]
            .as_array()
            .unwrap_or(&Vec::new())
            .iter()
            .filter(|item| item["role"] == "heading" && item["name"] == "Hello host")
            .count();
        assert_eq!(items, 1, "the page read is {page_read}");
    }
}

/// Reads the records in the daemon's output: the number of pixel frames, and
/// the last page read. Bytes that start no record are skipped.
fn read_output(bytes: &[u8]) -> (usize, Option<serde_json::Value>) {
    let mut position = 0;
    let mut frames = 0;
    let mut page_read = None;
    while position + 4 <= bytes.len() {
        let magic = &bytes[position..position + 4];
        let start = position;
        position += 4;
        let length = match magic {
            // A frame: a `u64` generation, `u32` width, height and byte length, then the pixels.
            b"RV8F" => match bytes.get(position + 16..position + 20) {
                Some(length) => {
                    frames += 1;
                    20 + u32::from_le_bytes(length.try_into().expect("four bytes")) as usize
                }
                None => break,
            },
            // Metadata: a `u64` generation, then `u32` lengths and the title and the address.
            b"RV8M" => match bytes.get(position + 8..position + 16) {
                Some(lengths) => {
                    let title = u32::from_le_bytes(lengths[..4].try_into().expect("four bytes"));
                    let url = u32::from_le_bytes(lengths[4..].try_into().expect("four bytes"));
                    16 + title as usize + url as usize
                }
                None => break,
            },
            // A find: `u32` counts of matches and of the active one.
            b"RV8S" => 8,
            // A link or a page read: a `u32` byte length, then the bytes.
            b"RV8L" => match bytes.get(position..position + 4) {
                Some(length) => {
                    4 + u32::from_le_bytes(length.try_into().expect("four bytes")) as usize
                }
                None => break,
            },
            b"RV8J" => match bytes.get(position..position + 4) {
                Some(length) => {
                    let length =
                        u32::from_le_bytes(length.try_into().expect("four bytes")) as usize;
                    if let Some(json) = bytes.get(position + 4..position + 4 + length) {
                        page_read = serde_json::from_slice(json).ok();
                        4 + length
                    } else {
                        break;
                    }
                }
                None => break,
            },
            // A favicon: `u32` lengths of the type and the data, a `u32` generation, then both.
            b"RV8I" => match bytes.get(position..position + 12) {
                Some(lengths) => {
                    let mime = u32::from_le_bytes(lengths[..4].try_into().expect("four bytes"));
                    let data = u32::from_le_bytes(lengths[4..8].try_into().expect("four bytes"));
                    12 + mime as usize + data as usize
                }
                None => break,
            },
            _ => {
                position = start + 1;
                continue;
            }
        };
        position += length;
    }
    (frames, page_read)
}
