//! Host viewport: dedicated OS thread running Servo (no Tokio on the GL thread).

use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex, Weak};
use std::thread;
use std::time::{Duration, Instant};

use super::page_read::PageRead;
use super::servo_renderer::ServoRenderer;

#[derive(Clone, Debug, Default)]
pub struct ViewportSnapshot {
    pub url: String,
    pub title: String,
    pub width: u32,
    pub height: u32,
    pub loading: bool,
    pub pixels: Option<Vec<u8>>,
    pub frame_generation: u64,
    pub favicon: Option<Vec<u8>>,
    pub favicon_mime: Option<String>,
    pub find_matches: u32,
    pub find_active: u32,
    pub link_hover_url: Option<String>,
}

enum ViewportCmd {
    Wake,
    WriterReady,
    Navigate(String),
    Resize { width: u32, height: u32 },
    Scroll { delta_x: f32, delta_y: f32 },
    FindInPage { query: String, forward: bool },
    FindStop,
    Click { x: f32, y: f32 },
    Read(Sender<Result<PageRead, String>>, Instant),
}

const IDLE: u8 = 0;
const WRITING: u8 = 1;
const BLOCKED_FRAME: u8 = 2;
// The renderer can replace the queued frame, but the writer must not take it
// until the renderer has checked for a newer paint after a non-frame write.
const REFRESH: u8 = 3;

fn writer_available(writer: &AtomicU8) -> bool {
    // Register the pending frame before sleeping. If completion won the race,
    // we observe IDLE or REFRESH here and schedule the capture ourselves.
    matches!(
        writer.compare_exchange(WRITING, BLOCKED_FRAME, Ordering::AcqRel, Ordering::Acquire),
        Err(IDLE | REFRESH)
    )
}

pub struct ServoViewport {
    snap: Arc<Mutex<ViewportSnapshot>>,
    writer: Arc<AtomicU8>,
    spare: mpsc::SyncSender<Vec<u8>>,
    tx: Arc<Sender<ViewportCmd>>,
    /// What went wrong in the viewport thread, such as a load that did not
    /// finish, in the order it happened.
    events: Mutex<Receiver<String>>,
}

impl ServoViewport {
    pub fn open(width: u32, height: u32) -> Result<Self, String> {
        Self::open_with_updates(width, height, || {})
    }

    /// The callback runs on the render thread and must not block on the reader.
    pub fn open_with_updates(
        width: u32,
        height: u32,
        updated: impl Fn() + Send + 'static,
    ) -> Result<Self, String> {
        let snap = Arc::new(Mutex::new(ViewportSnapshot {
            width,
            height,
            ..Default::default()
        }));
        let (tx, rx) = mpsc::channel();
        let tx = Arc::new(tx);
        let wake = Arc::downgrade(&tx);
        let snap_bg = snap.clone();
        let writer = Arc::new(AtomicU8::new(IDLE));
        let writer_bg = writer.clone();
        let (spare, buffers) = mpsc::sync_channel(1);
        let size = (width, height);
        let (event_tx, event_rx) = mpsc::channel();
        thread::Builder::new()
            .name("rv8-servo-viewport".into())
            .spawn(move || viewport_thread(snap_bg, rx, event_tx, size, wake, updated, writer_bg, buffers))
            .map_err(|e| format!("spawn viewport thread: {e}"))?;
        Ok(ServoViewport {
            snap,
            writer,
            spare,
            tx,
            events: Mutex::new(event_rx),
        })
    }

    /// Takes the failures the viewport thread reported since the last call.
    pub fn take_events(&self) -> Vec<String> {
        let events = self.events.lock().expect("viewport events");
        let mut taken = Vec::new();
        while let Ok(event) = events.try_recv() {
            taken.push(event);
        }
        taken
    }

    pub fn snapshot(&self) -> ViewportSnapshot {
        self.snap.lock().expect("viewport snap").clone()
    }

    /// Single-consumer delivery: move the newest frame, retaining the metadata.
    pub fn take_update(&self) -> ViewportSnapshot {
        self.take(false)
    }

    /// If pixels were taken, finish the write even on I/O failure. Return the
    /// buffer via `frame_written_with_buffer` or call `frame_written` without it.
    pub fn take_for_write(&self) -> ViewportSnapshot {
        self.take(true)
    }

    /// The single writer cannot take frames while another record blocks stdout.
    pub fn write_non_frame<T>(&self, write: impl FnOnce() -> T) -> T {
        let queued = {
            let snap = self.snap.lock().expect("viewport snap");
            self.writer
                .fetch_update(Ordering::AcqRel, Ordering::Acquire, |state| {
                    matches!(state, IDLE | REFRESH).then_some(WRITING)
                })
                .ok()
                .map(|_| snap.pixels.is_some())
        };
        let result = write();
        match queued {
            Some(true) => {
                self.writer.store(REFRESH, Ordering::Release);
                let _ = self.tx.send(ViewportCmd::WriterReady);
            },
            Some(false) => self.frame_written(),
            None => {},
        }
        result
    }

    fn take(&self, writing: bool) -> ViewportSnapshot {
        let mut snapshot = self.snap.lock().expect("viewport snap");
        let pixels = snapshot.pixels.take();
        if writing && self.writer.load(Ordering::Acquire) == REFRESH {
            let metadata = snapshot.clone();
            snapshot.pixels = pixels;
            return metadata;
        }
        if writing && pixels.is_some() {
            self.writer.store(WRITING, Ordering::Release);
        }
        ViewportSnapshot {
            pixels,
            ..snapshot.clone()
        }
    }

    pub fn frame_written(&self) {
        self.frame_written_with_buffer(Vec::new());
    }

    /// Offer a consumed buffer only when another frame is already pending.
    pub fn frame_written_with_buffer(&self, pixels: Vec<u8>) {
        if self.writer.swap(IDLE, Ordering::AcqRel) == BLOCKED_FRAME {
            // The gate is already open. Never queue pixels behind commands or wait for space.
            let _ = self.spare.try_send(pixels);
            let _ = self.tx.send(ViewportCmd::WriterReady);
        }
    }

    pub fn navigate(&self, url: impl Into<String>) {
        let _ = self.tx.send(ViewportCmd::Navigate(url.into()));
    }

    pub fn resize(&self, width: u32, height: u32) {
        let _ = self.tx.send(ViewportCmd::Resize { width, height });
    }

    pub fn scroll_by(&self, delta_x: f32, delta_y: f32) {
        let _ = self.tx.send(ViewportCmd::Scroll { delta_x, delta_y });
    }

    pub fn find_in_page(&self, query: &str, forward: bool) {
        let _ = self.tx.send(ViewportCmd::FindInPage {
            query: query.to_string(),
            forward,
        });
    }

    pub fn find_stop(&self) {
        let _ = self.tx.send(ViewportCmd::FindStop);
    }

    pub fn click_at(&self, x: f32, y: f32) {
        let _ = self.tx.send(ViewportCmd::Click { x, y });
    }

    /// Reads what the page draws now. Fails when the viewport thread does not
    /// answer within five seconds.
    pub fn read_page(&self) -> Result<PageRead, String> {
        let (tx, rx) = mpsc::channel();
        let timeout = Duration::from_secs(5);
        self.tx
            .send(ViewportCmd::Read(tx, Instant::now() + timeout))
            .map_err(|_| "the viewport thread is gone".to_string())?;
        rx.recv_timeout(timeout)
            .map_err(|_| "the viewport thread did not answer a page read".to_string())?
    }
}

fn viewport_thread(
    snap: Arc<Mutex<ViewportSnapshot>>,
    rx: Receiver<ViewportCmd>,
    errors: Sender<String>,
    (width, height): (u32, u32),
    wake: Weak<Sender<ViewportCmd>>,
    updated: impl Fn(),
    writer: Arc<AtomicU8>,
    buffers: Receiver<Vec<u8>>,
) {
    let queued = Arc::new(AtomicBool::new(false));
    let pending_wake = queued.clone();
    let mut renderer = match ServoRenderer::with_waker(width, height, move || {
        if !pending_wake.swap(true, Ordering::AcqRel) {
            if let Some(tx) = wake.upgrade() {
                let _ = tx.send(ViewportCmd::Wake);
            }
        }
    }) {
        Ok(r) => r,
        Err(e) => {
            report(&errors, format!("Servo viewport init failed: {e}"));
            updated();
            return;
        }
    };

    let mut generation: u64 = 0;
    let mut next_frame = Instant::now();
    let mut next_capture = next_frame;
    let interval = Duration::from_millis(16);

    // The address of the navigation being waited for, if any.
    let mut pending: Option<String> = None;

    loop {
        let needs_frame = renderer.animating()
            || (renderer.can_present() && writer_available(&writer));
        let cmd = if needs_frame || pending.is_some() {
            let frame_wait = next_frame.saturating_duration_since(Instant::now());
            let wait = if needs_frame {
                frame_wait
            } else {
                renderer.idle_load_wait().unwrap_or(frame_wait)
            };
            rx.recv_timeout(wait)
        } else {
            rx.recv().map_err(|_| mpsc::RecvTimeoutError::Disconnected)
        };
        let mut changed = false;
        let mut recycled = Vec::new();
        match cmd {
            Ok(ViewportCmd::WriterReady) => {
                // Drain even a stale wake; no buffer survives this iteration unused.
                recycled = buffers.try_recv().unwrap_or_default();
                // Servo wakes during a blocked write advance the event-loop
                // deadline, but only a readback consumes a capture interval.
                if renderer.can_present() && writer_available(&writer) {
                    next_frame = next_capture;
                }
            }
            Ok(ViewportCmd::Wake) => {
                queued.store(false, Ordering::Release);
                if pending.is_none() {
                    renderer.tick();
                }
            }
            Ok(ViewportCmd::Navigate(url)) => {
                changed = true;
                // The load is polled between commands, so a load that never
                // finishes does not stop this thread from answering them.
                match renderer.start_navigation(&url) {
                    Ok(()) => {
                        let mut s = snap.lock().expect("snap");
                        s.url = url.clone();
                        s.title.clear();
                        s.link_hover_url = None;
                        s.pixels = None;
                        s.loading = true;
                        pending = Some(url);
                    }
                    Err(error) => {
                        report(&errors, format!("navigate {url}: {error}"));
                    }
                }
            }
            Ok(ViewportCmd::Resize {
                width: w,
                height: h,
            }) => {
                // Never fall back to pixels from a different viewport, even if
                // resize times out or the first readback fails.
                {
                    let mut s = snap.lock().expect("snap");
                    if (s.width, s.height) != (w.max(1), h.max(1)) {
                        s.pixels = None;
                    }
                }
                if let Err(error) = renderer.resize_and_wait(w, h) {
                    report(&errors, error);
                    changed = true;
                }
            }
            Ok(ViewportCmd::Scroll { delta_x, delta_y }) => {
                renderer.scroll_by(delta_x, delta_y);
            }
            Ok(ViewportCmd::FindInPage { query, forward }) => {
                let result = perform_find_in_page(&mut renderer, &query, forward);
                let mut s = snap.lock().expect("snap");
                changed = (s.find_matches, s.find_active) != (result.matches, result.active);
                s.find_matches = result.matches;
                s.find_active = result.active;
            }
            Ok(ViewportCmd::FindStop) => {
                let _ = renderer.evaluate_script_sync("window.getSelection().removeAllRanges();");
                let mut s = snap.lock().expect("snap");
                changed = (s.find_matches, s.find_active) != (0, 0);
                s.find_matches = 0;
                s.find_active = 0;
            }
            Ok(ViewportCmd::Read(reply, deadline)) => {
                // A read waits for a load that is pending, so that it reads the
                // page the host asked for and not the one it replaces.
                if pending.is_some() {
                    if let Some(result) = renderer.wait_for_navigation_until(Some(deadline)) {
                        let url = pending.take().expect("pending navigation");
                        finish_navigation(&mut renderer, &errors, &snap, url, result);
                        changed = true;
                    }
                }
                let _ = reply.send(renderer.read_page());
            }
            Ok(ViewportCmd::Click { x, y }) => {
                if let Err(error) = renderer.click_and_wait(x, y) {
                    report(&errors, error);
                    changed = true;
                }
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if pending.is_none() {
                    renderer.tick();
                }
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }

        if let Some(result) = pending.as_ref().and_then(|_| renderer.poll_navigation()) {
            if let Some(url) = pending.take() {
                finish_navigation(&mut renderer, &errors, &snap, url, result);
                changed = true;
            }
        }

        if let Some(hover) = renderer.take_hover_change() {
            let mut s = snap.lock().expect("snap");
            if s.link_hover_url != hover {
                s.link_hover_url = hover;
                changed = true;
            }
        }

        if renderer.document_ready() {
            let title = renderer.title();
            let url = renderer.take_url_change();
            let mut s = snap.lock().expect("snap");
            if let Some(url) = url {
                if s.url != url.as_str() {
                    s.url = url.into();
                    changed = true;
                }
            }
            if s.title != title {
                s.title = title;
                changed = true;
            }
        }

        // A static page may never paint again. Re-offer its queued frame even
        // if the original notification was consumed while waiting for refresh.
        if writer.load(Ordering::Acquire) == REFRESH && !renderer.can_present() {
            changed |= writer
                .compare_exchange(REFRESH, IDLE, Ordering::AcqRel, Ordering::Acquire)
                .is_ok();
        }
        if Instant::now() >= next_frame {
            next_frame = Instant::now() + interval;
            if renderer.can_present() && writer_available(&writer) {
                next_capture = next_frame;
                let frame = renderer.capture_frame_into(generation + 1, recycled);
                let mut s = snap.lock().expect("snap");
                if !writer_available(&writer) {
                    if frame.is_some() {
                        renderer.defer_frame();
                    }
                } else {
                    // A failed readback leaves the last good same-size frame intact.
                    if writer.load(Ordering::Acquire) == REFRESH {
                        // A new reservation also needs the snapshot lock.
                        writer.store(IDLE, Ordering::Release);
                        changed = true;
                    }
                    if let Some(frame) = frame {
                        generation = frame.id;
                        s.frame_generation = generation;
                        s.width = frame.width;
                        s.height = frame.height;
                        s.pixels = Some(frame.pixels);
                        changed = true;
                    }
                }
            }
        }
        if changed {
            updated();
        }
    }
}

/// Ends the navigation to `url` that came out as `result`: reports a
/// failure, or records the page. Frame delivery follows the same path as animation.
fn finish_navigation(
    renderer: &mut ServoRenderer,
    errors: &Sender<String>,
    snap: &Arc<Mutex<ViewportSnapshot>>,
    url: String,
    result: Result<(), String>,
) {
    match result {
        Ok(()) => {
            let favicon = extract_favicon(renderer).ok();
            let mut s = snap.lock().expect("snap");
            s.title = renderer.title();
            s.find_matches = 0;
            s.find_active = 0;
            (s.favicon, s.favicon_mime) = favicon.unzip();
        }
        Err(error) => {
            report(errors, format!("navigate {url}: {error}"));
        }
    }
    let mut s = snap.lock().expect("snap");
    s.loading = false;
}

/// Reports a failure of the viewport thread to the host.
fn report(errors: &Sender<String>, text: String) {
    eprintln!("[rv8] {text}");
    let _ = errors.send(text);
}

struct FindResult {
    matches: u32,
    active: u32,
}

fn perform_find_in_page(renderer: &mut ServoRenderer, query: &str, forward: bool) -> FindResult {
    let mut script = String::with_capacity(512);
    script.push_str("(()=>{const q='");
    script.push_str(&query.replace('\\', "\\\\").replace('\'', "\\'"));
    script.push_str("';const d=!!window.__rv8_find_dir;window.__rv8_find_dir=");
    script.push_str(if forward { "true" } else { "false" });
    script.push_str(";if(window.__rv8_find_query!==q){window.__rv8_find_query=q;window.__rv8_find_idx=0;}const r=window.find(q,false,false,true,true,false);if(!r){window.__rv8_find_idx=0;return JSON.stringify({m:0,a:0});}window.__rv8_find_idx+=1;let c=0;const b=document.body;if(b){const t=b.innerText||b.textContent||'';let i=-1;while((i=t.indexOf(q,i+1))!==-1)c++;}return JSON.stringify({m:c,a:window.__rv8_find_idx});})()");
    match renderer.evaluate_script_sync(&script) {
        Ok(val) => serde_json::from_str::<serde_json::Value>(&val)
            .ok()
            .and_then(|v| {
                Some(FindResult {
                    matches: v.get("m")?.as_u64()? as u32,
                    active: v.get("a")?.as_u64()? as u32,
                })
            })
            .unwrap_or(FindResult {
                matches: 0,
                active: 0,
            }),
        Err(_) => FindResult {
            matches: 0,
            active: 0,
        },
    }
}

fn extract_favicon(renderer: &mut ServoRenderer) -> Result<(Vec<u8>, String), ()> {
    let script = r#"
    (()=>{const l=document.querySelector('link[rel*="icon"]');if(!l)return'';const h=l.getAttribute('href')||'';if(!h)return'';try{return new URL(h,document.baseURI).toString();}catch{return h;}})()
    "#;
    let url = match renderer.evaluate_script_sync(script) {
        Ok(val) => val.trim_matches(|c| c == '"' || c == '\'').to_string(),
        Err(_) => return Err(()),
    };
    if url.is_empty() {
        return Err(());
    }
    if url.starts_with("data:") {
        if let Some(comma) = url.find(',') {
            let data = &url[comma + 1..];
            let bytes = base64_decode(data).unwrap_or_default();
            if !bytes.is_empty() {
                return Ok((bytes, "image/x-icon".into()));
            }
        }
    }
    Err(())
}

fn base64_decode(input: &str) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let mut buf = 0u32;
    let mut bits = 0;
    for b in input.bytes() {
        let val = match b {
            b'A'..=b'Z' => b - b'A',
            b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => {
                bits = 0;
                continue;
            }
            _ => continue,
        } as u32;
        buf = (buf << 6) | val;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
        }
    }
    if out.is_empty() {
        None
    } else {
        Some(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settled_reads_do_not_wake_the_presenter() {
        let (tx, rx) = mpsc::channel();
        let viewport = ServoViewport::open_with_updates(160, 100, move || {
            let _ = tx.send(());
        }).unwrap();
        viewport.navigate("data:text/html,<title>Still</title><body>Hello");
        assert_eq!(viewport.read_page().unwrap().title, "Still");
        let deadline = Instant::now() + Duration::from_secs(5);
        while rx.recv_timeout(Duration::from_millis(250)).is_ok() {
            assert!(Instant::now() < deadline, "static page did not settle");
        }
        let first = viewport.take_for_write();
        assert!(first.pixels.is_some());
        for _ in 0..5 {
            assert_eq!(viewport.read_page().unwrap().title, "Still");
        }
        assert_eq!(rx.recv_timeout(Duration::from_millis(250)), Err(mpsc::RecvTimeoutError::Timeout));
        viewport.navigate("data:text/html,<title>Next</title><body>Updated");
        assert_eq!(viewport.read_page().unwrap().title, "Next");
        let deadline = Instant::now() + Duration::from_secs(5);
        while rx.recv_timeout(Duration::from_millis(250)).is_ok() {
            assert!(Instant::now() < deadline, "second page did not settle");
        }
        assert!(viewport.snapshot().pixels.is_none());
        viewport.frame_written();
        rx.recv_timeout(Duration::from_secs(2)).expect("resume pending paint");
        let next = viewport.take_update();
        assert_eq!(next.frame_generation, first.frame_generation + 1);
        assert!(next.pixels.is_some() && next.pixels != first.pixels);
        viewport.navigate("not a URL");
        rx.recv_timeout(Duration::from_secs(2)).expect("failed navigation must wake host");
        assert!(viewport.take_events().iter().any(|event| event.contains("invalid URL")));
    }

    #[test]
    fn test_base64_decode() {
        assert_eq!(base64_decode("aGVsbG8="), Some(b"hello".to_vec()));
        assert_eq!(base64_decode("YQ=="), Some(b"a".to_vec()));
        assert_eq!(base64_decode("YWI="), Some(b"ab".to_vec()));
        assert_eq!(base64_decode("YWJj"), Some(b"abc".to_vec()));
        assert_eq!(base64_decode(""), None);
    }

    #[test]
    fn test_viewport_snapshot_default() {
        let snap = ViewportSnapshot::default();
        assert_eq!(snap.url, "");
        assert_eq!(snap.title, "");
        assert_eq!(snap.width, 0);
        assert_eq!(snap.height, 0);
        assert_eq!(snap.loading, false);
        assert!(snap.pixels.is_none());
        assert_eq!(snap.frame_generation, 0);
        assert!(snap.favicon.is_none());
        assert!(snap.favicon_mime.is_none());
        assert_eq!(snap.find_matches, 0);
        assert_eq!(snap.find_active, 0);
    }
}
