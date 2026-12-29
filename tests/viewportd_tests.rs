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

    // A page dialog must not write its message between binary records.
    let page = concat!(
        "data:text/html,<title>RV8%20host</title><body><h1></h1><script>",
        "alert('notice');document.querySelector('h1').textContent='Hello%20host'</script>"
    );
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
        let records = Records::from_output(&output);
        frame_count = records.frames;
        page_read = records.page_read;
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

/// What the daemon has written so far.
#[derive(Debug, Default)]
struct Records {
    frames: usize,
    last_frame: Option<(u64, u32, u32)>,
    corner: Option<[u8; 4]>,
    /// The title of the last page the daemon reported.
    title: Option<String>,
    url: Option<String>,
    hover: Option<String>,
    /// The last page read.
    page_read: Option<serde_json::Value>,
    error_before_read: Option<String>,
    /// The last failure the engine reported.
    error: Option<String>,
}

impl Records {
    fn from_output(bytes: &[u8]) -> Self {
        let mut records = Records::default();
        let mut position = 0;
        while position + 4 <= bytes.len() {
            let magic = &bytes[position..position + 4];
            let start = position;
            position += 4;
            let length = match magic {
                // A frame: a `u64` generation, `u32` width, height and byte length, then the pixels.
                b"RV8F" => match bytes.get(position + 16..position + 20) {
                    Some(length) => {
                        let size =
                            u32::from_le_bytes(length.try_into().expect("four bytes")) as usize;
                        if bytes.len() - position < 20 + size {
                            break;
                        }
                        let header = &bytes[position..position + 16];
                        let generation = u64::from_le_bytes(header[..8].try_into().unwrap());
                        let width = u32::from_le_bytes(header[8..12].try_into().unwrap());
                        let height = u32::from_le_bytes(header[12..].try_into().unwrap());
                        assert_eq!(size, width as usize * height as usize * 4);
                        if let Some((previous, ..)) = records.last_frame {
                            assert!(generation > previous);
                        }
                        records.last_frame = Some((generation, width, height));
                        records.corner =
                            Some(bytes[position + 20..position + 24].try_into().unwrap());
                        records.frames += 1;
                        20 + size
                    }
                    None => break,
                },
                // Metadata: a `u64` generation, then `u32` lengths and the title and the address.
                b"RV8M" => match bytes.get(position + 8..position + 16) {
                    Some(lengths) => {
                        let title = u32::from_le_bytes(lengths[..4].try_into().expect("four bytes"))
                            as usize;
                        let url = u32::from_le_bytes(lengths[4..].try_into().expect("four bytes"))
                            as usize;
                        let Some(fields) = bytes.get(position + 16..position + 16 + title + url)
                        else {
                            break;
                        };
                        let (title_bytes, url_bytes) = fields.split_at(title);
                        records.title = Some(String::from_utf8_lossy(title_bytes).into_owned());
                        records.url = Some(String::from_utf8_lossy(url_bytes).into_owned());
                        16 + title + url
                    }
                    None => break,
                },
                // A find: `u32` counts of matches and of the active one.
                b"RV8S" => 8,
                // A link, a page read or a failure: a `u32` byte length, then the bytes.
                b"RV8L" | b"RV8J" | b"RV8E" => match bytes.get(position..position + 4) {
                    Some(length) => {
                        let length =
                            u32::from_le_bytes(length.try_into().expect("four bytes")) as usize;
                        let Some(text) = bytes.get(position + 4..position + 4 + length) else {
                            break;
                        };
                        if magic == b"RV8L" {
                            records.hover = Some(String::from_utf8_lossy(text).into_owned());
                        } else if magic == b"RV8J" {
                            records.error_before_read = records.error.clone();
                            records.page_read = serde_json::from_slice(text).ok();
                        } else {
                            records.error = Some(String::from_utf8_lossy(text).into_owned());
                        }
                        4 + length
                    }
                    None => break,
                },
                // A favicon: `u32` lengths of the type and the data, a `u32` generation, then both.
                b"RV8I" => match bytes.get(position..position + 12) {
                    Some(lengths) => {
                        let mime = u32::from_le_bytes(lengths[..4].try_into().expect("four bytes"))
                            as usize;
                        let data = u32::from_le_bytes(lengths[4..8].try_into().expect("four bytes"))
                            as usize;
                        12 + mime + data
                    }
                    None => break,
                },
                _ => panic!("unexpected viewport record at byte {start}: {magic:?}"),
            };
            position += length;
        }
        records
    }
}

/// A running `viewportd`, with threads draining its output.
struct Daemon {
    child: std::process::Child,
    stdin: Option<std::process::ChildStdin>,
    chunks: std::sync::mpsc::Receiver<Vec<u8>>,
    /// Everything the daemon wrote, as far as it has been read.
    output: Vec<u8>,
    stderr: std::sync::mpsc::Receiver<Vec<u8>>,
}

impl Daemon {
    /// Starts the daemon with the environment `env` added to its own.
    fn start(env: &[(&str, &str)]) -> Self {
        let mut command = Command::new(env!("CARGO_BIN_EXE_viewportd"));
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (name, value) in env {
            command.env(name, value);
        }
        let mut child = command.spawn().expect("spawn viewportd");
        let stdin = child.stdin.take().expect("open stdin");
        let mut stdout = child.stdout.take().expect("open stdout");
        let mut stderr = child.stderr.take().expect("open stderr");
        let (tx, chunks) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut buffer = [0u8; 8192];
            while let Ok(read) = stdout.read(&mut buffer) {
                if read == 0 || tx.send(buffer[..read].to_vec()).is_err() {
                    break;
                }
            }
        });
        let (err_tx, err_rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut bytes = Vec::new();
            let _ = stderr.read_to_end(&mut bytes);
            let _ = err_tx.send(bytes);
        });
        Self {
            child,
            stdin: Some(stdin),
            chunks,
            output: Vec::new(),
            stderr: err_rx,
        }
    }

    fn send(&mut self, line: &str) {
        if let Some(stdin) = &mut self.stdin {
            let _ = writeln!(stdin, "{line}");
            let _ = stdin.flush();
        }
    }

    /// Reads the daemon's output until `ready` finds what a test waits for,
    /// and returns it. Returns `None` when it did not come within `timeout`.
    fn wait_for<T>(
        &mut self,
        timeout: Duration,
        ready: impl Fn(&Records) -> Option<T>,
    ) -> Option<T> {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(found) = ready(&Records::from_output(&self.output)) {
                return Some(found);
            }
            let Some(left) = deadline.checked_duration_since(Instant::now()) else {
                return None;
            };
            match self
                .chunks
                .recv_timeout(left.min(Duration::from_millis(50)))
            {
                Ok(chunk) => self.output.extend_from_slice(&chunk),
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                    std::thread::sleep(Duration::from_millis(20));
                    if self.child.try_wait().ok().flatten().is_some() {
                        return None;
                    }
                }
            }
        }
    }

    /// Asks the daemon to quit and waits up to twenty seconds for it. A daemon
    /// still running then is stopped, and `None` is returned.
    fn quit(mut self) -> Option<i32> {
        self.send("QUIT");
        let id = self.child.id();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let code = self.child.wait().ok().and_then(|status| status.code());
            let _ = tx.send(code);
        });
        match rx.recv_timeout(Duration::from_secs(20)) {
            Ok(code) => code,
            Err(_) => {
                let _ = Command::new("kill").arg("-9").arg(id.to_string()).status();
                None
            }
        }
    }

    fn stderr_text(&self) -> String {
        String::from_utf8_lossy(
            &self
                .stderr
                .recv_timeout(Duration::from_secs(5))
                .unwrap_or_default(),
        )
        .into_owned()
    }
}

/// A server that accepts connections and never answers them.
fn hanging_server() -> std::net::SocketAddr {
    use std::io::Read;
    let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind the hanging server");
    let address = listener.local_addr().expect("local address");
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else {
                break;
            };
            let mut buffer = [0u8; 1024];
            while let Ok(read) = stream.read(&mut buffer) {
                if read == 0 {
                    break;
                }
            }
        }
    });
    address
}

const GOOD_PAGE: &str =
    "data:text/html,<html><head><title>RV8%20host</title></head><body><h1>Hello%20host</h1></body></html>";

#[test]
fn metadata_follows_location_replace_without_another_host_navigation() {
    use std::io::{BufRead, BufReader};
    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = server.local_addr().unwrap();
    std::thread::spawn(move || {
        for stream in server.incoming() {
            let mut stream = stream.unwrap();
            let mut lines = BufReader::new(&stream).lines();
            let Some(Ok(request)) = lines.next() else {
                continue;
            };
            for line in lines {
                if line.unwrap().is_empty() {
                    break;
                }
            }
            let replaced = request.starts_with("GET /blank ");
            let body = if replaced {
                "<title>destination</title>"
            } else {
                "<title>source</title><script>setTimeout(()=>location.replace('/blank'),300)</script>"
            };
            write!(
                stream,
                "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n{body}"
            )
            .unwrap();
            if replaced {
                break;
            }
        }
    });
    let mut daemon = Daemon::start(&[]);
    daemon.send(&format!("NAV http://{address}/source"));
    let expected = format!("http://{address}/blank");
    let seen = daemon.wait_for(Duration::from_secs(10), |r| {
        (r.title.as_deref() == Some("destination") && r.url.as_deref() == Some(expected.as_str()))
            .then_some(())
    });
    let last = Records::from_output(&daemon.output);
    assert_eq!(daemon.quit(), Some(0));
    assert!(
        seen.is_some(),
        "last metadata: {:?} {:?}",
        last.title,
        last.url
    );
}

#[test]
fn document_draws_before_a_blocked_image_and_can_be_replaced() {
    use std::io::{BufRead, BufReader, Write};
    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = server.local_addr().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for stream in server.incoming() {
            let mut stream = stream.unwrap();
            let mut lines = BufReader::new(&stream).lines();
            let Some(Ok(request)) = lines.next() else {
                continue;
            };
            for line in lines {
                if line.unwrap().is_empty() {
                    break;
                }
            }
            if request.starts_with("GET /slow.png ") {
                let _ = tx.send(stream);
                break;
            }
            stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>preview</title><body style='background:black;color:white'>Text<img src='/slow.png'>").unwrap();
        }
    });
    let mut daemon = Daemon::start(&[("RV8_VIEWPORT_WIDTH", "160"), ("RV8_VIEWPORT_HEIGHT", "97")]);
    daemon.send(&format!("NAV http://{address}/"));
    let _blocked_image = rx
        .recv_timeout(Duration::from_secs(10))
        .expect("image requested");
    let before = daemon
        .wait_for(Duration::from_secs(5), |r| {
            (r.title.as_deref() == Some("preview") && r.corner == Some([0, 0, 0, 255]))
                .then_some(r.frames)
        })
        .expect("expected the black document while its image was pending");
    daemon.send(&format!("NAV {GOOD_PAGE}"));
    let replaced = daemon.wait_for(Duration::from_secs(10), |r| {
        (r.frames > before && r.title.as_deref() == Some("RV8 host") && r.corner == Some([255; 4]))
            .then_some(())
    });
    assert_eq!(daemon.quit(), Some(0));
    assert!(replaced.is_some());
}

#[test]
fn page_jobs_wake_an_idle_viewport_in_order() {
    let mut daemon = Daemon::start(&[("RV8_VIEWPORT_WIDTH", "160"), ("RV8_VIEWPORT_HEIGHT", "97")]);
    daemon.send(concat!(
        "NAV data:text/html,<title>start</title><body><script>",
        "setTimeout(()=>{document.title+='-timer'},300);",
        "Promise.resolve().then(()=>{document.title+='-promise'});",
        "document.title='sync'</script>"
    ));
    let result = wait_for_title(&mut daemon, "sync-promise-timer");
    assert_eq!(daemon.quit(), Some(0));
    result.unwrap();
}

#[test]
fn host_title_tracks_edits_and_removal_of_a_script_created_title() {
    let mut daemon = Daemon::start(&[]);
    daemon.send(concat!(
        "NAV data:text/html,<!doctype html><title>Original</title><body><script>",
        "const title=document.createElement('title');title.text='Inserted';",
        "addEventListener('click',()=>{",
        "if(!title.isConnected)document.head.prepend(title);",
        "else if(title.text==='Inserted')title.firstChild.data='Edited';",
        "else title.remove()})</script>"
    ));
    wait_for_title(&mut daemon, "Original").unwrap();
    for title in ["Inserted", "Edited", "Original"] {
        daemon.send("CLICK 30 30");
        wait_for_title(&mut daemon, title).unwrap();
    }
    assert_eq!(daemon.quit(), Some(0));
}

#[test]
fn slow_page_read_releases_only_the_latest_resize() {
    use rv8::servo_embed::viewport::ServoViewport;

    let (tx, rx) = std::sync::mpsc::channel();
    let viewport = ServoViewport::open_with_updates(160, 97, move || {
        let _ = tx.send(());
    })
    .unwrap();
    viewport.navigate(concat!(
        "data:text/html,<title>ready</title><style>html{background:red}",
        "@media(min-height:160px){html{background:lime}}",
        "body{margin:0;height:100vh}</style><body role=main>"
    ));
    assert_eq!(viewport.read_page().unwrap().title, "ready");
    let deadline = Instant::now() + Duration::from_secs(10);
    let wait = || {
        rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .unwrap()
    };
    // Leave a real frame queued when the page-read writer takes the slot.
    while viewport.snapshot().pixels.is_none() {
        wait();
    }
    viewport.write_non_frame(|| {
        // FIFO reads fence the renderer without relying on pipe capacity or sleeps.
        for (w, h) in [(120, 100), (97, 160)] {
            viewport.resize(w, h);
            let page = viewport.read_page().unwrap();
            assert_eq!((page.width, page.height), (w, h));
            let body = &page.items[0];
            assert_eq!((body.width, body.height), (w as f64, h as f64));
            assert_eq!(viewport.take_events(), Vec::<String>::new());
            assert!(
                viewport.snapshot().pixels.is_none(),
                "busy writer got pixels"
            );
        }
    });
    loop {
        let frame = viewport.take_for_write();
        if let Some(pixels) = frame.pixels {
            viewport.frame_written();
            assert_eq!((frame.width, frame.height), (97, 160));
            assert_eq!(pixels.len(), 97 * 160 * 4);
            assert!(pixels.chunks_exact(4).all(|p| p == [0, 255, 0, 255]));
            break;
        }
        wait();
    }
}

#[test]
fn idle_viewport_wakes_for_resize_and_publishes_matching_pixels() {
    let mut daemon = Daemon::start(&[("RV8_VIEWPORT_WIDTH", "120"), ("RV8_VIEWPORT_HEIGHT", "90")]);
    daemon.send("SIZE 160 97");
    daemon.send(concat!(
        "NAV data:text/html,<title>resize</title><style>",
        "html{background:black}@media(min-height:160px){html{background:rgb(42,42,42)}}</style>"
    ));
    daemon
        .wait_for(Duration::from_secs(10), |r| {
            (r.title.as_deref() == Some("resize")
                && r.corner == Some([0, 0, 0, 255])
                && matches!(r.last_frame, Some((_, 160, 97))))
            .then_some(())
        })
        .expect("first frame should use the size requested before navigation");
    // Transposing keeps the byte count unchanged but requires a taller framebuffer.
    daemon.send("SIZE 97 160");
    let resized = daemon.wait_for(Duration::from_secs(10), |r| {
        r.last_frame.filter(|&(_, w, h)| (w, h) == (97, 160))
    });
    assert!(resized.is_some(), "{}", daemon.stderr_text());
    assert_eq!(
        Records::from_output(&daemon.output).corner,
        Some([42, 42, 42, 255])
    );
    // Let any resize-related layout and font changes finish before checking idle.
    daemon.wait_for(Duration::from_millis(500), |_| None::<()>);
    let settled = Records::from_output(&daemon.output).frames;
    let extra = daemon.wait_for(Duration::from_millis(650), |r| {
        (r.frames > settled).then_some(())
    });
    assert_eq!(daemon.quit(), Some(0));
    assert!(extra.is_none(), "static content produced more frames");
}

#[test]
fn a_scroll_during_parsing_reaches_the_first_frame() {
    let mut daemon = Daemon::start(&[
        ("RV8_VIEWPORT_WIDTH", "320"),
        ("RV8_VIEWPORT_HEIGHT", "240"),
    ]);
    daemon.send(concat!(
        "NAV data:text/html,<!doctype html><style>body{margin:0}</style>",
        "<div id=s style='overflow:auto;height:100px'>",
        "<div style='height:200px;background:red'></div>",
        "<div style='height:100px;background:lime'></div></div>",
        "<script>const el=document.getElementById('s');el.scrollTo(0,200);",
        "addEventListener('click',()=>el.scrollTo(0,0))</script>"
    ));
    let timeout = Duration::from_secs(10);
    let first = daemon.wait_for(timeout, |r| r.corner);
    daemon.send("CLICK 30 30");
    let next = daemon.wait_for(timeout, |r| {
        r.corner.filter(|&pixel| pixel != [0, 255, 0, 255])
    });
    assert_eq!(daemon.quit(), Some(0));
    assert_eq!(first, Some([0, 255, 0, 255]), "expected the scrolled panel");
    assert_eq!(next, Some([0, 0, 255, 255]), "expected the top panel");
}

#[test]
fn resize_during_animation_restyles_a_sibling() {
    let mut daemon = Daemon::start(&[
        ("RV8_VIEWPORT_WIDTH", "161"),
        ("RV8_VIEWPORT_HEIGHT", "101"),
    ]);
    daemon.send(concat!(
        "NAV data:text/html,<style>body{margin:0}div{width:13px;height:11px}",
        "div:first-child{background:black}@media(min-width:170px){div:first-child{background:gray}}",
        "div+div{position:fixed;right:0;top:0}</style><body><div></div><div></div><script>",
        "let i=0;function tick(){document.querySelector('div+div').style.background=",
        "(++i&1)?'red':'blue';requestAnimationFrame(tick)}tick()</script>"
    ));
    let timeout = Duration::from_secs(10);
    daemon
        .wait_for(timeout, |r| {
            (r.frames >= 5 && r.corner == Some([0, 0, 0, 255])).then_some(())
        })
        .expect("animation did not start");
    daemon.send("SIZE 177 113");
    let mut frames = 0;
    for _ in 0..2 {
        let (count, corner, error) = daemon
            .wait_for(timeout, |r| {
                (r.error.is_some()
                    || (r.frames >= frames && matches!(r.last_frame, Some((_, 177, 113)))))
                .then_some((r.frames, r.corner, r.error.clone()))
            })
            .expect("no resize frame");
        assert_eq!(error, None);
        assert_eq!(corner, Some([128, 128, 128, 255]));
        frames = count + 5;
    }
    assert_eq!(daemon.quit(), Some(0));
}

/// Waits until the daemon has drawn `title`, and returns when it has not.
fn wait_for_title(daemon: &mut Daemon, title: &str) -> Result<(), String> {
    let found = daemon.wait_for(Duration::from_secs(20), |records| {
        (records.title.as_deref() == Some(title) && records.frames > 0).then_some(())
    });
    found.ok_or_else(|| {
        format!(
            "the daemon did not draw {title:?}. Its records are {:?}",
            Records::from_output(&daemon.output)
        )
    })
}

#[test]
fn page_read_clips_controls_again_after_nested_scroll() {
    let mut daemon = Daemon::start(&[]);
    daemon.send(concat!(
        "NAV data:text/html,<!doctype html><title>ready</title><style>html{transform-origin:0 0}body{margin:0}",
        "button{display:block;width:100px;height:40px;margin:0 0 16px}</style>",
        "<div style='height:80px;overflow:hidden;border:4px solid'>",
        "<div style='height:96px;overflow:auto'><div style='height:72px'></div>",
        "<button onclick=\"this.parentNode.scrollTop=64;document.title='scrolled'\">A</button>",
        "<button onclick=\"document.documentElement.style.transform='scale(1.5)';",
        "document.title='scaled'\">B</button><button>C</button></div></div>"
    ));
    wait_for_title(&mut daemon, "ready").unwrap();
    for (title, count, name, y, height) in [
        ("ready", 1, "A", 76.0, 8.0),
        ("scrolled", 2, "B", 68.0, 16.0),
    ] {
        daemon.send("READ");
        let read = daemon
            .wait_for(Duration::from_secs(10), |r| {
                r.page_read.clone().filter(|page| page["title"] == title)
            })
            .expect("read after the last click");
        let items = read["items"].as_array().unwrap();
        assert_eq!(items.len(), count);
        let item = items.last().unwrap();
        assert_eq!(item["name"], name);
        assert_eq!(item["y"], y);
        assert_eq!(item["height"], height);
        daemon.send(&format!("CLICK 54 {}", y + height / 2.0));
    }
    // A transformed root invalidates the client-size clip. Keep B's full box.
    daemon.send("READ");
    let scaled = daemon
        .wait_for(Duration::from_secs(10), |r| {
            r.page_read.clone().filter(|page| page["title"] == "scaled")
        })
        .expect("second click scaled the page");
    assert_eq!(scaled["items"][1]["name"], "B");
    assert_eq!(scaled["items"][1]["height"], 60.0);
    assert_eq!(daemon.quit(), Some(0));
}

#[test]
fn page_read_keeps_complete_characters_at_the_label_limit() {
    let mut daemon = Daemon::start(&[]);
    daemon.send(concat!(
        "NAV data:text/html,<title>labels</title><h1></h1><h1></h1><h1></h1><script>",
        "const h=document.querySelectorAll('h1'),rocket=String.fromCodePoint(0x1f680);",
        "h[0].textContent='a'.repeat(198)+rocket+'x';",
        "h[1].textContent='b'.repeat(199)+rocket+'x';",
        "h[2].textContent='c'+String.fromCharCode(0xd800)+'d'</script>"
    ));
    wait_for_title(&mut daemon, "labels").expect("headings drawn");
    daemon.send("READ");
    let result = daemon.wait_for(Duration::from_secs(10), |records| {
        records
            .page_read
            .clone()
            .map(Ok)
            .or_else(|| records.error.clone().map(Err))
    });
    assert_eq!(daemon.quit(), Some(0));
    let read = result
        .expect("page read completed")
        .expect("valid page read");
    assert_eq!(read["items"][0]["name"], format!("{}🚀", "a".repeat(198)));
    assert_eq!(read["items"][1]["name"], "b".repeat(199));
    assert_eq!(read["items"][2]["name"], "c\u{fffd}d");
}

#[test]
fn slow_click_reports_uncertainty_before_a_queued_read_and_quit() {
    let mut daemon = Daemon::start(&[]);
    daemon.send(concat!(
        "NAV data:text/html,<title>ready</title><button style='width:100px;height:60px'>click</button>",
        "<script>document.querySelector('button').onclick=()=>{",
        "const end=Date.now()+3800;while(Date.now()<end){}document.title='handled'}</script>"
    ));
    wait_for_title(&mut daemon, "ready").expect("button drawn");
    daemon.send("CLICK 30 25\nREAD\nQUIT");
    let (read, error) = daemon
        .wait_for(Duration::from_secs(12), |records| {
            Some((
                records.page_read.clone()?,
                records.error_before_read.clone(),
            ))
        })
        .expect("the queued read completed");
    assert_eq!(daemon.quit(), Some(0));
    assert_eq!(read["title"], "handled");
    let error = error.expect("the click timeout must reach the host before the read");
    assert!(
        error.contains("click") && error.contains("uncertain"),
        "{error}"
    );
}

#[test]
fn trusted_clicks_follow_the_top_modal_until_it_closes() {
    let mut daemon = Daemon::start(&[
        ("RV8_VIEWPORT_WIDTH", "480"),
        ("RV8_VIEWPORT_HEIGHT", "240"),
    ]);
    daemon.send(concat!(
        "NAV data:text/html,<!doctype html><title>ready</title><style>",
        "body,dialog{margin:0;padding:0;border:0}button{display:block;width:100px;height:40px}",
        "dialog{position:fixed;inset:0 auto auto 300px}dialog[id=outer]{left:150px}</style>",
        "<button id=background>Background</button><button id=modal>Modal</button><button id=plain>Plain</button>",
        "<dialog id=early><button id=back>Back</button></dialog>",
        "<dialog id=outer><button id=probe>Probe</button><button id=nest>Nest</button>",
        "<button id=sibling>Sibling</button><button id=done>Done</button>",
        "<dialog id=inner><button id=closeInner>Close</button></dialog></dialog>",
        "<script>const get=id=>document.getElementById(id);",
        "document.addEventListener('click',e=>{if(e.target.tagName!=='BUTTON')return;",
        "document.title+=' '+(e.isTrusted?e.target.id:'untrusted');switch(e.target.id){",
        "case 'modal':get('outer').showModal();break;case 'plain':get('outer').show();break;",
        "case 'nest':get('inner').showModal();break;case 'closeInner':get('inner').close();break;",
        "case 'sibling':get('early').showModal();break;case 'back':get('early').close();break;",
        "case 'done':get('outer').close()}})</script>"
    ));
    wait_for_title(&mut daemon, "ready").unwrap();
    // Reuse the same physical targets while blocked and after each close.
    for command in [
        "CLICK 50 60",   // modal
        "CLICK 50 20",   // blocked background
        "CLICK 200 60",  // nested modal
        "CLICK 200 20",  // blocked outer
        "CLICK 50 20",   // blocked background
        "CLICK 350 20",  // close inner
        "CLICK 200 20",  // outer restored
        "CLICK 200 100", // open sibling earlier in DOM order
        "CLICK 200 20",  // blocked outer
        "CLICK 350 20",  // close sibling
        "CLICK 200 140", // close outer
        "CLICK 50 20",   // background restored
        "CLICK 50 100",  // nonmodal show()
        "CLICK 50 20",   // background still active
        "CLICK 200 140", // close nonmodal
    ] {
        daemon.send(command);
    }
    daemon.send("READ");
    let page = daemon
        .wait_for(Duration::from_secs(10), |r| r.page_read.clone())
        .expect("read after dialog clicks");
    assert_eq!(daemon.quit(), Some(0));
    assert_eq!(
        page["title"],
        "ready modal nest closeInner probe sibling back done background plain background done"
    );
    assert_eq!(page["items"].as_array().unwrap().len(), 3);
}

#[test]
fn hover_reports_anchor_and_area_urls_even_when_clicks_are_canceled() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("hover.html");
    std::fs::write(&path, r#"<!doctype html><title>ready</title>
        <style>body{margin:0}a,img{display:block;width:240px;height:100px}</style>
        <a href='anchor.html'><span>Anchor</span></a>
        <img usemap='#places' src='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC'>
        <map name=places>
          <area shape=rect coords='0,0,79,80' href='area.html'>
          <area shape=rect coords='80,0,159,80'>
        </map>
        <script>document.addEventListener('click', e => e.preventDefault())</script>"#).unwrap();
    let url = url::Url::from_file_path(path).unwrap();
    let mut daemon = Daemon::start(&[]);
    daemon.send(&format!("NAV {url}"));
    wait_for_title(&mut daemon, "ready").unwrap();
    for (x, y, link) in [
        (12, 10, "anchor.html"),
        (30, 130, "area.html"),
        (110, 130, ""),
        (30, 130, "area.html"),
        (210, 130, ""),
    ] {
        let expected = if link.is_empty() {
            String::new()
        } else {
            url.join(link).unwrap().to_string()
        };
        daemon.send(&format!("CLICK {x} {y}"));
        daemon
            .wait_for(Duration::from_secs(5), |r| {
                (r.hover.as_deref() == Some(expected.as_str())).then_some(())
            })
            .unwrap_or_else(|| panic!("missing RV8L {expected:?} at {x},{y}"));
    }
    assert_eq!(daemon.quit(), Some(0));
}

#[test]
fn image_map_clicks_select_the_matching_link_before_the_default() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("map.html");
    std::fs::write(&path, r#"<!doctype html><title>ready</title><style>body{margin:0}</style>
        <img width=240 height=100 usemap='#places' src='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC'>
        <map name=places>
          <area shape=circle coords='110,80,12' href='#circle'>
          <area shape=circle coords='1' href='#malformed'>
          <area shape=polygon coords='0,0,80,0,0,80' href='#triangle'>
          <area coords='90,0,130,60' href='#implicit'>
          <area shape=default href='#fallback'>
          <area shape=rect coords='150,0,210,60' href='#rectangle'>
        </map>
        <script>
          document.addEventListener('click', e => {
            document.title = e.target.localName + e.target.getAttribute('href');
          });
        </script>"#).unwrap();
    let url = url::Url::from_file_path(path).unwrap();
    let mut daemon = Daemon::start(&[]);
    daemon.send(&format!("NAV {url}"));
    wait_for_title(&mut daemon, "ready").unwrap();
    for (x, y, fragment) in [
        (110, 80, "circle"),
        (15, 15, "triangle"),
        (110, 30, "implicit"),
        (180, 30, "rectangle"),
        (65, 65, "fallback"),
    ] {
        daemon.send(&format!("CLICK {x} {y}"));
        let target = format!("area#{fragment}");
        let selected = daemon.wait_for(Duration::from_secs(5), |r| {
            (r.title.as_deref() == Some(target.as_str())
                && r.url.as_deref()?.split_once('#')?.1 == fragment)
                .then_some(())
        });
        assert!(
            selected.is_some(),
            "click at {x},{y} did not select #{fragment}"
        );
    }
    assert_eq!(daemon.quit(), Some(0));
}

#[test]
fn a_read_queued_after_a_link_click_never_returns_the_outgoing_page() {
    use std::io::{BufRead, BufReader};

    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = server.local_addr().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let (stream, _) = server.accept().unwrap();
        let mut lines = BufReader::new(&stream).lines();
        assert!(lines.next().unwrap().unwrap().starts_with("GET /next "));
        for line in lines {
            if line.unwrap().is_empty() {
                break;
            }
        }
        let _ = tx.send(stream);
    });

    let mut daemon = Daemon::start(&[]);
    daemon.send(&format!(
        "NAV data:text/html,<title>start</title><a style='display:block;height:60px' href='http://{address}/next'>Next</a>"
    ));
    wait_for_title(&mut daemon, "start").expect("link drawn");
    daemon.send("CLICK 30 25\nREAD");
    let mut held = rx
        .recv_timeout(Duration::from_secs(10))
        .expect("link followed");
    let reply = daemon.wait_for(Duration::from_secs(5), |records| {
        (records.error.is_some() || records.page_read.is_some())
            .then(|| (records.error.clone(), records.page_read.clone()))
    });
    held.write_all(
        concat!(
            "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n",
            "<!doctype html><title>loading</title><body onload=\"document.title='finished'\">Next page"
        )
        .as_bytes(),
    )
    .unwrap();
    drop(held);
    wait_for_title(&mut daemon, "finished").expect("destination loaded");
    daemon.send("READ");
    let read = daemon.wait_for(Duration::from_secs(5), |records| {
        records
            .page_read
            .clone()
            .filter(|page| page["title"] == "finished")
    });
    assert_eq!(daemon.quit(), Some(0));
    assert_eq!(
        reply,
        Some((Some("page read: a load is pending".into()), None))
    );
    assert!(read.is_some(), "a second read must reach the destination");
}

/// A load that never finishes is reported to the host within the limit, the
/// daemon keeps answering meanwhile, and it loads another page afterwards.
#[test]
fn viewportd_reports_a_hung_load_and_recovers() {
    let server = hanging_server();
    // One second is the limit for a load in this daemon.
    let mut daemon = Daemon::start(&[("RV8_LOAD_TIMEOUT_SECS", "1")]);
    daemon.send(&format!("NAV http://{server}/"));
    let started = Instant::now();
    // Another command is answered while the load is pending.
    std::thread::sleep(Duration::from_millis(200));
    daemon.send("SIZE 320 240");
    let error = daemon.wait_for(Duration::from_secs(10), |records| {
        records.error.as_ref().and_then(|error| {
            error
                .contains(&format!(
                    "navigate http://{server}/: load did not finish within 1 seconds"
                ))
                .then_some(error.clone())
        })
    });
    let elapsed = started.elapsed();
    assert!(
        error.is_some(),
        "no failure for the hung load within ten seconds. Records: {:?}. stderr: {}",
        Records::from_output(&daemon.output),
        daemon.stderr_text()
    );
    assert!(
        elapsed < Duration::from_secs(5),
        "the failure came after {elapsed:?}"
    );
    assert!(
        daemon.child.try_wait().expect("wait").is_none(),
        "the daemon exited during a hung load"
    );

    daemon.send(&format!("NAV {GOOD_PAGE}"));
    wait_for_title(&mut daemon, "RV8 host").expect("the page after the hung load");
    daemon.send("READ");
    let read = daemon
        .wait_for(Duration::from_secs(10), |records| records.page_read.clone())
        .expect("a page read after the hung load");
    assert_eq!(read["title"], "RV8 host", "{read}");
    daemon.send("QUIT");
    let code = daemon.child.wait().expect("wait for the daemon");
    assert!(code.success(), "the daemon exited with {code}");
}

/// A crashed engine ends only the daemon. The host sees it exit and starts a
/// new one that draws a page.
#[test]
fn viewportd_crash_leaves_the_host_running() {
    let mut daemon = Daemon::start(&[]);
    daemon.send(&format!("NAV {GOOD_PAGE}"));
    wait_for_title(&mut daemon, "RV8 host").expect("the page before the crash");
    daemon.send("CRASH");
    let code = daemon.child.wait().expect("wait for the crashed daemon");
    // A page that crashes a Servo thread ends the process with exit code 1.
    assert_eq!(
        code.code(),
        Some(1),
        "the crashed daemon exited with {code}"
    );

    let mut fresh = Daemon::start(&[]);
    fresh.send(&format!("NAV {GOOD_PAGE}"));
    wait_for_title(&mut fresh, "RV8 host").expect("the page in the new daemon");
    fresh.send("QUIT");
    let code = fresh.child.wait().expect("wait for the new daemon");
    assert!(code.success(), "the new daemon exited with {code}");
}

/// A page whose script never ends is reported as a load that did not finish.
/// The daemon keeps answering and still quits when asked, so the host can
/// replace it with a new one. A later navigation in the same daemon does not
/// complete, because the thread that runs the page cannot be stopped.
#[test]
fn viewportd_reports_a_page_stuck_in_script() {
    let stuck = "data:text/html,<html><head><title>Stuck</title></head><body><script>while(true){}</script></body></html>";
    // One second is the limit for a load in this daemon.
    let mut daemon = Daemon::start(&[("RV8_LOAD_TIMEOUT_SECS", "1")]);
    daemon.send(&format!("NAV {stuck}"));
    let started = Instant::now();
    let error = daemon.wait_for(Duration::from_secs(15), |records| {
        records.error.as_ref().and_then(|error| {
            (error.contains("load did not finish within 1 seconds")).then_some(error.clone())
        })
    });
    assert!(
        error.is_some(),
        "no failure for the page stuck in script within fifteen seconds. Records: {:?}. stderr: {}",
        Records::from_output(&daemon.output),
        daemon.stderr_text()
    );
    assert!(
        started.elapsed() < Duration::from_secs(5),
        "the failure came after {:?}",
        started.elapsed()
    );

    // The daemon answers at once that the page did not load, instead of
    // running a script on a page that cannot answer.
    daemon.send("READ");
    let read_error = daemon.wait_for(Duration::from_secs(3), |records| {
        records.error.as_ref().and_then(|error| {
            (error.contains("page read: the last load did not finish")).then_some(())
        })
    });
    assert!(
        read_error.is_some(),
        "a page read on a page stuck in script was not refused at once. Records: {:?}",
        Records::from_output(&daemon.output)
    );

    let code = daemon.quit();
    assert_eq!(
        code,
        Some(0),
        "the daemon did not quit while a page was stuck"
    );

    let mut fresh = Daemon::start(&[]);
    fresh.send(&format!("NAV {GOOD_PAGE}"));
    wait_for_title(&mut fresh, "RV8 host").expect("the page in the new daemon");
    let code = fresh.quit();
    assert_eq!(code, Some(0));
}
