//! RV8 viewport daemon: Servo render thread, length-prefixed RGBA + metadata frames on stdout.

use std::io::{self, BufRead, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::thread;

use rv8::servo_embed::viewport::ServoViewport;

const FRAME_MAGIC: &[u8; 4] = b"RV8F";
const META_MAGIC: &[u8; 4] = b"RV8M";
const FAVI_MAGIC: &[u8; 4] = b"RV8I";
const FIND_MAGIC: &[u8; 4] = b"RV8S";
const LINK_MAGIC: &[u8; 4] = b"RV8L";
/// A page read, as UTF-8 JSON: `RV8J`, a `u32` byte length and the bytes.
const READ_MAGIC: &[u8; 4] = b"RV8J";
/// A failure in the engine, as UTF-8 text: `RV8E`, a `u32` byte length and the bytes.
const ERROR_MAGIC: &[u8; 4] = b"RV8E";

enum Cmd {
    Updated,
    Navigate(String),
    Resize {
        width: u32,
        height: u32,
    },
    Scroll {
        delta_x: f32,
        delta_y: f32,
    },
    FindInPage {
        query: String,
        forward: bool,
    },
    FindStop,
    Click {
        x: f32,
        y: f32,
    },
    Read,
    /// Ends the daemon the way a crashed page does.
    Crash,
    Quit,
}

fn write_frame(
    out: &mut impl Write,
    generation: u64,
    width: u32,
    height: u32,
    pixels: &[u8],
) -> io::Result<()> {
    out.write_all(FRAME_MAGIC)?;
    out.write_all(&generation.to_le_bytes())?;
    out.write_all(&width.to_le_bytes())?;
    out.write_all(&height.to_le_bytes())?;
    let len = pixels.len() as u32;
    out.write_all(&len.to_le_bytes())?;
    out.write_all(pixels)?;
    out.flush()
}

fn write_meta(out: &mut impl Write, generation: u64, title: &str, url: &str) -> io::Result<()> {
    let title_bytes = title.as_bytes();
    let url_bytes = url.as_bytes();
    out.write_all(META_MAGIC)?;
    out.write_all(&generation.to_le_bytes())?;
    out.write_all(&(title_bytes.len() as u32).to_le_bytes())?;
    out.write_all(&(url_bytes.len() as u32).to_le_bytes())?;
    out.write_all(title_bytes)?;
    out.write_all(url_bytes)?;
    out.flush()
}

fn write_favicon(out: &mut impl Write, mime: &str, data: &[u8], generation: u32) -> io::Result<()> {
    let mime_bytes = mime.as_bytes();
    out.write_all(FAVI_MAGIC)?;
    out.write_all(&(mime_bytes.len() as u32).to_le_bytes())?;
    out.write_all(&(data.len() as u32).to_le_bytes())?;
    out.write_all(&generation.to_le_bytes())?;
    out.write_all(mime_bytes)?;
    out.write_all(data)?;
    out.flush()
}

fn write_find(out: &mut impl Write, matches: u32, active: u32) -> io::Result<()> {
    out.write_all(FIND_MAGIC)?;
    out.write_all(&matches.to_le_bytes())?;
    out.write_all(&active.to_le_bytes())?;
    out.flush()
}

fn write_error(out: &mut impl Write, text: &str) -> io::Result<()> {
    let bytes = text.as_bytes();
    out.write_all(ERROR_MAGIC)?;
    out.write_all(&(bytes.len() as u32).to_le_bytes())?;
    out.write_all(bytes)?;
    out.flush()
}

fn write_page_read(out: &mut impl Write, bytes: &[u8]) -> io::Result<()> {
    out.write_all(READ_MAGIC)?;
    out.write_all(&(bytes.len() as u32).to_le_bytes())?;
    out.write_all(bytes)?;
    out.flush()
}

fn write_link(out: &mut impl Write, url: &str) -> io::Result<()> {
    let bytes = url.as_bytes();
    out.write_all(LINK_MAGIC)?;
    out.write_all(&(bytes.len() as u32).to_le_bytes())?;
    out.write_all(bytes)?;
    out.flush()
}

fn binary_stdout() -> Box<dyn Write> {
    // Stdout is line buffered: even a full framebuffer is searched for newlines.
    // Duplicate the handle, never take ownership of the process's stdout.
    #[cfg(unix)]
    let handle = std::os::fd::AsFd::as_fd(&io::stdout()).try_clone_to_owned();
    #[cfg(windows)]
    let handle = std::os::windows::io::AsHandle::as_handle(&io::stdout()).try_clone_to_owned();
    #[cfg(any(unix, windows))]
    if let Ok(handle) = handle {
        return Box::new(io::BufWriter::new(std::fs::File::from(handle)));
    }
    Box::new(io::stdout())
}

fn main() {
    rv8::js::soliloquy::ensure_soliloquy_v8_selected();

    let width = std::env::var("RV8_VIEWPORT_WIDTH")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(1280);
    let height = std::env::var("RV8_VIEWPORT_HEIGHT")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(800);

    let (cmd_tx, cmd_rx) = mpsc::channel::<Cmd>();
    let notify = cmd_tx.clone();
    let queued = Arc::new(AtomicBool::new(false));
    let pending = queued.clone();
    let viewport = match ServoViewport::open_with_updates(width, height, move || {
        if !pending.swap(true, Ordering::AcqRel) {
            let _ = notify.send(Cmd::Updated);
        }
    }) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("viewportd: init failed: {e}");
            std::process::exit(1);
        }
    };

    thread::spawn(move || {
        let stdin = io::stdin();
        for line in stdin.lock().lines().map_while(Result::ok) {
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            if line == "CRASH" {
                let _ = cmd_tx.send(Cmd::Crash);
                continue;
            }
            if line == "READ" {
                let _ = cmd_tx.send(Cmd::Read);
                continue;
            }
            if line == "QUIT" {
                break;
            }
            if let Some(url) = line.strip_prefix("NAV ") {
                let _ = cmd_tx.send(Cmd::Navigate(url.to_string()));
                continue;
            }
            if let Some(rest) = line.strip_prefix("SIZE ") {
                let mut parts = rest.split_whitespace();
                if let (Some(w), Some(h)) = (parts.next(), parts.next()) {
                    if let (Ok(w), Ok(h)) = (w.parse::<u32>(), h.parse::<u32>()) {
                        let _ = cmd_tx.send(Cmd::Resize {
                            width: w,
                            height: h,
                        });
                    }
                }
                continue;
            }
            if let Some(rest) = line.strip_prefix("SCROLL ") {
                let mut parts = rest.split_whitespace();
                if let (Some(dx), Some(dy)) = (parts.next(), parts.next()) {
                    if let (Ok(dx), Ok(dy)) = (dx.parse::<f32>(), dy.parse::<f32>()) {
                        let _ = cmd_tx.send(Cmd::Scroll {
                            delta_x: dx,
                            delta_y: dy,
                        });
                    }
                }
                continue;
            }
            if let Some(rest) = line.strip_prefix("FIND ") {
                let mut parts = rest.splitn(2, ' ');
                if let (Some(query), Some(dir_str)) = (parts.next(), parts.next()) {
                    let forward = dir_str.trim() == "FWD";
                    let _ = cmd_tx.send(Cmd::FindInPage {
                        query: query.to_string(),
                        forward,
                    });
                }
                continue;
            }
            if line == "FINDSTOP" {
                let _ = cmd_tx.send(Cmd::FindStop);
                continue;
            }
            if let Some(rest) = line.strip_prefix("CLICK ") {
                let mut parts = rest.split_whitespace();
                if let (Some(x), Some(y)) = (parts.next(), parts.next()) {
                    if let (Ok(x), Ok(y)) = (x.parse::<f32>(), y.parse::<f32>()) {
                        let _ = cmd_tx.send(Cmd::Click { x, y });
                    }
                }
            }
        }
        let _ = cmd_tx.send(Cmd::Quit);
    });

    let mut last_title = String::new();
    let mut last_url = String::new();
    let mut last_favicon = None;
    let mut last_find_matches: u32 = u32::MAX;
    let mut last_find_active: u32 = u32::MAX;
    let mut last_link_url = String::new();

    let mut out = binary_stdout();
    let mut json = Vec::new();
    let write_events = |out: &mut _| {
        for event in viewport.take_events() {
            let _ = write_error(out, &event);
        }
    };

    for cmd in cmd_rx {
        match cmd {
            Cmd::Quit => return,
            // A page that crashes a Servo thread ends this process with exit code 1.
            Cmd::Crash => std::process::exit(1),
            Cmd::Navigate(url) => viewport.navigate(&url),
            Cmd::Resize { width, height } => viewport.resize(width, height),
            Cmd::Scroll { delta_x, delta_y } => viewport.scroll_by(delta_x, delta_y),
            Cmd::FindInPage { query, forward } => viewport.find_in_page(&query, forward),
            Cmd::FindStop => viewport.find_stop(),
            Cmd::Click { x, y } => viewport.click_at(x, y),
            Cmd::Read => {
                let result = viewport.read_page();
                // Earlier commands can report errors while this read blocks the Updated handler.
                write_events(&mut out);
                match result.and_then(|read| {
                    // Match serde_json's initial allocation on the first read.
                    json.reserve(128);
                    serde_json::to_writer(&mut json, &read)
                        .map_err(|error| format!("cannot encode a page read: {error}"))
                }) {
                    Ok(()) => {
                        let result = viewport.write_non_frame(|| write_page_read(&mut out, &json));
                        if let Err(error) = result {
                            eprintln!("[rv8] viewportd: cannot write a page read: {error}");
                        }
                    }
                    Err(error) => {
                        let _ = write_error(&mut out, &format!("page read: {error}"));
                    }
                }
                // Bound retained capacity, not the size of a page read.
                if json.capacity() > 64 * 1024 {
                    json = Vec::new();
                } else {
                    json.clear();
                }
            }
            Cmd::Updated => {
                queued.store(false, Ordering::Release);
                let snap = viewport.take_for_write();
                if snap.title != last_title || snap.url != last_url {
                    last_title = snap.title.clone();
                    last_url = snap.url.clone();
                    let _ = write_meta(&mut out, snap.frame_generation, &snap.title, &snap.url);
                }
                if let Some(px) = snap.pixels {
                    let _ = write_frame(
                        &mut out,
                        snap.frame_generation,
                        snap.width,
                        snap.height,
                        &px,
                    );
                    viewport.frame_written_with_buffer(px);
                }
                if snap.favicon != last_favicon {
                    if let Some(ref favicon_data) = snap.favicon {
                        let mime = snap.favicon_mime.as_deref().unwrap_or("image/x-icon");
                        let gen32 = (snap.frame_generation & 0xFFFF_FFFF) as u32;
                        let _ = write_favicon(&mut out, mime, favicon_data, gen32);
                    }
                    last_favicon = snap.favicon;
                }
                write_events(&mut out);
                if snap.find_matches != last_find_matches || snap.find_active != last_find_active {
                    last_find_matches = snap.find_matches;
                    last_find_active = snap.find_active;
                    let _ = write_find(&mut out, snap.find_matches, snap.find_active);
                }
                if let Some(ref link_url) = snap.link_hover_url {
                    if *link_url != last_link_url {
                        last_link_url = link_url.clone();
                        let _ = write_link(&mut out, link_url);
                    }
                } else if !last_link_url.is_empty() {
                    last_link_url.clear();
                    let _ = write_link(&mut out, "");
                }
            }
        }
    }
}
