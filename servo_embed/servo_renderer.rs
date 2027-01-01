//! In-process Servo WebView + software GL readback for host embedders.

use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use std::cell::{Cell, RefCell};

#[cfg(all(target_os = "macos", feature = "servo-render"))]
use core_foundation::base::TCFType;
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use euclid::Size2D;
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use gleam::gl::{self as gl, Gl};
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use glow::{Context as GlowContext, NativeFramebuffer};
#[cfg(all(target_os = "macos", feature = "servo-render"))]
#[allow(deprecated)]
use io_surface::IOSurface;

#[cfg(all(target_os = "macos", feature = "servo-render"))]
#[allow(deprecated)]
struct SendableIOSurface(IOSurface);

#[cfg(all(target_os = "macos", feature = "servo-render"))]
unsafe impl Send for SendableIOSurface {}
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use surfman::{
    Connection, Context, ContextAttributeFlags, ContextAttributes, Device, GLApi, GLVersion,
    SurfaceAccess, SurfaceType,
};

use dpi::PhysicalSize;
use embedder_traits::{InputEventId, InputEventResult, Scroll, TraversalId, WebViewPoint, WebViewVector};
use servo::{
    DeviceIntPoint, DeviceIntRect, DeviceIntSize, DevicePoint, DeviceVector2D, EventLoopWaker,
    LoadStatus, RenderingContext, Servo, ServoBuilder, SoftwareRenderingContext, WebView,
    WebViewBuilder, WebViewDelegate,
};
use url::Url;

use embedder_traits::JSValue;

use crate::js::soliloquy::ensure_soliloquy_v8_selected;
use crate::js::JsValue;
use crate::renderer::RenderFrame;

/// What a web view's delegate reports about its page.
struct TabFlags {
    frame_ready: Arc<AtomicBool>,
    load_complete: Arc<AtomicBool>,
    head_parsed: Arc<AtomicBool>,
    pending_input: Cell<Option<InputEventId>>,
    pending_traversal: RefCell<Option<TraversalId>>,
    url_changed: Cell<bool>,
    title_changed: Cell<bool>,
    // The inner None clears a previously hovered link.
    pending_hover: Cell<Option<Option<String>>>,
    hidden: Cell<bool>,
    playing: Cell<bool>,
}

impl TabFlags {
    fn new() -> Self {
        Self {
            frame_ready: Arc::new(AtomicBool::new(false)),
            load_complete: Arc::new(AtomicBool::new(false)),
            head_parsed: Arc::new(AtomicBool::new(false)),
            pending_input: Cell::new(None),
            pending_traversal: RefCell::new(None),
            url_changed: Cell::new(false),
            title_changed: Cell::new(false),
            pending_hover: Cell::new(None),
            hidden: Cell::new(false),
            playing: Cell::new(false),
        }
    }

    fn update_throttle(&self, webview: &WebView) {
        webview.set_throttled(self.hidden.get() && self.load_complete.load(Ordering::Relaxed) && !self.playing.get());
    }
}

/// A tab beyond the first. The first tab is the renderer's own web view.
struct ExtraTab {
    webview: WebView,
    flags: Rc<TabFlags>,
    /// Set when a navigation did not finish. A script on such a tab is
    /// refused at once until the tab navigates again.
    last_load_failed: bool,
}

impl WebViewDelegate for TabFlags {
    fn notify_new_frame_ready(&self, webview: WebView) {
        if !self.hidden.get() {
            webview.paint();
            self.frame_ready.store(webview.has_document_frame(), Ordering::Relaxed);
        }
    }

    fn notify_media_session_event(&self, webview: WebView, event: embedder_traits::MediaSessionEvent) {
        if let embedder_traits::MediaSessionEvent::PlaybackStateChange(state) = event {
            self.playing.set(matches!(state, embedder_traits::MediaSessionPlaybackState::Playing));
            if self.hidden.get() {
                self.update_throttle(&webview);
            }
        }
    }

    fn notify_load_status_changed(&self, webview: WebView, status: LoadStatus) {
        if status == LoadStatus::Started {
            self.load_complete.store(false, Ordering::Relaxed);
            self.head_parsed.store(false, Ordering::Relaxed);
            self.playing.set(false);
        }
        if status == LoadStatus::HeadParsed {
            // A surface initialization or the previous document can signal first.
            self.frame_ready.store(false, Ordering::Relaxed);
            self.head_parsed.store(true, Ordering::Relaxed);
        }
        if status == LoadStatus::Complete {
            self.load_complete.store(true, Ordering::Relaxed);
            self.url_changed.set(true);
        }
        if self.hidden.get() {
            self.update_throttle(&webview);
        }
    }

    fn notify_url_changed(&self, _webview: WebView, _url: Url) {
        self.url_changed.set(true);
    }

    fn notify_page_title_changed(&self, _webview: WebView, _title: Option<String>) {
        self.title_changed.set(true);
    }

    fn notify_status_text_changed(&self, _webview: WebView, status: Option<String>) {
        self.pending_hover.set(Some(status));
    }

    fn notify_traversal_complete(&self, _webview: WebView, id: TraversalId) {
        let mut pending = self.pending_traversal.borrow_mut();
        if pending.as_ref() == Some(&id) {
            *pending = None;
        }
    }

    fn notify_input_event_handled(
        &self,
        _webview: WebView,
        event_id: InputEventId,
        _result: InputEventResult,
    ) {
        if self.pending_input.get() == Some(event_id) {
            self.pending_input.set(None);
        }
    }
}

/// How many seconds a load may take before it is reported as failed. A
/// person waiting at the bar should not wait minutes to learn that a page
/// will not come. `RV8_LOAD_TIMEOUT_SECS` changes the limit.
fn load_timeout_secs() -> u64 {
    std::env::var("RV8_LOAD_TIMEOUT_SECS")
        .ok()
        .and_then(|seconds| seconds.parse().ok())
        .unwrap_or(if cfg!(test) { 15 } else { 60 })
}

struct EventLoopWakerImpl(Arc<dyn Fn() + Send + Sync>);

impl EventLoopWaker for EventLoopWakerImpl {
    fn clone_box(&self) -> Box<dyn EventLoopWaker> {
        Box::new(EventLoopWakerImpl(self.0.clone()))
    }

    fn wake(&self) {
        (self.0)();
    }
}

#[cfg(all(target_os = "macos", feature = "servo-render"))]
struct NativeSurfaceRenderingContext {
    size: Cell<PhysicalSize<u32>>,
    device: RefCell<Device>,
    context: RefCell<Context>,
    gleam_gl: Rc<dyn Gl>,
    glow_gl: Arc<GlowContext>,
}

#[cfg(all(target_os = "macos", feature = "servo-render"))]
impl NativeSurfaceRenderingContext {
    fn new(size: PhysicalSize<u32>) -> Result<Self, surfman::Error> {
        if size.width == 0 || size.height == 0 {
            return Err(surfman::Error::Failed);
        }
        let connection = Connection::new()?;
        let adapter = connection.create_hardware_adapter()?;
        let device = connection.create_device(&adapter)?;
        let gl_api = device.gl_api();
        let version = match gl_api {
            GLApi::GLES => GLVersion { major: 3, minor: 0 },
            GLApi::GL => GLVersion { major: 3, minor: 2 },
        };
        let flags = ContextAttributeFlags::ALPHA
            | ContextAttributeFlags::DEPTH
            | ContextAttributeFlags::STENCIL;
        let context_descriptor =
            device.create_context_descriptor(&ContextAttributes { flags, version })?;
        let mut context = device.create_context(&context_descriptor, None)?;
        let gleam_gl = unsafe {
            match gl_api {
                GLApi::GL => gl::GlFns::load_with(|name| device.get_proc_address(&context, name)),
                GLApi::GLES => {
                    gl::GlesFns::load_with(|name| device.get_proc_address(&context, name))
                }
            }
        };
        let glow_gl = unsafe {
            Arc::new(GlowContext::from_loader_function(|name| {
                device.get_proc_address(&context, name)
            }))
        };
        let surfman_size = Size2D::new(size.width as i32, size.height as i32);
        let surface = device.create_surface(
            &context,
            SurfaceAccess::GPUOnly,
            SurfaceType::Generic { size: surfman_size },
        )?;
        device
            .bind_surface_to_context(&mut context, surface)
            .map_err(|(e, mut s)| {
                let _ = device.destroy_surface(&mut context, &mut s);
                e
            })?;
        device.make_context_current(&context)?;
        Ok(Self {
            size: Cell::new(size),
            device: RefCell::new(device),
            context: RefCell::new(context),
            gleam_gl,
            glow_gl,
        })
    }

    fn framebuffer(&self) -> Option<NativeFramebuffer> {
        self.device
            .borrow()
            .context_surface_info(&self.context.borrow())
            .unwrap_or(None)
            .and_then(|info| info.framebuffer_object)
    }

    #[allow(deprecated)]
    fn current_surface(&self) -> Option<IOSurface> {
        use objc2_core_foundation::CFRetained;
        let mut context = self.context.borrow_mut();
        let surface = self
            .device
            .borrow()
            .unbind_surface_from_context(&mut context)
            .ok()??;
        let native = self.device.borrow().native_surface(&surface);
        // surfman 0.13 now returns an objc2-io-surface CFRetained; convert to the
        // io_surface crate type that core-video 0.4 uses without double-releasing.
        let cloned = native.0.clone();
        let ptr = CFRetained::as_ptr(&cloned).as_ptr() as io_surface::IOSurfaceRef;
        let io_surface = unsafe { io_surface::IOSurface::wrap_under_create_rule(ptr) };
        std::mem::forget(cloned);
        let _ = self
            .device
            .borrow()
            .bind_surface_to_context(&mut context, surface);
        Some(io_surface)
    }
}

#[cfg(all(target_os = "macos", feature = "servo-render"))]
impl Drop for NativeSurfaceRenderingContext {
    fn drop(&mut self) {
        let device = &mut self.device.borrow_mut();
        let context = &mut self.context.borrow_mut();
        let _ = device.destroy_context(context);
    }
}

#[cfg(all(target_os = "macos", feature = "servo-render"))]
impl NativeSurfaceRenderingContext {
    fn read_into(
        &self,
        source_rectangle: DeviceIntRect,
        mut pixels: Vec<u8>,
    ) -> Option<image::RgbaImage> {
        self.prepare_for_rendering();
        self.gleam_gl.bind_vertex_array(0);
        let (x, y) = (source_rectangle.min.x, source_rectangle.min.y);
        let (w, h) = (source_rectangle.width(), source_rectangle.height());
        let reuse = !pixels.is_empty() && pixels.len() == w as usize * h as usize * 4;
        if reuse {
            self.gleam_gl.read_pixels_into_buffer(
                x, y, w, h, gl::BGRA, gl::UNSIGNED_BYTE, &mut pixels,
            );
        } else {
            drop(pixels);
            pixels = self.gleam_gl.read_pixels(x, y, w, h, gl::BGRA, gl::UNSIGNED_BYTE);
        }
        let gl_error = self.gleam_gl.get_error();
        if gl_error != gleam::gl::NO_ERROR {
            log::warn!("GL error code 0x{gl_error:x} set after read_pixels");
            if reuse {
                return None;
            }
        }
        let source_rectangle = source_rectangle.to_usize();
        let stride = source_rectangle.width() * 4;
        let (top, bottom) = pixels.split_at_mut(source_rectangle.height() / 2 * stride);
        for (a, b) in top.chunks_exact_mut(stride).zip(bottom.rchunks_exact_mut(stride)) {
            a.swap_with_slice(b);
        }
        image::RgbaImage::from_raw(
            source_rectangle.width() as u32,
            source_rectangle.height() as u32,
            pixels,
        )
    }
}

#[cfg(all(target_os = "macos", feature = "servo-render"))]
impl RenderingContext for NativeSurfaceRenderingContext {
    fn prepare_for_rendering(&self) {
        let framebuffer_id = self
            .framebuffer()
            .map_or(0, |framebuffer| framebuffer.0.into());
        self.gleam_gl
            .bind_framebuffer(gleam::gl::FRAMEBUFFER, framebuffer_id);
    }

    fn read_to_image(&self, source_rectangle: DeviceIntRect) -> Option<image::RgbaImage> {
        self.read_into(source_rectangle, Vec::new())
    }

    fn size(&self) -> PhysicalSize<u32> {
        self.size.get()
    }

    fn resize(&self, size: PhysicalSize<u32>) {
        if size.width == 0 || size.height == 0 || self.size.get() == size {
            return;
        }
        // Surfman's macOS resize_bound_surface only resizes widget surfaces.
        // Build the new generic framebuffer before detaching the current one.
        let device = self.device.borrow();
        let mut context = self.context.borrow_mut();
        let mut replacement = match device.create_surface(
            &context,
            SurfaceAccess::GPUOnly,
            SurfaceType::Generic {
                size: Size2D::new(size.width as i32, size.height as i32),
            },
        ) {
            Ok(surface) => surface,
            Err(error) => {
                log::error!("Cannot allocate {size:?} framebuffer: {error:?}");
                return;
            }
        };
        let previous = match device.unbind_surface_from_context(&mut context) {
            Ok(surface) => surface,
            Err(error) => {
                let _ = device.destroy_surface(&mut context, &mut replacement);
                log::error!("Cannot detach framebuffer: {error:?}");
                return;
            }
        };
        if let Err((error, mut surface)) = device.bind_surface_to_context(&mut context, replacement) {
            let _ = device.destroy_surface(&mut context, &mut surface);
            if let Some(old) = previous {
                if let Err((_, mut old)) = device.bind_surface_to_context(&mut context, old) {
                    let _ = device.destroy_surface(&mut context, &mut old);
                    self.size.set(PhysicalSize::new(0, 0));
                }
            } else {
                self.size.set(PhysicalSize::new(0, 0));
            }
            log::error!("Cannot bind {size:?} framebuffer: {error:?}");
            return;
        }
        if let Some(mut old) = previous {
            let _ = device.destroy_surface(&mut context, &mut old);
        }
        self.size.set(size);
    }

    fn present(&self) {
        self.gleam_gl.flush();
    }

    fn make_current(&self) -> Result<(), surfman::Error> {
        self.device
            .borrow()
            .make_context_current(&self.context.borrow())
    }

    fn gleam_gl_api(&self) -> Rc<dyn gleam::gl::Gl> {
        self.gleam_gl.clone()
    }

    fn glow_gl_api(&self) -> Arc<GlowContext> {
        self.glow_gl.clone()
    }

    fn connection(&self) -> Option<Connection> {
        Some(self.device.borrow().connection())
    }
}

const FRAME_TIMEOUT_SECS: u64 = if cfg!(test) { 10 } else { 45 };

pub struct ServoRenderer {
    servo: Servo,
    servo_wake: mpsc::Receiver<()>,
    rendering_context: Rc<dyn RenderingContext>,
    #[cfg(all(target_os = "macos", feature = "servo-render"))]
    native_surface: Option<Rc<NativeSurfaceRenderingContext>>,
    webview: Option<WebView>,
    /// Set when a navigation did not finish. A script on such a page is
    /// refused at once until the page navigates again.
    last_load_failed: bool,
    /// When the navigation being polled started, and when its load finished.
    navigation_started: Option<Instant>,
    loaded_at: Option<Instant>,
    presented_during_load: bool,
    /// Tabs after the first, in the order they were opened.
    extra_tabs: Vec<ExtraTab>,
    delegate: Rc<TabFlags>,
    width: u32,
    height: u32,
    frame_ready: Arc<AtomicBool>,
    load_complete: Arc<AtomicBool>,
    head_parsed: Arc<AtomicBool>,
    last_capture: Instant,
}

impl ServoRenderer {
    pub fn new(width: u32, height: u32) -> Result<Self, String> {
        Self::with_waker(width, height, || {})
    }

    /// Notify the host when Servo needs a tick. The callback must not block.
    pub fn with_waker(
        width: u32,
        height: u32,
        wake: impl Fn() + Send + Sync + 'static,
    ) -> Result<Self, String> {
        ensure_soliloquy_v8_selected();
        let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();

        let width = width.max(1);
        let height = height.max(1);
        let physical = PhysicalSize::new(width, height);

        #[cfg(all(target_os = "macos", feature = "servo-render"))]
        let (rendering_context, native_surface) =
            if let Ok(ctx) = NativeSurfaceRenderingContext::new(physical) {
                let ctx = Rc::new(ctx);
                (ctx.clone() as Rc<dyn RenderingContext>, Some(ctx))
            } else {
                let ctx = Rc::new(
                    SoftwareRenderingContext::new(physical)
                        .map_err(|e| format!("SoftwareRenderingContext: {e:?}"))?,
                );
                (ctx as Rc<dyn RenderingContext>, None)
            };

        #[cfg(not(all(target_os = "macos", feature = "servo-render")))]
        let rendering_context = Rc::new(
            SoftwareRenderingContext::new(physical)
                .map_err(|e| format!("SoftwareRenderingContext: {e:?}"))?,
        );

        rendering_context
            .make_current()
            .map_err(|e| format!("make_current: {e:?}"))?;

        let mut preferences = servo::Preferences::default();
        preferences.network_http_proxy_uri.clear();
        preferences.network_https_proxy_uri.clear();
        preferences.viewport_meta_enabled = true;
        preferences.dom_visual_viewport_enabled = true;
        preferences.dom_composition_event_enabled = true;
        preferences.dom_offscreen_canvas_enabled = true;
        preferences.dom_adoptedstylesheet_enabled = true;
        preferences.dom_fontface_enabled = true;
        preferences.layout_variable_fonts_enabled = true;
        preferences.layout_grid_enabled = true;
        preferences.dom_exec_command_enabled = true;
        preferences.dom_indexeddb_enabled = cfg!(feature = "experimental-indexeddb");
        // Admit an observer whose root lies in the document of its target. Sites use
        // it to reveal content as it scrolls into view; without it they fail at startup.
        preferences.dom_intersection_observer_same_document_only = true;

        // One pending wake covers every message until the next spin. Keep the
        // outer host's notifications independent during synchronous waits.
        let (notify, servo_wake) = mpsc::sync_channel(1);
        let servo = ServoBuilder::default()
            .preferences(preferences)
            .event_loop_waker(Box::new(EventLoopWakerImpl(Arc::new(move || {
                let _ = notify.try_send(());
                wake();
            }))))
            .build();

        let delegate = Rc::new(TabFlags::new());
        let frame_ready = delegate.frame_ready.clone();
        let load_complete = delegate.load_complete.clone();
        let head_parsed = delegate.head_parsed.clone();

        let renderer = ServoRenderer {
            servo,
            servo_wake,
            rendering_context,
            #[cfg(all(target_os = "macos", feature = "servo-render"))]
            native_surface,
            webview: None,
            last_load_failed: false,
            navigation_started: None,
            loaded_at: None,
            presented_during_load: false,
            extra_tabs: Vec::new(),
            delegate,
            width,
            height,
            frame_ready,
            load_complete,
            head_parsed,
            last_capture: Instant::now(),
        };
        Ok(renderer)
    }

    /// Loads `url` and waits until it has finished loading and a frame of it
    /// has arrived.
    ///
    /// A load that does not finish within `RV8_LOAD_TIMEOUT_SECS` seconds, 60
    /// by default, or a frame that does not arrive within 45 seconds, is an
    /// error. The next navigation takes the place of a load that did not
    /// finish, in the same web view.
    pub fn navigate(&mut self, url: &str) -> Result<(), String> {
        self.start_navigation(url)?;
        self.wait_for_navigation()
    }

    fn wait_for_navigation(&mut self) -> Result<(), String> {
        self.wait_for_navigation_until(None)
            .ok_or("no pending navigation")?
    }

    /// A shorter read deadline must leave the navigation alive for the next command.
    pub(super) fn wait_for_navigation_until(&mut self, deadline: Option<Instant>) -> Option<Result<(), String>> {
        let started = self.navigation_started?;
        loop {
            if let Some(result) = self.poll_navigation() {
                return Some(result);
            }
            let (since, seconds) = match self.loaded_at {
                Some(loaded) => (loaded, FRAME_TIMEOUT_SECS),
                None => (started, load_timeout_secs()),
            };
            let mut remaining = Duration::from_secs(seconds).saturating_sub(since.elapsed());
            if let Some(deadline) = deadline {
                remaining = remaining.min(deadline.checked_duration_since(Instant::now())?);
            }
            let _ = self.servo_wake.recv_timeout(remaining);
        }
    }

    /// After the first paint, a quiet load only needs Servo wakes and its
    /// original timeout. A tick during capture may already have finished it.
    pub(super) fn idle_load_wait(&self) -> Option<Duration> {
        let started = self.navigation_started?;
        if !self.presented_during_load
            || self.loaded_at.is_some()
            || self.load_complete.load(Ordering::Relaxed)
        {
            return None;
        }
        Some(Duration::from_secs(load_timeout_secs()).saturating_sub(started.elapsed()))
    }

    fn begin_load(&mut self) {
        self.load_complete.store(false, Ordering::Relaxed);
        self.head_parsed.store(false, Ordering::Relaxed);
        self.frame_ready.store(false, Ordering::Relaxed);
        self.loaded_at = None;
        self.presented_during_load = false;
        self.last_load_failed = false;
        self.navigation_started = Some(Instant::now());
    }

    pub(super) fn reload(&mut self) -> Result<(), String> {
        let webview = self.webview.clone().ok_or("no page to reload")?;
        self.begin_load();
        webview.reload();
        self.wait_for_navigation()
    }

    // Painting can start at HeadParsed, but extensions need the final URL.
    pub(super) fn can_inject(&self) -> bool {
        self.load_complete.load(Ordering::Relaxed)
            && !self.delegate.url_changed.get()
            && self.page_unavailable().is_none()
    }

    pub(super) fn take_url_change(&self) -> Option<Url> {
        if !self.load_complete.load(Ordering::Relaxed) || !self.delegate.url_changed.replace(false) {
            return None;
        }
        self.webview.as_ref()?.url()
    }

    pub(super) fn take_hover_change(&self) -> Option<Option<String>> {
        self.delegate.pending_hover.take()
    }

    /// Starts loading `url` without waiting for it. Call `poll_navigation`
    /// until it returns a result.
    pub fn start_navigation(&mut self, url: &str) -> Result<(), String> {
        let parsed = Url::parse(url).map_err(|e| format!("invalid URL: {e}"))?;
        // Before the first NAV, SIZE only records the latest dimensions. The
        // new webview takes its initial viewport from the rendering context.
        if self.webview.is_none() && !self.surface_matches_viewport() {
            let size = PhysicalSize::new(self.width, self.height);
            self.rendering_context
                .make_current()
                .map_err(|e| format!("cannot make rendering context current: {e:?}"))?;
            self.rendering_context.resize(size);
            if !self.surface_matches_viewport() {
                return Err(format!("cannot resize rendering surface to {size:?}"));
            }
        }
        self.begin_load();
        if let Some(webview) = &self.webview {
            webview.load(parsed);
        } else {
            let webview = WebViewBuilder::new(&self.servo, self.rendering_context.clone())
                .delegate(self.delegate.clone())
                .url(parsed)
                .build();
            if self.delegate.hidden.get() {
                webview.hide();
            }
            self.webview = Some(webview);
        }
        Ok(())
    }

    /// Why no script can run on the first tab's page now: a load is pending,
    /// or the last one did not finish. A script on such a page would block
    /// for seconds before it fails.
    fn page_unavailable(&self) -> Option<String> {
        if self.navigation_started.is_some() {
            return Some("a load is pending".to_string());
        }
        if self.last_load_failed {
            return Some("the last load did not finish".to_string());
        }
        None
    }

    /// Does a little work on the navigation started by `start_navigation`,
    /// and returns its result when the load has finished and a frame has
    /// arrived, or when one of them took too long. Returns `None` until then.
    pub fn poll_navigation(&mut self) -> Option<Result<(), String>> {
        let started = self.navigation_started?;
        self.tick();
        if self.loaded_at.is_none() {
            if !self.load_complete.load(Ordering::Relaxed) {
                let load_timeout_secs = load_timeout_secs();
                if started.elapsed() < Duration::from_secs(load_timeout_secs) {
                    return None;
                }
                self.navigation_started = None;
                self.last_load_failed = true;
                return Some(Err(format!(
                    "load did not finish within {load_timeout_secs} seconds"
                )));
            }
            let Some(webview) = self.webview.clone() else {
                self.navigation_started = None;
                return Some(Err("the renderer has no web view".to_string()));
            };
            // A hidden view cannot present. Its next show requests a new frame.
            if self.delegate.hidden.get() {
                self.navigation_started = None;
                return Some(Ok(()));
            }
            webview.paint();
            self.frame_ready.store(webview.has_document_frame(), Ordering::Relaxed);
            self.loaded_at = Some(Instant::now());
        }
        if self.presented_during_load || self.frame_ready.load(Ordering::Relaxed) {
            self.navigation_started = None;
            return Some(Ok(()));
        }
        if self.loaded_at.is_some_and(|at| at.elapsed() >= Duration::from_secs(FRAME_TIMEOUT_SECS)) {
            self.navigation_started = None;
            return Some(Err(format!(
                "no frame arrived within {FRAME_TIMEOUT_SECS} seconds"
            )));
        }
        None
    }

    /// Waits in `webview` for its current load to finish and for a frame of it
    /// to arrive. `flags` are what the web view's delegate reports to.
    fn wait_for_load_and_frame(
        &mut self,
        webview: &WebView,
        flags: &TabFlags,
    ) -> Result<(), String> {
        flags.load_complete.store(false, Ordering::Relaxed);
        flags.head_parsed.store(false, Ordering::Relaxed);
        flags.frame_ready.store(false, Ordering::Relaxed);
        let load_timeout_secs = load_timeout_secs();
        self.pump_until(
            || flags.load_complete.load(Ordering::Relaxed),
            Duration::from_secs(load_timeout_secs),
        )
        .map_err(|_| format!("load did not finish within {load_timeout_secs} seconds"))?;
        webview.paint();
        self.pump_until(
            || flags.frame_ready.load(Ordering::Relaxed),
            Duration::from_secs(FRAME_TIMEOUT_SECS),
        )
        .map_err(|_| format!("no frame arrived within {FRAME_TIMEOUT_SECS} seconds"))
    }

    /// How many tabs are open. The first tab has the number 0.
    pub fn tab_count(&self) -> usize {
        1 + self.extra_tabs.len()
    }

    /// Opens `url` in a new tab, waits until it has loaded and its first frame
    /// has arrived, and returns the tab's number. Tabs of one renderer share
    /// the engine's cookies and storage.
    pub fn open_tab(&mut self, url: &str) -> Result<usize, String> {
        let parsed = Url::parse(url).map_err(|e| format!("invalid URL: {e}"))?;
        let flags = Rc::new(TabFlags::new());
        let webview = WebViewBuilder::new(&self.servo, self.rendering_context.clone())
            .delegate(flags.clone())
            .url(parsed)
            .build();
        webview.show();
        self.wait_for_load_and_frame(&webview, &flags)?;
        flags.hidden.set(true);
        webview.hide();
        flags.update_throttle(&webview);
        let number = self.tab_count();
        self.extra_tabs.push(ExtraTab {
            webview,
            flags,
            last_load_failed: false,
        });
        Ok(number)
    }

    /// Loads `url` in the tab with the number `tab`, and waits as `navigate`
    /// does.
    pub fn navigate_tab(&mut self, tab: usize, url: &str) -> Result<(), String> {
        if tab == 0 {
            return self.navigate(url);
        }
        let parsed = Url::parse(url).map_err(|e| format!("invalid URL: {e}"))?;
        let number = tab - 1;
        let Some(extra) = self.extra_tabs.get_mut(number) else {
            return Err(format!("there is no tab {tab}"));
        };
        let flags = extra.flags.clone();
        extra.last_load_failed = false;
        let webview = extra.webview.clone();
        flags.hidden.set(false);
        webview.set_throttled(false);
        webview.load(parsed);
        webview.show();
        let loaded = self.wait_for_load_and_frame(&webview, &flags);
        flags.hidden.set(true);
        webview.hide();
        flags.update_throttle(&webview);
        if loaded
            .as_ref()
            .err()
            .is_some_and(|error| error.starts_with("load did not finish"))
        {
            if let Some(extra) = self.extra_tabs.get_mut(number) {
                extra.last_load_failed = true;
            }
        }
        loaded
    }

    /// Closes the tab with the number `tab`. The first tab cannot be closed.
    pub fn close_tab(&mut self, tab: usize) {
        if tab > 0 && tab <= self.extra_tabs.len() {
            self.extra_tabs.remove(tab - 1);
        }
    }

    /// Evaluates a script in the page of the tab with the number `tab`.
    pub fn evaluate_in_tab(&mut self, tab: usize, script: &str) -> Result<String, String> {
        if tab == 0 {
            return self.evaluate_script_sync(script);
        }
        let Some(extra) = self.extra_tabs.get(tab - 1) else {
            return Err(format!("there is no tab {tab}"));
        };
        if extra.last_load_failed {
            return Err("the last load did not finish".to_string());
        }
        self.evaluate_webview(&extra.webview, script, false)
            .map(js_value_to_string)
    }

    pub fn tick(&self) {
        self.servo.spin_event_loop();
    }

    pub fn has_pending_frame(&self) -> bool {
        self.frame_ready.load(Ordering::Relaxed)
    }

    pub fn animating(&self) -> bool {
        self.webview.as_ref().is_some_and(WebView::animating)
    }

    pub(super) fn set_visible(&self, visible: bool) {
        if self.delegate.hidden.replace(!visible) == !visible {
            return;
        }
        self.frame_ready.store(false, Ordering::Relaxed);
        if let Some(view) = &self.webview {
            if visible {
                view.show();
            } else {
                view.hide();
            }
            self.delegate.update_throttle(view);
        }
    }

    pub(super) fn document_ready(&self) -> bool {
        !self.last_load_failed
            && (self.navigation_started.is_none() || self.head_parsed.load(Ordering::Relaxed))
    }

    pub(super) fn can_present(&self) -> bool {
        !self.delegate.hidden.get() && self.document_ready() && self.has_pending_frame()
    }

    pub(super) fn defer_frame(&self) {
        self.frame_ready.store(true, Ordering::Relaxed);
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        if let Err(error) = self.resize_and_wait(width, height) {
            eprintln!("[rv8] {error}");
        }
    }

    pub(super) fn resize_and_wait(&mut self, width: u32, height: u32) -> Result<(), String> {
        let size = PhysicalSize::new(width.max(1), height.max(1));
        let resized = (self.width, self.height) != (size.width, size.height);
        if !resized && self.rendering_context.size() == size {
            return Ok(());
        }
        self.width = size.width;
        self.height = size.height;
        let Some(webview) = &self.webview else {
            return Ok(());
        };
        // A previous resize may still be waiting for paint after a timeout.
        // Hidden views cannot present until the host shows them again.
        let wait = self.navigation_started.is_none()
            && !self.last_load_failed
            && !self.delegate.hidden.get();
        self.frame_ready.store(false, Ordering::Relaxed);
        webview.resize(size);
        if !self.surface_matches_viewport() {
            return Err(format!("cannot resize rendering surface to {width}x{height}"));
        }
        if wait {
            // Finish this SIZE before accepting another one, even in a burst.
            self.pump_until(
                || self.has_pending_frame() && webview.has_document_frame(),
                Duration::from_millis(250),
            )
            .map_err(|_| format!("timed out waiting for {width}x{height} resize frame"))?;
        }
        Ok(())
    }

    fn surface_matches_viewport(&self) -> bool {
        self.rendering_context.size() == PhysicalSize::new(self.width, self.height)
    }

    /// Forward wheel/trackpad scroll into Servo (device pixels; positive `delta_y` scrolls down).
    pub fn scroll_by(&mut self, delta_x: f32, delta_y: f32) {
        self.scroll_at(
            (self.width as f32 * 0.5).round(),
            (self.height as f32 * 0.5).round(),
            delta_x, delta_y,
        );
    }

    pub fn scroll_at(&mut self, x: f32, y: f32, delta_x: f32, delta_y: f32) {
        let vector = WebViewVector::Device(DeviceVector2D::new(delta_x, delta_y));
        if let Some(webview) = &self.webview {
            webview.notify_scroll_event(Scroll::Delta(vector), WebViewPoint::Device(DevicePoint::new(x, y)));
            self.tick();
        }
    }

    pub fn handle_focus(&mut self, focused: bool) {
        if let Some(webview) = &self.webview {
            if focused {
                webview.focus();
            } else {
                webview.blur();
            }
            self.frame_ready.store(true, Ordering::Relaxed);
            self.tick();
        }
    }

    pub fn go_back(&mut self) {
        if let Some(webview) = self.webview.as_ref().filter(|view| view.can_go_back()) {
            self.wait_for_traversal(webview.go_back(1));
        }
    }

    pub fn go_forward(&mut self) {
        if let Some(webview) = self.webview.as_ref().filter(|view| view.can_go_forward()) {
            self.wait_for_traversal(webview.go_forward(1));
        }
    }

    fn wait_for_traversal(&self, id: TraversalId) {
        // Serialise commands with the history change. Same-document traversals
        // need not paint, so leave any actual new frame to the frame callback.
        let pending = &self.delegate.pending_traversal;
        pending.replace(Some(id));
        if self.pump_until(|| pending.borrow().is_none(), Duration::from_secs(3)).is_err() {
            pending.take();
            log::warn!("Servo history traversal timed out");
        }
    }

    pub(super) fn take_title_change(&self) -> Option<String> {
        self.delegate.title_changed.replace(false).then(|| self.title())
    }

    pub fn handle_mouse_move(&mut self, x: f32, y: f32) {
        use embedder_traits::{InputEvent, MouseMoveEvent, WebViewPoint};
        use servo::DevicePoint;

        if let Some(webview) = &self.webview {
            let point = WebViewPoint::Device(DevicePoint::new(x, y));
            webview.notify_input_event(InputEvent::MouseMove(MouseMoveEvent::new(point)));
            self.tick();
        }
    }

    /// Moves the mouse to a point of the page, then presses and releases the
    /// left button there. The point is in device pixels from the top left.
    pub fn handle_mouse_click_at(&mut self, x: f32, y: f32) {
        if let Err(error) = self.click_and_wait(x, y) {
            eprintln!("[rv8] {error}");
        }
    }

    /// Reports an uncertain outcome if the page does not acknowledge mouse-up.
    pub fn click_and_wait(&mut self, x: f32, y: f32) -> Result<(), String> {
        use embedder_traits::{
            InputEvent, MouseButton, MouseButtonAction, MouseButtonEvent, MouseMoveEvent,
            WebViewPoint,
        };
        use servo::DevicePoint;

        let point = WebViewPoint::Device(DevicePoint::new(x, y));
        if let Some(webview) = &self.webview {
            webview.notify_input_event(InputEvent::MouseMove(MouseMoveEvent::new(point)));
            let button = |action| {
                webview.notify_input_event(InputEvent::MouseButton(MouseButtonEvent::new(
                    action, MouseButton::Left, point,
                )))
            };
            button(MouseButtonAction::Down);
            self.wait_for_input(webview, button(MouseButtonAction::Up), "click")?;
        }
        Ok(())
    }

    /// Wait for the page to handle `id` before a caller reads the result.
    /// An isolated key can run immediately, but queued input needs a frame.
    /// A timeout does not cancel the event. Never resend it automatically.
    fn wait_for_input(&self, webview: &WebView, id: InputEventId, kind: &str) -> Result<(), String> {
        let pending = &self.delegate.pending_input;
        pending.set(Some(id));
        self.tick();
        webview.paint();
        let result = self.pump_until(|| pending.get().is_none(), Duration::from_secs(3));
        pending.set(None);
        result.map_err(|_| format!("{kind} acknowledgement timed out after 3s; outcome uncertain, do not retry automatically"))
    }

    /// Reads what the page draws now: each control and heading with its role,
    /// its name and where it is drawn. A rectangle is in CSS pixels, from the
    /// top left of the viewport. An element outside the viewport, or narrower
    /// or shorter than a pixel, is left out.
    pub fn read_page(&mut self) -> Result<super::page_read::PageRead, String> {
        if let Some(reason) = self.page_unavailable() {
            return Err(reason);
        }
        // A page-initiated load has no host navigation timer. Its body can be
        // missing or only partly parsed until the webview reports completion.
        if self.webview.is_some() && !self.load_complete.load(Ordering::Relaxed) {
            return Err("a load is pending".to_string());
        }
        use crate::js::JsValue;
        let script = format!(
            "({})({}, {})",
            super::page_read::SCRIPT,
            self.width,
            self.height
        );
        let result = self.evaluate_script_value_sync(&script);
        if !self.load_complete.load(Ordering::Relaxed) && self.webview.is_some() {
            return Err("a load is pending".to_string());
        }
        match result? {
            JsValue::String(answer) => super::page_read::parse(&answer, self.width, self.height),
            other => Err(format!("the page read returned {other:?} instead of text")),
        }
    }

    /// Presses and releases a character key.
    pub fn handle_key_press(&mut self, key: &str) {
        if let Err(error) = self.key_press_and_wait(key) {
            eprintln!("[rv8] {error}");
        }
    }

    /// Releases the key even if the page did not acknowledge key-down.
    pub fn key_press_and_wait(&mut self, key: &str) -> Result<(), String> {
        use keyboard_types::{Code, Key, KeyState, KeyboardEvent, Modifiers};
        // Printable input from the embedder uses US physical key positions.
        let mut shift = false;
        let code = match key.as_bytes() {
            [letter] if letter.is_ascii_alphabetic() => {
                shift = letter.is_ascii_uppercase();
                format!("Key{}", letter.to_ascii_uppercase() as char)
                    .parse()
                    .unwrap_or(Code::Unidentified)
            }
            [b'0'..=b'9'] => format!("Digit{key}").parse().unwrap_or(Code::Unidentified),
            b" " => Code::Space,
            [byte] => {
                let pairs = [
                    (b"1!", Code::Digit1),
                    (b"2@", Code::Digit2),
                    (b"3#", Code::Digit3),
                    (b"4$", Code::Digit4),
                    (b"5%", Code::Digit5),
                    (b"6^", Code::Digit6),
                    (b"7&", Code::Digit7),
                    (b"8*", Code::Digit8),
                    (b"9(", Code::Digit9),
                    (b"0)", Code::Digit0),
                    (b"-_", Code::Minus),
                    (b"=+", Code::Equal),
                    (b"[{", Code::BracketLeft),
                    (b"]}", Code::BracketRight),
                    (b"\\|", Code::Backslash),
                    (b";:", Code::Semicolon),
                    (b"'\"", Code::Quote),
                    (b",<", Code::Comma),
                    (b".>", Code::Period),
                    (b"/?", Code::Slash),
                    (b"`~", Code::Backquote),
                ];
                match pairs.into_iter().find(|(pair, _)| pair.contains(byte)) {
                    Some((pair, code)) => {
                        shift = *byte == pair[1];
                        code
                    }
                    None => Code::Unidentified,
                }
            }
            _ => Code::Unidentified,
        };
        let mut modifiers = Modifiers::empty();
        modifiers.set(Modifiers::SHIFT, shift);
        let mut result = Ok(());
        for state in [KeyState::Down, KeyState::Up] {
            let ack = self.key_event_and_wait(KeyboardEvent {
                state,
                key: Key::Character(key.into()),
                code,
                modifiers,
                ..Default::default()
            });
            result = result.and(ack);
        }
        result
    }

    pub fn handle_key_event(&mut self, event: keyboard_types::KeyboardEvent) {
        if let Err(error) = self.key_event_and_wait(event) {
            eprintln!("[rv8] {error}");
        }
    }

    /// Reports an uncertain outcome if the page does not acknowledge this event.
    pub fn key_event_and_wait(&mut self, event: keyboard_types::KeyboardEvent) -> Result<(), String> {
        use embedder_traits::{InputEvent, KeyboardEvent};
        self.input_event_and_wait(InputEvent::Keyboard(KeyboardEvent::new(event)))
    }

    /// Send one native input transition and wait for its own acknowledgement.
    pub fn input_event_and_wait(
        &mut self,
        event: embedder_traits::InputEvent,
    ) -> Result<(), String> {
        if let Some(webview) = &self.webview {
            let kind = match event {
                embedder_traits::InputEvent::Keyboard(_) => "key",
                embedder_traits::InputEvent::MouseMove(_) => "mouse move",
                embedder_traits::InputEvent::MouseButton(_) => "mouse button",
                _ => "input",
            };
            self.wait_for_input(webview, webview.notify_input_event(event), kind)?;
        }
        Ok(())
    }

    #[cfg(all(target_os = "macos", feature = "servo-render"))]
    #[allow(deprecated)]
    pub fn current_surface(&self) -> Option<IOSurface> {
        self.native_surface.as_ref()?.current_surface()
    }

    pub fn title(&self) -> String {
        self.webview
            .as_ref()
            .and_then(|webview| webview.page_title())
            .unwrap_or_default()
    }

    /// Evaluates `script` in the page and returns what it answered, as text.
    pub fn evaluate_script_sync(&mut self, script: &str) -> Result<String, String> {
        self.evaluate_in(script, false)
    }

    /// Run once in the actual page realm, including when the result is undefined.
    pub fn evaluate_in_page_scope(&mut self, script: &str) -> Result<String, String> {
        self.evaluate_script_sync(script)
    }

    /// Evaluates `script` in the world of the host of the page and returns
    /// what it answered, as text. The script uses the objects of the page, and
    /// the variables it stores are invisible to the page's own scripts.
    pub fn evaluate_in_host_world(&mut self, script: &str) -> Result<String, String> {
        self.evaluate_in(script, true)
    }

    fn evaluate_in(&mut self, script: &str, host_world: bool) -> Result<String, String> {
        self.evaluate_current(script, host_world)
            .map(js_value_to_string)
    }

    pub fn evaluate_script_value_sync(&mut self, script: &str) -> Result<JsValue, String> {
        self.evaluate_current(script, false)
            .map(js_value_from_embedder)
    }

    fn evaluate_current(&self, script: &str, host_world: bool) -> Result<JSValue, String> {
        if let Some(reason) = self.page_unavailable() {
            return Err(reason);
        }
        let Some(webview) = &self.webview else {
            return Err("JavaScript evaluation requested before navigation".to_string());
        };
        self.evaluate_webview(webview, script, host_world)
    }

    fn evaluate_webview(&self, webview: &WebView, script: &str, host_world: bool) -> Result<JSValue, String> {
        let reply = Rc::new(Cell::new(None));
        let slot = reply.clone();
        let done = move |result| slot.set(Some(result));
        if host_world {
            webview.evaluate_javascript_in_host_world(script, done);
        } else {
            webview.evaluate_javascript(script, done);
        }
        let deadline = Instant::now() + Duration::from_secs(30);
        loop {
            self.servo.spin_event_loop();
            if let Some(result) = reply.take() {
                return result.map_err(|err| match err {
                    embedder_traits::JavaScriptEvaluationError::WebViewNotReady => "a load is pending".to_string(),
                    _ => format!("JavaScript evaluation failed: {err:?}"),
                });
            }
            if Rc::strong_count(&reply) == 1 {
                return Err("JavaScript evaluation failed: channel disconnected".to_string());
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() || self.servo_wake.recv_timeout(remaining).is_err() {
                return Err("JavaScript evaluation timed out".to_string());
            }
        }
    }

    pub fn capture_frame(&mut self, generation: u64) -> Option<RenderFrame> {
        self.capture_frame_into(generation, Vec::new())
    }

    /// Capture for an RGBA consumer such as a PNG encoder. The native macOS
    /// surface uses BGRA for presentation; the software fallback already reads RGBA.
    pub fn capture_rgba_frame(&mut self, generation: u64) -> Option<RenderFrame> {
        let mut frame = self.capture_frame(generation)?;
        #[cfg(all(target_os = "macos", feature = "servo-render"))]
        if self.native_surface.is_some() {
            for pixel in frame.pixels.chunks_exact_mut(4) {
                pixel.swap(0, 2);
            }
        }
        Some(frame)
    }

    pub(super) fn capture_frame_into(
        &mut self,
        generation: u64,
        pixels: Vec<u8>,
    ) -> Option<RenderFrame> {
        if self.delegate.hidden.get() {
            return None;
        }
        let min_interval = Duration::from_millis(33);
        let pending = self.frame_ready.load(Ordering::Relaxed);
        if !pending && self.last_capture.elapsed() < min_interval {
            return None;
        }

        if pending {
            self.tick();
        } else {
            self.pump_for(Duration::from_millis(8));
        }
        let webview = self.webview.as_ref()?;
        if !self.frame_ready.load(Ordering::Relaxed) {
            webview.paint();
        }
        // Focus and writer retries can also mark a frame pending.
        if !webview.has_document_frame() {
            self.frame_ready.store(false, Ordering::Relaxed);
            return None;
        }
        self.read_pixels(generation, pixels)
    }

    fn read_pixels(&mut self, generation: u64, _pixels: Vec<u8>) -> Option<RenderFrame> {
        if !self.surface_matches_viewport() {
            self.frame_ready.store(false, Ordering::Relaxed);
            return None;
        }
        let rect = DeviceIntRect::from_origin_and_size(
            DeviceIntPoint::zero(),
            DeviceIntSize::new(self.width as i32, self.height as i32),
        );
        #[cfg(all(target_os = "macos", feature = "servo-render"))]
        let image = match &self.native_surface {
            Some(surface) => surface.read_into(rect, _pixels),
            None => self.rendering_context.read_to_image(rect),
        }?;
        #[cfg(not(all(target_os = "macos", feature = "servo-render")))]
        let image = self.rendering_context.read_to_image(rect)?;

        if image.dimensions() != (self.width, self.height) {
            return None;
        }
        self.frame_ready.store(false, Ordering::Relaxed);
        self.last_capture = Instant::now();
        self.presented_during_load = self.navigation_started.is_some();
        Some(RenderFrame {
            id: generation,
            width: self.width,
            height: self.height,
            pixels: image.into_raw(),
            scroll_x: 0.0,
            scroll_y: 0.0,
        })
    }

    fn pump_until(&self, done: impl Fn() -> bool, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        while !done() {
            self.tick();
            if done() {
                break;
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() || self.servo_wake.recv_timeout(remaining).is_err() {
                return Err("Servo navigation timed out".to_string());
            }
        }
        Ok(())
    }

    fn pump_for(&self, duration: Duration) {
        let deadline = Instant::now() + duration;
        while Instant::now() < deadline {
            self.tick();
            let _ = self.servo_wake.recv_timeout(deadline.saturating_duration_since(Instant::now()));
        }
    }

}

fn js_value_to_string(value: JSValue) -> String {
    match value {
        JSValue::Undefined => "undefined".to_string(),
        JSValue::Null => "null".to_string(),
        JSValue::Boolean(v) => v.to_string(),
        JSValue::Number(n) => n.to_string(),
        JSValue::String(s) => s,
        JSValue::Element(_)
        | JSValue::ShadowRoot(_)
        | JSValue::Frame(_)
        | JSValue::Window(_)
        | JSValue::Object(_)
        | JSValue::Array(_) => "[object]".to_string(),
    }
}

fn js_value_from_embedder(value: JSValue) -> JsValue {
    match value {
        JSValue::Undefined => JsValue::Undefined,
        JSValue::Null => JsValue::Null,
        JSValue::Boolean(v) => JsValue::Boolean(v),
        JSValue::Number(n) => JsValue::Number(n),
        JSValue::String(s) => JsValue::String(s),
        JSValue::Element(_)
        | JSValue::ShadowRoot(_)
        | JSValue::Frame(_)
        | JSValue::Window(_)
        | JSValue::Object(_) => JsValue::Object,
        JSValue::Array(_) => JsValue::Array,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The name the test harness uses for a test function in this module.
    /// `module_path!` starts with the crate name, which test names leave out.
    fn harness_test_name(function: &str) -> String {
        let module = module_path!();
        let module = module.split_once("::").map_or(module, |(_, path)| path);
        format!("{module}::{function}")
    }

    // ponytail: one Servo process init per test binary — Servo opts panic on second ServoBuilder.
    #[test]
    fn test_servo_host_navigate() {
        let exe = std::env::current_exe().expect("current exe");
        if let Ok(mode) = std::env::var("RV8_CHILD_TEST") {
            let (tx, mut updates) = tokio::sync::mpsc::channel(1);
            let host = if mode == "presenter" {
                ServoHost::launch_presenter(800, 600, tx)
            } else {
                ServoHost::launch(800, 600)
            }.expect("launch servo host");
            let result = host
                .navigate("data:text/html,<html><head><title>RV8%20IPC</title></head><body><h1>Hello%20IPC</h1></body></html>")
                .expect("navigate");
            assert_eq!(result.title, "RV8 IPC");
            if mode == "presenter" {
                assert!(result.frame.is_none());
                let deadline = Instant::now() + Duration::from_secs(5);
                while updates.try_recv().is_err() {
                    assert!(Instant::now() < deadline, "missing frame notification");
                    thread::sleep(Duration::from_millis(10));
                }
                #[cfg(target_os = "macos")]
                assert!(host.current_surface().unwrap().is_some());
                let frame = host.capture_frame().unwrap().expect("software readback");
                assert_eq!(frame.pixels.len(), 800 * 600 * 4);
            } else {
                assert!(result.frame.is_some());
            }
            // The process exits here, before the harness prints its summary, so
            // report that the check above ran.
            println!("servo host navigate check passed");
            std::process::exit(0);
        }
        for mode in ["snapshot", "presenter"] {
            let output = std::process::Command::new(exe.clone())
                .arg(harness_test_name("test_servo_host_navigate"))
                .args(["--exact", "--nocapture"])
                .env("RV8_CHILD_TEST", mode)
                .output()
                .expect("spawn child test");
            let stdout = String::from_utf8_lossy(&output.stdout);
            // A child that matches no test exits successfully without checking anything.
            assert!(
                stdout.contains("servo host navigate check passed"),
                "child ran no check: {:?}\nstdout: {stdout}\nstderr: {}",
                output.status,
                String::from_utf8_lossy(&output.stderr)
            );
        }
    }

    fn is_box_pixel(pixel: &[u8]) -> bool {
        // One bright colour channel and two dark ones, in any channel order,
        // so the check does not depend on whether frames are RGBA or BGRA.
        // Only the test box's colour matches; the page is otherwise black on
        // white.
        let colour = &pixel[..3];
        let bright = colour.iter().filter(|c| **c > 150).count();
        let dark = colour.iter().filter(|c| **c < 110).count();
        bright == 1 && dark == 2
    }

    fn box_pixels(frame: &RenderFrame) -> usize {
        frame
            .pixels
            .chunks_exact(4)
            .filter(|pixel| is_box_pixel(pixel))
            .count()
    }

    /// Load a page whose own script creates an element and returns how many
    /// box-coloured pixels the frame holds. The page is blank white until its
    /// script adds the box, so those pixels can only come from the created
    /// element.
    fn created_element_box_pixels() -> Result<usize, String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        // A `data:` address is not percent-decoded, so the page has no spaces or
        // `#` characters in it.
        let page = "<html><head><style>html,body{margin:0;background:white}body>div{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><script>box=document.createElement('div');box.id='created';box.textContent='created-by-page-script';document.body.appendChild(box);</script></body></html>";
        renderer.navigate(&format!("data:text/html,{page}"))?;
        wait_for_box_pixels(&mut renderer, |pixels| pixels > 0)
    }

    /// Keep capturing frames until the count of box-coloured pixels satisfies
    /// `ready`. Layout and paint of a change follow on other threads, so a
    /// change made by script is not in the next frame. Returns 0 after ten
    /// seconds.
    fn wait_for_box_pixels(
        renderer: &mut ServoRenderer,
        ready: impl Fn(usize) -> bool,
    ) -> Result<usize, String> {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        let mut generation = 1;
        loop {
            if let Some(frame) = renderer.capture_frame(generation) {
                generation += 1;
                let pixels = box_pixels(&frame);
                if ready(pixels) {
                    return Ok(pixels);
                }
            }
            if std::time::Instant::now() >= deadline {
                return Ok(0);
            }
            renderer.tick();
        }
    }

    /// Fails with a message when the page answered something other than
    /// `expected`.
    fn expect_page_value(actual: String, expected: &str, what: &str) -> Result<(), String> {
        if actual == expected {
            return Ok(());
        }
        Err(format!("{what}: expected {expected:?}, got {actual:?}"))
    }

    /// Pumps the engine until a script on the page returns `expected`, and
    /// fails with the last other value after three seconds. Input reaches the
    /// page through other threads, so its effect is not in the next spin.
    fn wait_for_page_value(
        renderer: &mut ServoRenderer,
        script: &str,
        expected: &str,
        what: &str,
    ) -> Result<(), String> {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
        let mut actual = String::new();
        loop {
            renderer.tick();
            actual = renderer.evaluate_script_sync(script)?;
            if actual == expected {
                return Ok(());
            }
            if std::time::Instant::now() >= deadline {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        Err(format!(
            "{what}: expected {expected:?} after waiting, got {actual:?}"
        ))
    }

    /// A real click and real key presses reach the page: its own listeners
    /// run, its default actions happen, and only trusted input activates it.
    fn real_input_reaches_page() -> Result<(), String> {
        // `#` starts the fragment of a URL, so the id selector is written as `%23`.
        let page = "<html><head><style>html,body{margin:0;background:white}%23box{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><div id='box'>box</div><input id='field' style='position:absolute;left:300px;top:20px;width:200px'><script>window.__log=[];var box=document.getElementById('box');box.addEventListener('mousedown',function(){window.__log.push('down')});box.addEventListener('click',function(e){window.__log.push('click '+(e.clientX|0)+','+(e.clientY|0))});var field=document.getElementById('field');field.addEventListener('keydown',function(e){window.__log.push('key '+e.key)});</script></body></html>";
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let log = "window.__log.join('|')";
        expect_page_value(
            renderer.evaluate_script_sync(
                "(() => {
                    const getter = Object.getOwnPropertyDescriptor(window, 'document').get;
                    if (getter.call(window) !== document) return false;
                    try { getter.call(Object.getPrototypeOf(window)); }
                    catch (e) { return e instanceof TypeError; }
                    return false;
                })()",
            )?,
            "true",
            "Window getter rejects its prototype as a receiver",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(
                r#"(() => {
                    const form = document.createElement('form');
                    form.marker = 'form';
                    document.marker = 'document';
                    const buttons = [0, 1].map(i => {
                        const button = form.appendChild(document.createElement('button'));
                        button.id = 'b' + i;
                        button.event = 'shadow';
                        button.setAttribute('onclick', `"use strict"; this.ran = [id, marker, event.type].join(':')`);
                        return button;
                    });
                    const [a, b] = buttons;
                    const first = a.onclick, second = b.onclick;
                    if (a.ran || b.ran || first === second || first !== a.onclick) return false;
                    a.marker = 'element';
                    b.click();
                    a.click();
                    delete document.marker;
                    return a.ran === 'b0:element:click' && b.ran === 'b1:form:click';
                })()"#,
            )?,
            "true",
            "strict inline handlers run only on dispatch and keep separate element scopes",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(
                "(() => {
                    const button = document.createElement('button');
                    let errors = 0;
                    window.onerror = () => { errors++; button.onclick = () => 42; return true; };
                    try {
                        button.setAttribute('onclick', '}');
                        if (errors || button.onclick !== null || button.onclick() !== 42) return false;
                        button.setAttribute('onclick', '}');
                        button.click();
                        return errors === 2 && button.onclick() === 42;
                    } finally { window.onerror = null; }
                })()",
            )?,
            "true",
            "syntax error reporting can replace the handler during a read or dispatch",
        )?;
        let activation =
            "[navigator.userActivation.isActive,navigator.userActivation.hasBeenActive].join('|')";
        expect_page_value(
            renderer.evaluate_script_sync(activation)?,
            "false|false",
            "user activation before input",
        )?;
        renderer.evaluate_script_sync("document.getElementById('box').click()")?;
        expect_page_value(
            renderer.evaluate_script_sync(log)?,
            "click 0,0",
            "the page's log after a synthetic click",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(activation)?,
            "false|false",
            "user activation after a synthetic click",
        )?;
        renderer.evaluate_script_sync(
            "window.__log=[];document.getElementById('box').addEventListener('click',function(e){window.__trustedClick=e.isTrusted})",
        )?;

        // The box fills the top left 240 by 160 pixels of the page.
        renderer.handle_mouse_click_at(120.0, 80.0);
        wait_for_page_value(
            &mut renderer,
            log,
            "down|click 120,80",
            "the page's log after a click on its box",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync("String(window.__trustedClick)")?,
            "true",
            "the real click's trusted flag",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(activation)?,
            "true|true",
            "user activation after a real click",
        )?;

        // A click on the input focuses it, and keys then type into it.
        renderer.handle_mouse_click_at(350.0, 25.0);
        wait_for_page_value(
            &mut renderer,
            "document.activeElement.id",
            "field",
            "the focused element after a click on the input",
        )?;
        renderer.evaluate_script_sync(
            "window.codes = []; field.onkeydown = field.onkeyup = e => codes.push(e.code)",
        )?;
        for key in ["h", "i"] {
            renderer.handle_key_press(key);
        }
        wait_for_page_value(
            &mut renderer,
            "window.field.value",
            "hi",
            "the input's value after two keys",
        )?;
        wait_for_page_value(
            &mut renderer,
            "codes.join('|')",
            "KeyH|KeyH|KeyI|KeyI",
            "the physical codes for keydown and keyup",
        )?;
        wait_for_page_value(
            &mut renderer,
            log,
            "down|click 120,80|key h|key i",
            "the page's log after two keys",
        )?;

        renderer.evaluate_script_sync(
            "codes = []; field.onkeydown = field.onkeyup = e => codes.push(e.code + ':' + e.shiftKey)",
        )?;
        for key in ["@", ".", "?"] {
            renderer.key_press_and_wait(key)?;
        }
        wait_for_page_value(
            &mut renderer,
            "field.value + '|' + codes.join('|')",
            "hi@.?|Digit2:true|Digit2:true|Period:false|Period:false|Slash:true|Slash:true",
            "typed punctuation retains its text, physical key and Shift state",
        )?;

        for tag in ["input", "textarea"] {
            renderer.evaluate_script_sync(&format!(
                "window.control = document.createElement('{tag}');
                 control.setAttribute('minlength', '3');
                 document.body.appendChild(control);
                 control.focus()"
            ))?;
            wait_for_page_value(
                &mut renderer,
                "document.activeElement === window.control",
                "true",
                &format!("focus on the {tag}"),
            )?;
            renderer.handle_key_press("a");
            wait_for_page_value(
                &mut renderer,
                "[control.value, control.validity.tooShort].join('|')",
                "a|true",
                &format!("{tag} minlength after one typed letter"),
            )?;
            expect_page_value(
                renderer.evaluate_script_sync(
                    "control.setSelectionRange(0, 1);
                     control.setCustomValidity('keep');
                     var wasTooShort = control.validity.tooShort;
                     control.value = control.value;
                     [wasTooShort, control.value, control.validity.tooShort,
                      control.selectionStart, control.selectionEnd,
                      control.validity.customError, control.validationMessage].join('|')",
                )?,
                "true|a|false|0|1|true|keep",
                &format!("{tag} validity and selection after assigning the same value"),
            )?;
            expect_page_value(
                renderer.evaluate_script_sync(
                    "(() => {
                        const log = [];
                        const record = e => log.push(e.type, e.isTrusted, e.target.matches(':user-invalid'));
                        document.body.addEventListener('change', record);
                        control.onblur = () => log.push('blur');
                        control.blur();
                        control.focus();
                        control.value = 'script only';
                        control.blur();
                        document.body.removeEventListener('change', record);
                        return log.join('|');
                    })()",
                )?,
                "change|true|true|blur|blur",
                &format!("{tag} commits only user edits before blur"),
            )?;
        }
        expect_page_value(
            renderer.evaluate_script_sync(
                "(() => {
                    const form = document.createElement('form');
                    form.innerHTML = '<input required><textarea></textarea><select><option>x</option></select>';
                    document.body.append(form);
                    const input = form.firstChild;
                    const touched = () => form.querySelectorAll(':user-valid, :user-invalid').length;
                    input.focus(); input.value = ''; input.blur();
                    if (form.checkValidity() || touched()) return false;
                    let duringInvalid = false;
                    input.oninvalid = e => {
                        e.preventDefault();
                        duringInvalid = input.matches(':user-invalid') && touched() === 3;
                    };
                    form.requestSubmit();
                    if (!duringInvalid) return false;
                    input.disabled = true;
                    if (touched() !== 2) return false;
                    input.disabled = false;
                    form.onreset = e => e.preventDefault();
                    form.reset();
                    if (touched() !== 3) return false;
                    form.onreset = null;
                    form.reset();
                    return touched() === 0;
                })()",
            )?,
            "true",
            "submission establishes user validity until a non-canceled reset",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(
                "(() => {
                    const input = document.createElement('input');
                    document.body.append(input);
                    input.pattern = 'abc';
                    input.value = 'abc';
                    input.setRangeText('x', 0, 3, 'select');
                    const invalid = input.matches(':invalid') && input.validity.patternMismatch;
                    input.setRangeText('abc');
                    return [invalid, input.value, input.matches(':valid')].join('|');
                })()",
            )?,
            "true|abc|true",
            "range replacements refresh validity before returning",
        )?;
        renderer.evaluate_script_sync(
            "window.dateField = document.createElement('input');
             dateField.type = 'date';
             dateField.value = '2024-01-31';
             document.body.append(dateField);
             dateField.focus()",
        )?;
        renderer.handle_key_press("2");
        wait_for_page_value(
            &mut renderer,
            "dateField.value === '' && dateField.validity.badInput",
            "true",
            "February 31 stays in the editor without becoming an HTML date",
        )?;
        renderer.evaluate_script_sync("dateField.value = '2028-03-29'")?;
        renderer.handle_key_press("2");
        wait_for_page_value(
            &mut renderer,
            "[dateField.value, dateField.validity.badInput].join('|')",
            "2028-02-29|false",
            "a script assignment replaces the previous date segments",
        )?;
        // Each blur redirects focus to a field that immediately hides itself.
        // A single redirect can settle during the frame before keydown.
        renderer.evaluate_script_sync(
            "window.fields = Array.from({length: 6}, () =>
                 document.body.appendChild(document.createElement('input')));
             fields.slice(0, -1).forEach((field, i) => {
                 field.onfocus = () => { field.hidden = true };
                 field.onblur = () => fields[i + 1].focus();
             });
             fields[0].focus()",
        )?;
        renderer.key_press_and_wait("x")?;
        expect_page_value(
            renderer.evaluate_script_sync(
                "fields.every(field => field.value === (field.hidden ? '' : 'x'))",
            )?,
            "true",
            "only the visible destination receives the key after blur redirects focus",
        )?;
        renderer.evaluate_script_sync("window.clicks = 0; box.onclick = e => { if (e.isTrusted) clicks++ }")?;
        for x in 1..=10 {
            renderer.handle_mouse_move(x as f32, 20.);
            renderer.handle_mouse_click_at(x as f32, 20.);
            expect_page_value(
                renderer.evaluate_script_sync("window.clicks")?,
                &x.to_string(),
                "a move or button-down acknowledgement cannot finish a click",
            )?;
        }

        renderer.navigate(
            "data:text/html,<div inert><button>Target</button></div>\
             <script>window.hits=0;document.querySelector('button').onclick=e=>{if(e.isTrusted)hits++}</script>",
        )?;
        for (setup, expected) in [("", "false|0"), ("b.parentNode.removeAttribute('inert');", "true|1")] {
            renderer.evaluate_script_sync(&format!(
                "var b=document.querySelector('button'); {setup} b.focus(); window.focused=document.activeElement===b; b.blur()"
            ))?;
            let read = renderer.read_page()?;
            let [button] = read.items.as_slice() else {
                return Err("the visible button must remain in READ".into());
            };
            let x = (button.x + button.width / 2.0) as f32;
            let y = (button.y + button.height / 2.0) as f32;
            renderer.click_and_wait(x, y)?;
            expect_page_value(
                renderer.evaluate_script_sync("[window.focused, window.hits].join('|')")?,
                expected,
                "inert blocks focus and trusted clicks only until removed",
            )?;
        }

        // Build the nested select outside the outer select's parser context.
        expect_page_value(
            renderer.evaluate_script_sync(
                r#"(() => {
                    const select = document.body.appendChild(document.createElement('select'));
                    const wrap = document.createElement('div');
                    wrap.innerHTML = '<option disabled>Blocked</option><optgroup disabled><option>ByGroup</option></optgroup>' +
                        '<select><option>Beta</option></select><option>Bravo</option><option>Blue</option><option>Zulu</option>';
                    select.appendChild(wrap);
                    select.value = 'Zulu';
                    window.selectLog = [];
                    for (const type of ['keydown', 'input', 'change']) {
                        select.addEventListener(type, e => selectLog.push([e.type, e.isTrusted, select.value].join(':')));
                    }
                    select.focus();
                    return [select.length, select.selectedIndex, select.value].join('|');
                })()"#,
            )?,
            "5|4|Zulu",
            "the outer select excludes the nested option",
        )?;
        let mut expected = Vec::new();
        for (from, to) in [("Zulu", "Bravo"), ("Bravo", "Blue"), ("Blue", "Bravo")] {
            renderer.key_press_and_wait("b")?;
            expected.push(format!("keydown:true:{from}|input:true:{to}|change:true:{to}"));
            wait_for_page_value(
                &mut renderer,
                "selectLog.join('|')",
                &expected.join("|"),
                "trusted typeahead wraps and cycles through enabled options",
            )?;
        }
        Ok(())
    }

    #[test]
    fn real_input_reaches_the_page() {
        let exe = std::env::current_exe().expect("current exe");
        if std::env::var_os("RV8_CHILD_TEST_INPUT").is_some() {
            let code = match real_input_reaches_page() {
                Ok(()) => {
                    println!("input check passed");
                    0
                }
                Err(error) => {
                    eprintln!("input check failed: {error}");
                    1
                }
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child.
        // The child must report that it ran its check, because a child that
        // matches no test exits successfully without checking anything.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("real_input_reaches_the_page"))
            .args(["--exact", "--nocapture"])
            .env("RV8_CHILD_TEST_INPUT", "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("input check passed"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// A server that signs a visitor in at `/sign-in` and greets a signed-in
    /// visitor at `/home` with "Welcome back". Anyone else is asked to sign in.
    fn start_sign_in_server() -> (std::net::SocketAddr, std::thread::JoinHandle<()>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind the sign-in server");
        let address = listener.local_addr().expect("local address");
        let handle = std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else {
                    break;
                };
                let mut request = Vec::new();
                let mut buffer = [0u8; 4096];
                while !request.windows(4).any(|bytes| bytes == b"\r\n\r\n") {
                    let Ok(read) = stream.read(&mut buffer) else {
                        break;
                    };
                    if read == 0 {
                        break;
                    }
                    request.extend_from_slice(&buffer[..read]);
                }
                let request = String::from_utf8_lossy(&request).to_ascii_lowercase();
                let path = request.split_whitespace().nth(1).unwrap_or("/").to_string();
                let signed_in = request.contains("cookie: rover_session=s3cret");
                let (cookie, title) = match path.as_str() {
                    "/sign-in" => ("Set-Cookie: rover_session=s3cret; Path=/\r\n", "Signed in"),
                    "/home" if signed_in => ("", "Welcome back"),
                    _ => ("", "Please sign in"),
                };
                let body = format!(
                    "<html><head><title>{title}</title></head><body><h1>{title}</h1></body></html>"
                );
                let _ = write!(
                    stream,
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\n{cookie}Connection: close\r\n\r\n{body}",
                    body.len()
                );
            }
        });
        (address, handle)
    }

    /// Tabs are open at once, and a sign-in made in one is kept in the others.
    fn tabs_keep_sign_in() -> Result<(), String> {
        let (address, server) = start_sign_in_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/sign-in"))?;
        let title = |renderer: &mut ServoRenderer, tab: usize| {
            renderer.evaluate_in_tab(tab, "document.title")
        };
        expect_page_value(
            title(&mut renderer, 0)?,
            "Signed in",
            "the first tab after signing in",
        )?;
        let accessor = "Object.getOwnPropertyDescriptor(Element.prototype, 'id')";
        renderer.evaluate_in_tab(0, &format!("{accessor}.get.marker = 'first'"))?;

        // The second tab opens while the first one stays open, and it is signed in too.
        let second = renderer.open_tab(&format!("http://{address}/home"))?;
        if renderer.tab_count() != 2 {
            return Err(format!("{} tabs are open, not 2", renderer.tab_count()));
        }
        expect_page_value(
            renderer.evaluate_in_tab(second, &format!(r#"(() => {{
                const {{get, set}} = {accessor};
                const node = document.createElement('div');
                delete Element.prototype.id;
                set.call(node, 'second');
                return [get.marker, get.name, set.name, get.length, set.length, get.call(node)].join(':');
            }})()"#))?,
            ":get id:set id:0:1:second",
            "a fresh tab has independent accessors that remain callable after deletion",
        )?;
        expect_page_value(
            renderer.evaluate_in_tab(0, &format!("{accessor}.get.marker"))?,
            "first",
            "the original tab retains its own accessor",
        )?;
        expect_page_value(
            title(&mut renderer, second)?,
            "Welcome back",
            "the second tab's page",
        )?;
        expect_page_value(
            title(&mut renderer, 0)?,
            "Signed in",
            "the first tab after a second one opened",
        )?;
        let third = renderer.open_tab(&format!("http://{address}/home"))?;
        expect_page_value(
            title(&mut renderer, third)?,
            "Welcome back",
            "the third tab's page",
        )?;
        renderer.close_tab(second);
        if renderer.tab_count() != 2 {
            return Err(format!(
                "{} tabs are open after closing one, not 2",
                renderer.tab_count()
            ));
        }
        drop(server);
        Ok(())
    }

    #[test]
    fn tabs_keep_sign_in_in_each_tab() {
        let exe = std::env::current_exe().expect("current exe");
        if std::env::var_os("RV8_CHILD_TEST_TABS").is_some() {
            let code = match tabs_keep_sign_in() {
                Ok(()) => {
                    println!("tabs check passed");
                    0
                }
                Err(error) => {
                    eprintln!("tabs check failed: {error}");
                    1
                }
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child.
        // The child must report that it ran its check, because a child that
        // matches no test exits successfully without checking anything.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("tabs_keep_sign_in_in_each_tab"))
            .args(["--exact", "--nocapture"])
            .env("RV8_CHILD_TEST_TABS", "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("tabs check passed"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// The page read lists a page's controls with their role, their name and
    /// their rectangle, and each rectangle matches the frame.
    fn page_read_matches_frame() -> Result<(), String> {
        // `#` starts the fragment of a URL, so the id selectors are written as `%23`.
        let page = "<html><head><title>Read</title><style>html,body{margin:0;background:white}a%23one{display:block;box-sizing:border-box;position:absolute;left:10px;top:10px;width:200px;height:40px;background:rgb(1,2,3);color:white;font:16px sans-serif;text-decoration:none}button%23two{position:absolute;left:10px;top:60px;width:200px;height:40px;box-sizing:border-box;padding:0;background:rgb(4,5,6);color:white;border:0;font:16px sans-serif}input%23three{box-sizing:border-box;position:absolute;left:10px;top:110px;width:200px;height:30px;background:white;border:1px solid black}</style></head><body><a id='one' href='/x'>First link</a><button id='two'>Press me</button><input id='three' aria-label='Name'></body></html>";
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let read = renderer.read_page()?;
        if read.title != "Read" || read.width != 800 || read.height != 600 {
            return Err(format!("the read starts with {read:?}"));
        }
        let items: Vec<(String, String, String, [f64; 4], String)> = read
            .items
            .iter()
            .map(|item| {
                (
                    item.role.clone(),
                    item.name.clone(),
                    item.tag.clone(),
                    [item.x, item.y, item.width, item.height],
                    item.path.clone(),
                )
            })
            .collect();
        let expected = [
            ("link", "First link", "a", [10.0, 10.0, 200.0, 40.0], "a:1"),
            (
                "button",
                "Press me",
                "button",
                [10.0, 60.0, 200.0, 40.0],
                "button:1",
            ),
            (
                "textbox",
                "Name",
                "input",
                [10.0, 110.0, 200.0, 30.0],
                "input:1",
            ),
        ];
        for (role, name, tag, rect, path) in expected {
            let wanted = (
                role.to_string(),
                name.to_string(),
                tag.to_string(),
                rect,
                path.to_string(),
            );
            if !items.contains(&wanted) {
                return Err(format!(
                    "the read has no {role} {wanted:?}. It has {items:?}"
                ));
            }
        }
        if read.items.len() != expected.len() {
            return Err(format!(
                "the read lists more than the page's controls: {read:?}"
            ));
        }

        // An encoder must see the CSS colours in RGBA order on either rendering path.
        let frame = renderer.capture_rgba_frame(1).ok_or("no frame of the page")?;
        if frame.width != 800 || frame.height != 600 {
            return Err(format!("the frame is {} by {}", frame.width, frame.height));
        }
        let pixel = |x: usize, y: usize| -> Option<[u8; 3]> {
            let at = (y * frame.width as usize + x) * 4;
            frame.pixels.get(at..at + 3).map(|px| [px[0], px[1], px[2]])
        };
        for (x, y, colour, what) in [
            (190, 30, [1, 2, 3], "inside the link"),
            (209, 30, [1, 2, 3], "at the right edge of the link"),
            (210, 30, [255, 255, 255], "just right of the link"),
            (190, 80, [4, 5, 6], "inside the button"),
            (205, 95, [4, 5, 6], "near the bottom right of the button"),
            (190, 125, [255, 255, 255], "inside the input"),
        ] {
            match pixel(x, y) {
                Some(found) if found == colour => {}
                other => {
                    return Err(format!(
                        "the pixel at {x},{y} {what} is {other:?}, not {colour:?}"
                    ));
                }
            }
        }

        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>body{margin:0}",
            "meter,progress{display:block;width:200px;height:20px;border:0}</style>",
            "<meter min='1' max='3' value='1'></meter><progress max='4' value='1'></progress>",
            "<script>document.querySelector('meter').value=2;",
            "document.querySelector('progress').value=3</script>"
        ))?;
        let frame = renderer.capture_frame(2).ok_or("no gauge frame")?;
        for (y, boundary) in [(10, 100), (30, 150)] {
            let green = |x: usize| {
                let at = (y * frame.width as usize + x) * 4;
                let px = &frame.pixels[at..at + 3];
                px[1] > px[0] && px[1] > px[2]
            };
            if !green(boundary - 2) || green(boundary + 2) {
                return Err(format!("expected the fill at y={y} to end at x={boundary}"));
            }
        }
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><progress aria-label=Upload></progress>",
            "<progress aria-label=Upload value=0></progress><meter aria-label=Disk max=9 value=2></meter>",
            "<meter hidden aria-label=Hidden></meter><meter role=slider aria-label=Rating></meter>",
            "<input type=range disabled aria-label=Volume value=42>",
            "<progress role=progressbar>Private</progress><h2>Usage<meter>Private</meter></h2>",
            "<div role=meter aria-valuenow=12>Queue<span hidden>Private</span></div>"
        ))?;
        let read = renderer.read_page()?;
        let gauges: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(gauges, [
            ("progressbar", "Upload"), ("progressbar", "Upload"), ("meter", "Disk"),
            ("slider", "Rating"), ("slider", "Volume"), ("progressbar", ""),
            ("heading", ""), ("meter", ""), ("meter", "Queue"),
        ]);
        renderer.evaluate_script_sync(concat!(
            "document.querySelector('progress').value=0;document.querySelector('meter').value=7;",
            "document.querySelector('div').setAttribute('aria-valuenow','83')"
        ))?;
        assert_eq!(renderer.read_page()?.items, read.items);
        renderer.evaluate_script_sync("document.querySelector('progress').setAttribute('aria-label','Sent')")?;
        assert_eq!(renderer.read_page()?.items[0].name, "Sent");
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<label for=p>Upload</label><progress id=p>Private</progress>
                <label>Disk <meter value=0.5>Private</meter><span>Private</span></label>
                <span id=t>Queue</span><meter aria-labelledby=t aria-label=Other></meter>
                <label hidden for=q>Private</label><progress id=q></progress>
                <div aria-hidden=true><meter aria-label=Hidden></meter></div>`;
        })()"#)?;
        let read = renderer.read_page()?;
        let gauges: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(gauges, [
            ("progressbar", "Upload"), ("meter", "Disk"), ("meter", "Queue"), ("progressbar", ""),
        ]);
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>meter,progress,button{position:fixed;top:0;left:0}</style>' +
                '<progress></progress><meter></meter>'.repeat(250) + '<button>Save</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[498].path, "progress:250");
        assert_eq!(read.items[499].name, "Save");
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>img{width:18px;height:18px}</style>",
            "<button> <img alt='Archive'> </button><button><img alt='Delete'></button>",
            "<button aria-label='Save'><img alt='Disk'></button>",
            "<button><img aria-hidden='true' alt='Hidden'></button>",
            "<button><img style='display:none' alt='Invisible'></button>",
            "<div role=button><img alt=Pin></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read
            .items
            .iter()
            .filter(|item| item.role == "button")
            .map(|item| item.name.as_str())
            .collect();
        assert_eq!(names, ["Archive", "Delete", "Save", "", "", "Pin"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>a,img{display:inline-block;width:64px;height:24px}</style>",
            "<a href='/'> <img alt='Rover  home'> </a><a href='/cart'><img aria-label='View cart' alt=Bag></a>",
            "<a href='/' aria-label=Start><img alt=Logo></a><a href='/'>Help<img alt=Info></a>",
            "<a href='/'><img alt=''></a><a href='/'><img aria-hidden=true alt=Hidden></a>",
            "<a href='/'><img style='visibility:hidden' alt=Invisible></a><a href='/'><img alt=A><span></span></a>",
            "<a href='/' contenteditable><img alt=Draft></a><a href='/'><img style='width:0' alt=Zero></a>"
        ))?;
        let read = renderer.read_page()?;
        let links: Vec<_> = read.items.iter().filter(|item| item.role == "link")
            .map(|item| item.name.as_str()).collect();
        assert_eq!(links, ["Rover home", "View cart", "Start", "Help", "", "", "", "", "", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><ol reversed start=8>",
            "<li role=listitem>Oslo <span hidden>Cancelled</span><ul>",
            "<li role=listitem><span style='display:contents'>Berlin </span>",
            "<span style='visibility:hidden'>Cancelled<button disabled style='visibility:visible'>Book</button></span></li></ul></li>",
            "<li hidden value=70>Private</li><li role=listitem value=4>Rome</li>",
            "<li role=listitem>Paris<textarea>Draft</textarea></li></ol>"
        ))?;
        let read = renderer.read_page()?;
        let rows: Vec<_> = read.items.iter().map(|i| (i.path.as_str(), i.name.as_str())).collect();
        assert_eq!(
            rows,
            [
                ("ol:1/li:1", "Oslo"),
                ("ol:1/li:1/ul:1/li:1", "Berlin Book"),
                ("ol:1/li:1/ul:1/li:1/span:2/button:1", "Book"),
                ("ol:1/li:3", "Rome"),
                ("ol:1/li:4", ""),
                ("ol:1/li:4/textarea:1", ""),
            ]
        );
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>img,svg{width:60px;height:20px}</style>",
            "<div role=group><details role=group><summary><img alt=Archive></summary>",
            "Private<button>Hidden</button></details></div>",
            "<details open><span>Body</span><summary>Show <span hidden>Private</span>",
            "<b>options</b></summary><summary>Other</summary><button>Shown</button>",
            "<details><summary>Inner</summary><button>Hidden</button></details></details>",
            "<details><summary><svg aria-label='Shipping options'></svg></summary></details>",
            "<details><summary><svg><title>Billing</title></svg></summary></details>",
            "<details><summary><svg aria-hidden=true><title>Private</title></svg>Help</summary></details>",
            "<span id=account>Account settings</span>",
            "<details><summary aria-labelledby=account aria-label=Fallback>More</summary></details>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read
            .items
            .iter()
            .map(|item| (item.role.as_str(), item.name.as_str()))
            .collect();
        assert_eq!(
            controls,
            [
                ("group", ""),
                ("group", ""),
                ("button", "Archive"),
                ("img", "Archive"),
                ("button", "Show options"),
                ("button", "Shown"),
                ("button", "Inner"),
                ("button", "Shipping options"),
                ("button", "Billing"),
                ("button", "Help"),
                ("button", "Account settings"),
            ]
        );
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>input{width:48px;height:24px}</style>",
            "<input type=image alt='Send  now' title=Hint value=Code>",
            "<input type=image title=Hint value=Code><input type=image value=Go>",
            "<input type=image alt='' title=Hint><input type=image aria-label=Save alt=Disk>",
            "<input type=image><input type=submit alt=Ignored value=Post>",
            "<input type=password alt=Ignored title=Ignored value=Private>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read
            .items
            .iter()
            .map(|item| (item.role.as_str(), item.name.as_str()))
            .collect();
        assert_eq!(
            controls,
            [
                ("button", "Send now"),
                ("button", "Code"),
                ("button", "Go"),
                ("button", "Hint"),
                ("button", "Save"),
                ("button", "Submit"),
                ("button", "Post"),
                ("textbox", ""),
            ]
        );
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>input{width:80px;height:24px}</style>",
            "<input type=submit><input type=reset><input type=button>",
            "<input type=submit value=''><input type=reset aria-label=Undo>",
            "<input type=password role=button><span id=send>Send order</span>",
            "<input type=image aria-labelledby=send alt=Photo>",
            "<button aria-labelledby=send aria-label=Go>Post</button>",
            "<a href='/' aria-labelledby=send>Continue</a>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(
            names,
            ["Submit", "Reset", "", "", "Undo", "", "Send order", "Send order", "Send order"]
        );
        renderer.evaluate_script_sync(concat!(
            "(()=>{const a=document.querySelectorAll('input');",
            "a[0].value='Pay';a[1].value='';a[2].type='reset';",
            "a[3].removeAttribute('value');a[5].value='Private';",
            "document.getElementById('send').hidden=true;})()"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(
            names,
            ["Pay", "", "Reset", "Submit", "Undo", "", "Photo", "Go", "Continue"]
        );
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><select><option>A</option></select>",
            "<select multiple><option>B</option></select>",
            "<select size=2><option>C</option></select>",
            "<select size=1><option>D</option></select>"
        ))?;
        let read = renderer.read_page()?;
        let roles: Vec<_> = read.items.iter().map(|item| item.role.as_str()).collect();
        assert_eq!(roles, ["combobox", "listbox", "listbox", "combobox"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><label for=a>City</label>",
            "<select id=a><option>Paris</option><option>Rome</option></select>",
            "<label>Zones <select multiple><option selected>East</option></select></label>",
            "<label hidden for=b>Private</label><select id=b><option>Value</option></select>",
            "<div contenteditable><label for=c>Draft</label></div><select id=c></select>",
            "<span id=d>Route</span><select aria-labelledby=d aria-label=Other></select>",
            "<span id='zone&nbsp;east'>East</span><span id=zone>West</span>",
            "<select aria-labelledby=' zone&nbsp;east&Tab;d '></select>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(names, ["City", "Zones", "", "", "Route", "East Route"]);
        renderer.evaluate_script_sync(concat!(
            "document.querySelector('select').selectedIndex=1;",
            "document.querySelector('label').textContent='Destination'"
        ))?;
        assert_eq!(renderer.read_page()?.items[0].name, "Destination");
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><label>Standard <input type=radio name=plan value=s></label>",
            "<label for=b>Express</label><input id=b type=radio name=plan value=x>",
            "<input type=radio name=plan value=private>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(names, ["Standard", "Express", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><label for=a>Mail</label>",
            "<input id=a type=checkbox placeholder=Wrong value=private>",
            "<label>Alerts <input type=checkbox checked><span>Other</span></label>",
            "<span id=t>News</span><input type=checkbox aria-labelledby=t aria-label=Other>",
            "<input type=checkbox aria-label=Direct>",
            "<label hidden for=b>Hidden</label><input id=b type=checkbox>",
            "<div contenteditable><label for=c>Draft</label></div><input id=c type=checkbox>",
            "<input type=checkbox value=private>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(names, ["Mail", "Alerts", "News", "Direct", "", "", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><h2>Area<select multiple>",
            "<option>Open</option><optgroup hidden><option>Private</option></optgroup></select></h2>",
            "<h2>Trip<select aria-label='Routes'><option hidden>Unshown</option></select></h2>",
            "<h2>Empty<select></select></h2>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["", "", "", "Routes", "Empty", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><input type=search list=cities placeholder=City>",
            "<input type=password list=cities aria-label=Password>",
            "<input type=unknown list=cities role=searchbox>",
            "<input type=search role=textbox list=cities value=Private>",
            "<input type=NuMbEr placeholder=Units value=92817>",
            "<input type=number list=cities aria-label=Count value=81273>",
            "<input type=number role=slider value=19374><input type=number hidden>",
            "<label>Origin<input list=cities value=Private></label>",
            "<span id=to>Destination</span><input type=search list=cities aria-labelledby=to aria-label=Other>",
            "<h2>Route<datalist id=cities><option>Private suggestion</option></datalist></h2>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read
            .items
            .iter()
            .map(|item| (item.role.as_str(), item.name.as_str()))
            .collect();
        assert_eq!(
            controls,
            [
                ("combobox", "City"),
                ("textbox", "Password"),
                ("searchbox", ""),
                ("textbox", ""),
                ("spinbutton", "Units"),
                ("combobox", "Count"),
                ("slider", ""),
                ("combobox", "Origin"),
                ("combobox", "Destination"),
                ("heading", ""),
            ]
        );
        renderer.evaluate_script_sync("document.querySelector('option').remove()")?;
        assert_eq!(renderer.read_page()?.items[0].role, "combobox");
        renderer.evaluate_script_sync("document.querySelector('input').value = 'Private query'")?;
        renderer.evaluate_script_sync("document.querySelector('datalist').remove()")?;
        let read = renderer.read_page()?;
        assert_eq!(read.items[0].role, "searchbox");
        assert_eq!(read.items[0].name, "City");
        assert_eq!(read.items[5].role, "spinbutton");
        assert_eq!(read.items[5].name, "Count");
        assert_eq!(read.items[7].name, "Origin");
        assert_eq!(read.items[8].name, "Destination");
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><label>Bass<input type=range value=12></label>",
            "<label for=n>Adults</label><input id=n type=number placeholder=Count value=2>",
            "<span id=s>Contrast</span><div role=slider aria-labelledby=s aria-label=Other>15</div>",
            "<span id=p>Pages</span><div role=spinbutton aria-labelledby=p>4</div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Bass", "Adults", "Contrast", "Pages"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><label>Summary<textarea placeholder=Notes>Draft</textarea></label>",
            "<label for=b>Origin</label><input id=b placeholder=City value=Initial>",
            "<span id=c>Catalog</span><input type=search aria-labelledby=c aria-label=Other>",
            "<textarea id=d>Draft</textarea><input aria-labelledby=d placeholder=Fallback>",
            "<input hidden><textarea style='visibility:hidden'></textarea>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Summary", "Origin", "Catalog", "", "Fallback"]);
        renderer.evaluate_script_sync(
            "document.querySelectorAll('input,textarea').forEach(e => e.value = 'Edited')",
        )?;
        assert_eq!(renderer.read_page()?.items, read.items);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><style>*{margin:0;font:16px/20px sans-serif}</style>",
            "<div role=group><h2>Work</h2><button>Edit</button></div>",
            "<div role=group><h2>Home</h2><button>Edit</button></div>",
            "<span id=b>Billing</span><div role=radiogroup aria-labelledby=b aria-label=Other><div role=radio>On</div></div>",
            "<div role=radiogroup><h2 hidden>Secret</h2><h2>Wi<b>Fi</b></h2><div role=radio>On</div></div>",
            "<div role=radiogroup><h2>A</h2><h2>B</h2><input value=Private></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
        assert_eq!(
            names,
            ["Work", "Work", "Edit", "Home", "Home", "Edit", "Billing", "On", "WiFi", "WiFi", "On", "", "A", "B", ""]
        );
        renderer.evaluate_script_sync(
            r#"document.body.innerHTML =
                '<style>div,button{position:fixed;top:0;left:0;width:80px;height:18px}</style>' +
                '<div role=group aria-label=Work></div><div role=toolbar aria-label=Home></div>'.repeat(250) +
                '<button>Save</button>'; void 0"#,
        )?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[499].name, "Save");
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=e>East</span><span id=w>West</span><span id=n>North</span>",
            "<div role=listbox aria-label=Places><div role=group aria-labelledby=e>",
            "<div role=option aria-labelledby='e n'>Springfield</div><div role=option hidden>Hidden</div></div>",
            "<div role=group aria-labelledby=w><span role=option aria-labelledby='w n' aria-label=Other>Springfield</span></div>",
            "<div role=option>Shown<span hidden>Secret</span></div></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Places", "East", "East North", "West", "West North", "Shown"]);
        renderer.evaluate_script_sync(
            "document.getElementById('e').hidden = true; document.getElementById('n').textContent = 'South'",
        )?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Places", "", "South", "West", "West South", "Shown"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=a>News</span>",
            "<div role=checkbox aria-labelledby=a aria-label=Other>Raw</div>",
            "<li role=radio>Wi<b>Fi</b><i hidden>Hidden</i></li>",
            "<span role=checkbox>Draft<b contenteditable>Private</b></span>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["News", "WiFi", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=a>Airplane</span>",
            "<button role=switch aria-labelledby='a a' aria-label=Backup>Toggle</button>",
            "<div role=switch>Wi<b>Fi</b><span hidden>Hidden</span></div>",
            "<span role=switch>Draft<span role=textbox aria-label=Field>Private</span></span>",
            "<div role=searchbox>Query</div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Airplane", "WiFi", "", "Field", ""]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=a>Grid</span>",
            "<div role=menuitem>More<div role=menu aria-label=Commands>",
            "<button role=menuitemcheckbox aria-labelledby=a aria-label=Backup>Toggle</button>",
            "<div role=menuitemradio>Sa<b>ve</b><i aria-hidden=true>Ctrl+S</i></div></div></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["More", "Commands", "Grid", "Save"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=t>Editor</span><span id=h hidden>Hidden</span>",
            "<div role=toolbar aria-labelledby='h t t' aria-label=Other><button>Save</button></div>",
            "<div role=menubar aria-labelledby='item' aria-label=File><div role=menuitem id=item>Open</div></div>",
            "<div role=menu><div role=menuitem>Close</div><span hidden>Secret</span></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Editor", "Save", "File", "Open", "", "Close"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=label>Main</span>",
            "<div role=treeitem>src<span hidden>Hidden</span><div role=group>",
            "<div role=treeitem aria-labelledby=label aria-label=Other>main.rs</div></div></div>"
        ))?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["src", "", "Main"]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><dialog open aria-labelledby=t aria-label=Backup>",
            "<span id=t>Save changes?</span><button>Save</button></dialog>",
            "<div role=alertdialog>Body<button>Cancel</button></div>",
            "<dialog aria-label=Closed></dialog>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(controls, [
            ("dialog", "Save changes?"), ("button", "Save"), ("alertdialog", ""), ("button", "Cancel"),
        ]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><span id=t>Orders</span>",
            "<div role=grid aria-labelledby='t c' aria-label=Backup><div role=row>",
            "<div role=gridcell><span id=c>Amount</span><button>Sort</button></div></div></div>",
            "<table role=table><tr><td>Private</td></tr></table>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read.items.iter()
            .filter(|i| matches!(i.role.as_str(), "grid" | "button" | "table"))
            .map(|i| (i.role.as_str(), i.name.as_str()))
            .collect();
        assert_eq!(controls, [("grid", "Orders"), ("button", "Sort"), ("table", "")]);
        renderer.navigate(concat!(
            "data:text/html,<!doctype html><fieldset disabled><legend>Outer <b>zone</b></legend>",
            "<fieldset role=group><legend>Inner<span hidden>Private</span></legend><button>Go</button></fieldset>",
            "<legend>Later</legend></fieldset><fieldset aria-label=Label><legend>Other</legend></fieldset>",
            "<fieldset><legend>Draft<span contenteditable>Private</span></legend></fieldset>"
        ))?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(controls, [
            ("group", "Outer zone"), ("group", "Inner"), ("button", "Go"), ("group", "Label"), ("group", ""),
        ]);
        Ok(())
    }

    #[test]
    fn page_read_bounds_sibling_walks() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        // Count sibling reads instead of timing the machine running the test.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<section></section><section><button hidden>Skip</button><i></i>'
                + '<button style="position:absolute;top:0;left:0">Next</button>'.repeat(64) + '</section>';
            window.steps = 0;
            for (const button of document.querySelectorAll('button')) {
                for (const key of ['previousElementSibling', 'nextElementSibling']) {
                    const sibling = button[key];
                    Object.defineProperty(button, key, {get() { ++window.steps; return sibling; }});
                }
            }
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 64);
        for (index, item) in read.items.iter().enumerate() {
            assert_eq!(item.path, format!("section:2/button:{}", index + 2));
        }
        let steps = renderer.evaluate_script_sync("window.steps")?;
        assert!(steps.parse::<usize>().unwrap() <= 3 * read.items.len(), "{steps} sibling reads");

        // A getter can move a whole branch while its path is being reused.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<aside></aside><section><button>A</button><button>B</button></section>';
            const group = document.querySelector('section');
            group.lastElementChild.getBoundingClientRect = function () {
                delete this.getBoundingClientRect;
                document.querySelector('aside').append(group);
                return this.getBoundingClientRect();
            };
        })()"#)?;
        assert!(renderer.read_page().unwrap_err().contains("Page changed during read"));
        let read = renderer.read_page()?;
        assert_eq!(read.items[1].path, "aside:1/section:1/button:2");

        // A control must overlap the viewport, even when its parent does not.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<style>div {position:fixed;width:10px;height:10px}</style>
                <div role="group" style="top:600px">
                    <div role="button" style="left:-9px;top:-9px">Corner</div>
                </div>
                <div role="button" style="left:-10px;top:0">Left</div>
                <div role="button" style="left:0;top:-10px">Above</div>
                <div role="button" style="left:800px;top:0">Right</div>
                <div role="button" style="left:799px;top:599px">Edge</div>`;
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 2);
        assert_eq!(read.items[0].path, "div:1/div:1");
        assert_eq!(read.items[1].path, "div:5");

        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<section><button slot="a">Assigned</button><button slot="unused">Unused</button><button slot="b">Forwarded</button>Text</section>
                <div style="visibility:hidden"><button>Hidden</button><button style="visibility:visible">Shown</button></div>
                <form role="group" aria-label="Group"><fieldset name="shadowRoot"><button name="checkVisibility">Once</button></fieldset></form>`;
            const root = document.querySelector('section').attachShadow({mode:'open'});
            root.innerHTML = `<article><slot name="b"></slot></article>
                <slot name="a"><button>Replaced</button></slot>
                <slot name="b"><button>Fallback</button></slot><slot><button>Suppressed</button></slot>`;
            root.querySelector('article').attachShadow({mode:'open'}).innerHTML =
                '<button>Nested</button><slot></slot><button>After</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        let controls: Vec<_> = read.items.iter().map(|i| (i.name.as_str(), i.path.as_str())).collect();
        assert_eq!(controls, [
            ("Nested", "section:1/#shadow-root/article:1/#shadow-root/button:1"),
            ("Forwarded", "section:1/button:3"),
            ("After", "section:1/#shadow-root/article:1/#shadow-root/button:2"),
            ("Assigned", "section:1/button:1"),
            ("Fallback", "section:1/#shadow-root/slot:2/button:1"),
            ("Shown", "div:1/button:2"),
            ("Group", "form:1"),
            ("", "form:1/fieldset:1"),
            ("Once", "form:1/fieldset:1/button:1"),
        ]);

        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<nav hidden>Hidden</nav><nav aria-label=" Site  links "><a href="/">Home</a></nav>
                <main id=body aria-labelledby="body draft">Body text<button>Save</button><textarea id=draft>PRIVATE</textarea></main>
                <div role=" NAVIGATION " aria-labelledby="title hidden title" aria-label=Fallback>Links</div>
                <div role="main" aria-labelledby="body" aria-label="Article">Body</div><nav role="button">Menu</nav>
                <span id=title>In<!--split-->box</span><span id=hidden hidden>PRIVATE</span>`;
        })()"#)?;
        let read = renderer.read_page()?;
        let landmarks: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str(), i.path.as_str())).collect();
        assert_eq!(landmarks, [
            ("navigation", "Site links", "nav:2"), ("link", "Home", "nav:2/a:1"),
            ("main", "", "main:1"), ("button", "Save", "main:1/button:1"),
            ("textbox", "", "main:1/textarea:1"), ("navigation", "Inbox", "div:1"),
            ("main", "Article", "div:2"), ("button", "Menu", "nav:3"),
        ]);
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<style>svg{width:16px;height:16px}</style>
                <div role=tabpanel aria-labelledby=files>Private contents</div>
                <div role=tablist aria-label=Sections>
                  <button role=tab id=files>My <b hidden>private</b><span>files</span></button>
                  <button role=tab><svg><title>Find</title><desc>Decoration</desc></svg></button>
                </div>
                <button>Save<svg aria-hidden=true><title>Decoration</title></svg></button>
                <a href="/"><svg aria-label=Home><title>Other</title></svg></a>`;
        })()"#)?;
        let read = renderer.read_page()?;
        let actions: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(actions, [
            ("tabpanel", "My files"), ("tablist", "Sections"), ("tab", "My files"),
            ("tab", "Find"), ("button", "Save"), ("link", "Home"),
        ]);

        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>nav,button{position:fixed;top:0;left:0}</style>' +
                '<nav>Links</nav>'.repeat(500) + '<button>Save</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[498].path, "nav:499");
        assert_eq!(read.items[499].name, "Save");

        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<label for=a>Subtotal</label><output id=a>21</output>
                <label>Tax <output role=status>22</output><span hidden>PRIVATE</span></label>
                <span id=b>Total</span><output aria-labelledby=b aria-label=Other>23</output>
                <span contenteditable id=c>PRIVATE</span><output aria-labelledby=c>24</output>
                <output hidden>PRIVATE</output>`;
        })()"#)?;
        for value in [20, 70] {
            renderer.evaluate_script_sync(&format!(
                "document.querySelectorAll('output').forEach(o => o.value = {value})"
            ))?;
            let read = renderer.read_page()?;
            assert!(read.items.iter().all(|i| i.role == "status"));
            let names: Vec<_> = read.items.iter().map(|i| i.name.as_str()).collect();
            assert_eq!(names, ["Subtotal", "Tax", "Total", ""]);
        }
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>output,button{position:fixed;top:0;left:0}</style>' +
                '<output>1</output>'.repeat(500) + '<button>Save</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[498].path, "output:499");
        assert_eq!(read.items[499].name, "Save");

        // Custom section headings use visible names without crowding out actions.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<span id=a>Markets</span><output id=b>123</output>
                <span contenteditable id=c>Draft</span>
                <h2 aria-labelledby='c a b' aria-label=Other>Title</h2>
                <div role=heading aria-level=2 aria-labelledby='c a b' aria-label=Other>Title</div>
                <span role=heading aria-level=2>Top <b>stories</b><i hidden>Draft</i></span>
                <div aria-hidden=true><div role=heading>Mirror</div></div>
                <div contenteditable><div role=heading>Draft</div></div>
                <div role=heading>Price <output>123</output></div>`;
        })()"#)?;
        let read = renderer.read_page()?;
        let headings: Vec<_> = read.items.iter().filter(|i| i.role == "heading")
            .map(|i| i.name.as_str()).collect();
        assert_eq!(headings, ["Markets", "Markets", "Top stories", "", ""]);
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>div,button{position:fixed;top:0;left:0}</style>' +
                '<div role=heading aria-level=2>Section</div>'.repeat(500) + '<button>Continue</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[498].path, "div:499");
        assert_eq!(read.items[499].name, "Continue");

        // Heading references share the output budget, not its wrapping-label spacing.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<style>*{margin:0;font:16px/20px sans-serif}</style>
                <hgroup><h1>Daily<span aria-hidden=true> star</span></h1><p>Edition</p></hgroup>
                <span id=a>Mar<!--split-->kets</span><span id=b>Asia</span><span hidden id=c>Private</span>
                <h2 aria-labelledby='b c a b' aria-label=Other>Title</h2>
                <h3 aria-labelledby=c aria-label=Fallback>Text</h3>
                <h4 aria-hidden=true>Duplicate</h4><div aria-hidden=true><h5>Mirror</h5></div>
                <h2><a href='/oil'>Oil</a> <button aria-label=Save>+</button><span hidden>Draft</span></h2>
                <output aria-labelledby=a>21</output><output aria-labelledby=c aria-label=Other>22</output>
                <ul><li role=listitem><h2>News<span hidden>Draft</span></h2><ul><li>Extra</li></ul></li></ul>
                <fieldset><legend><h3>Region<button aria-label=Edit>+</button></h3></legend>
                <legend>Later</legend></fieldset>`;
        })()"#)?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|i| (i.role.as_str(), i.name.as_str())).collect();
        assert_eq!(names, [
            ("heading", "Daily"), ("heading", "Asia Markets"), ("heading", "Fallback"),
            ("heading", "Oil Save"), ("link", "Oil"), ("button", "Save"),
            ("status", "Mar kets"), ("status", ""), ("listitem", "News"), ("heading", "News"),
            ("group", "Region+"), ("heading", "Region Edit"), ("button", "Edit"),
        ]);
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>button{position:fixed;top:0;left:0}</style>' +
                '<button>First</button>'.repeat(499) +
                '<h2>Last<span hidden>Private</span> <button aria-label=Save>+</button></h2><h2>Extra</h2>';
            document.body.lastElementChild.getBoundingClientRect = () => { throw Error('past limit'); };
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[499].name, "Last Save");

        // Finish a nested label at the read limit without scanning the next control.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<style>button{position:fixed;top:0;left:0}</style>' +
                '<button>First</button>'.repeat(499) +
                '<button>Go <span hidden>PRIVATE</span><b>now</b></button><button>Extra</button>';
            document.body.lastElementChild.getBoundingClientRect = () => { throw Error('past limit'); };
        })()"#)?;
        let read = renderer.read_page()?;
        assert_eq!(read.items.len(), 500);
        assert_eq!(read.items[499].name, "Go now");
        renderer.evaluate_script_sync(r#"(() => {
            document.querySelectorAll('button')[499].innerHTML =
                'Go' + '<i></i>'.repeat(300) + '<span contenteditable>PRIVATE</span>';
        })()"#)?;
        assert_eq!(renderer.read_page()?.items[499].name, "");

        // An editor's value is not a name, even through a wrapper or a label.
        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = `<div role="group">Prefix<span contenteditable="PLAINTEXT-ONLY">PRIVATE_A</span></div>
                <div contenteditable role="textbox"><h2>PRIVATE_B</h2>
                    <div contenteditable="false"><span id="ref">PRIVATE_C</span>
                    <label for="field">PRIVATE_D</label><button>PRIVATE_E</button></div></div>
                <button aria-labelledby="ref">Send</button><input id="field" placeholder="City">
                <div contenteditable role="textbox" aria-label="Message">PRIVATE_F</div>
                <section role="group">PRIVATE_SLOT<button>PRIVATE_G</button></section>
                <article contenteditable></article>
                <div contenteditable="false"><button>Public</button></div>
                <div role="group"><textarea id="note" placeholder="Notes">PRIVATE_INITIAL</textarea></div>
                <button aria-labelledby="note">Save</button>`;
            document.getElementById('note').value = 'PRIVATE_LIVE';
            document.querySelector('section').attachShadow({mode:'open'}).innerHTML =
                '<div contenteditable><slot></slot></div>';
            document.querySelector('article').attachShadow({mode:'open'}).innerHTML =
                '<button>PRIVATE_H</button>';
        })()"#)?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, [
            "", "", "", "", "Send", "City", "Message", "", "", "", "Public", "", "Notes", "Save",
        ]);

        renderer.evaluate_script_sync(r#"(() => {
            document.body.innerHTML = '<section role="group">Published</section>';
            document.querySelector('section').attachShadow({mode:'open'}).innerHTML =
                '<slot></slot><textarea placeholder="Memo">PRIVATE_DEFAULT</textarea>';
        })()"#)?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["Published", "Memo"]);
        renderer.evaluate_script_sync("document.designMode = 'on'")?;
        let read = renderer.read_page()?;
        let names: Vec<_> = read.items.iter().map(|item| item.name.as_str()).collect();
        assert_eq!(names, ["", "Memo"]);
        Ok(())
    }

    #[test]
    fn page_read_matches_the_frame() {
        let exe = std::env::current_exe().expect("current exe");
        if std::env::var_os("RV8_CHILD_TEST_PAGE_READ").is_some() {
            let code = match page_read_matches_frame() {
                Ok(()) => {
                    println!("page read check passed");
                    0
                }
                Err(error) => {
                    eprintln!("page read check failed: {error}");
                    1
                }
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child.
        // The child must report that it ran its check, because a child that
        // matches no test exits successfully without checking anything.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("page_read_matches_the_frame"))
            .args(["--exact", "--nocapture"])
            .env("RV8_CHILD_TEST_PAGE_READ", "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("page read check passed"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// Page script reads an item of a collection by its number and a member of
    /// that item. It also reads what a page keeps on a proxy of its own: the
    /// address in `location`, a style by its name, and a member of `window`.
    fn page_script_reads_collection_items() -> Result<(), String> {
        let page = "<html><head><title>Items</title></head><body><button id='one'>First</button><button id='two'>Second</button><a id='link' href='/x'>A link</a><p id='last' style='color:red'>Text</p><select id='choice'><option>Red</option><option>Blue</option></select></body></html>";
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("data:text/html,{page}"))?;
        renderer.evaluate_script_sync(
            "document.getElementById('two').style.color = 'blue'",
        )?;
        for (script, expected) in [
            ("document.querySelectorAll('button').length", "2"),
            ("document.querySelectorAll('button')[1].id", "two"),
            ("document.body.children[1] === document.querySelectorAll('button')[1]", "true"),
            (
                "(() => {
                    const root = document.body.appendChild(document.createElement('div'));
                    root.innerHTML = '<div><input form=owner name=q><input form=owner name=q></div><form id=owner><input id=q name=q></form>';
                    const form = root.lastChild, group = form.q;
                    const [a, b, c] = root.querySelectorAll('input');
                    if (group !== form.elements.namedItem('q') || group.length !== 3) return 'identity';
                    root.moveBefore(root.firstChild, null);
                    if (group[0] !== c || group[1] !== a || group[2] !== b) return 'move';
                    a.name = 'other';
                    if (group.length !== 2 || form.other !== a) return 'external rename';
                    b.type = 'image';
                    if (form.q !== c || group.length !== 1) return 'type';
                    a.removeAttribute('form');
                    if (form.other !== undefined) return 'owner';
                    root.remove();
                    return true;
                })()",
                "true",
            ),
            (
                "(() => {
                    const root = document.createElement('div');
                    root.innerHTML = '<input id=first name=shared><span id=shared></span><svg name=ignored></svg>';
                    const list = root.children;
                    const [a, b] = list;
                    if (list.namedItem('') || list.namedItem('ignored')) return 'namespace';
                    if (list.namedItem('first') !== a || list.shared !== a) return 'tree order';
                    if (list.namedItem('late') || list.shared !== a) return 'duplicate';
                    a.name = 'late';
                    if (list.shared !== b || list.late !== a) return 'rename';
                    a.id = 'shared';
                    if (list.shared !== a || list.late !== a) return 'id';
                    root.prepend(b);
                    if (list.namedItem('missing') || list.shared !== b) return 'move';
                    b.remove();
                    return list.shared === a && list.namedItem('late') === a;
                })()",
                "true",
            ),
            (
                "(() => {
                    const root = document.createElement('div');
                    const list = root.childNodes;
                    root.append('a', 'b', 'c', 'd');
                    const b = list[1];
                    const fragment = document.createDocumentFragment();
                    fragment.append('e', 'f');
                    root.appendChild(fragment);
                    if (list[1] !== b || list[4].data !== 'e') return 'append';
                    root.appendChild(b);
                    if (list[1].data !== 'c' || list[5] !== b) return 'move';
                    root.replaceChildren('x', 'y', 'z');
                    return [list[1].data, list.item(3) === null, list[3] === undefined].join();
                })()",
                "y,true,true",
            ),
            (
                "(() => {
                    const list = document.querySelectorAll('button');
                    const rects = list[0].getClientRects();
                    const sheet = new CSSStyleSheet();
                    sheet.replaceSync('button {color:red}');
                    const rules = sheet.cssRules;
                    Object.defineProperty(rules, 'length', {get() { throw Error('shadow length'); }});
                    if (!(0 in rules) || 1 in rules) return 'initial bounds';
                    sheet.insertRule('a {}', 1);
                    if (!(1 in rules) || 2 in rules) return 'insert';
                    sheet.deleteRule(1);
                    return [Object.create(list)[0] === list.item(0),
                            Object.create(rects)[0] instanceof DOMRect,
                            Object.create(rules)[0] === rules.item(0),
                            Reflect.get(list, '0', rules) === list.item(0),
                            0 in rects, 1 in rules].join();
                })()",
                "true,true,true,true,true,false",
            ),
            (
                "(() => {
                    const list = document.querySelectorAll('button');
                    const calls = [];
                    Object.setPrototypeOf(list, new Proxy({}, {
                        has() { calls.push('has'); return false; },
                        get(_, key, receiver) { calls.push(key); return receiver; }
                    }));
                    const other = {};
                    return [list.missing === list, Reflect.get(list, 'foo', other) === other,
                            ...calls].join();
                })()",
                "true,true,missing,foo",
            ),
            (
                "(() => {
                    const root = document.createElement('div');
                    const child = document.createElementNS('urn:test', 'p:node');
                    root.appendChild(child);
                    const live = root.getElementsByTagName('p:node');
                    if (live[0] !== child || root.getElementsByTagName('p:notnode').length) return false;
                    for (let i = 0; i < 12; i++) root.getElementsByTagName('tag' + i);
                    child.remove();
                    if (live.length || root.getElementsByTagName('p:node').length) return false;
                    root.appendChild(child);
                    return live[0] === child && root.getElementsByTagName('p:node')[0] === child;
                })()",
                "true",
            ),
            (
                "(() => {
                    const parent = document.createElement('div');
                    parent.innerHTML = '<i class=yes></i><i></i><i class=yes></i>';
                    const [a, b, c] = parent.children;
                    const query = ':nth-child(2 of .yes)';
                    const snapshot = parent.querySelectorAll(query);
                    if (snapshot[0] !== c || !c.matches(query)) return false;
                    b.className = 'yes';
                    return snapshot[0] === c && parent.querySelector(query) === b &&
                        !c.matches(query) && b.closest(query) === b &&
                        parent.querySelector(':nth-last-child(3 of .yes)') === a;
                })()",
                "true",
            ),
            (
                r#"(() => {
                    const fragment = document.createDocumentFragment();
                    const parent = document.createElement('section');
                    const child = document.createElement('span');
                    parent.append(child);
                    fragment.append(parent);
                    for (const id of ['é', '灯', 'x'.repeat(128), '😀'.repeat(80)]) {
                        child.id = id;
                        if (fragment.getElementById(id) !== child || window[id] !== undefined) return false;
                        document.body.append(fragment);
                        if (fragment.getElementById(id) !== null || window[id] !== child) return false;
                        fragment.append(parent);
                        if (window[id] !== undefined || fragment.getElementById(id) !== child) return false;
                        child.removeAttribute('id');
                        if (fragment.getElementById(id) !== null) return false;
                    }
                    return true;
                })()"#,
                "true",
            ),
            (
                "(() => {
                    const list = document.querySelectorAll('button');
                    const proto = NodeList.prototype;
                    const saved = Object.getOwnPropertyDescriptor(proto, 'item');
                    try {
                        proto.item = function() { return this; };
                        const replaced = list.item() === list;
                        delete proto.item;
                        return [replaced, typeof list.item, saved.value.call(list, 1).id,
                                list[Symbol.iterator] === list.values].join();
                    } finally { Object.defineProperty(proto, 'item', saved); }
                })()",
                "true,undefined,two,true",
            ),
            (
                "(() => {
                    const parent = document.createElement('div');
                    const first = document.createElement('i');
                    parent.append(first);
                    const snapshot = parent.querySelectorAll('i'), live = parent.childNodes;
                    const before = snapshot[0] === live[0];
                    first.remove();
                    const other = new Proxy({}, {});
                    Object.defineProperty(NodeList.prototype, '1', {
                        configurable: true, get() { return this; }
                    });
                    try {
                        return [before, snapshot[0] === first, live[0] === undefined,
                                Reflect.get(snapshot, '1', other) === other,
                                Reflect.deleteProperty(snapshot, '0'),
                                Reflect.deleteProperty(live, '0')].join();
                    } finally { delete NodeList.prototype[1]; }
                })()",
                "true,true,true,true,false,true",
            ),
            (
                "(() => {
                    const input = document.createElement('input');
                    input.type = 'time';
                    const NativeDate = Date;
                    const date = new NativeDate(1700000000001);
                    date.valueOf = () => { throw Error('unexpected coercion'); };
                    try {
                        window.Date = () => { throw Error('unexpected constructor'); };
                        input.valueAsDate = date;
                        const result = input.valueAsDate;
                        if (!(result instanceof NativeDate) || result.getTime() !== 80000001) return false;
                        input.valueAsDate = new NativeDate(10000);
                        if (input.value !== '00:00:10' || input.valueAsNumber !== 10000) return false;
                        input.valueAsNumber = 20100;
                        if (input.value !== '00:00:20.1') return false;
                        input.value = '00:00:1';
                        if (input.valueAsDate !== null) return false;
                        try { input.valueAsDate = Object.create(NativeDate.prototype); return false; }
                        catch (e) { if (!(e instanceof TypeError)) return false; }
                        input.valueAsDate = new NativeDate(NaN);
                        return input.value === '' && input.valueAsDate === null;
                    } finally { window.Date = NativeDate; }
                })()",
                "true",
            ),
            (
                "(() => {
                    const input = document.createElement('input');
                    input.value = 'abc';
                    const validity = input.validity;
                    const original = RegExp.prototype.exec;
                    /(sentinel)/.exec('sentinel');
                    try {
                        RegExp.prototype.exec = () => { throw Error('unexpected page regex'); };
                        input.pattern = '(abc)';
                        if (validity.patternMismatch || RegExp.$1 !== 'sentinel') return false;
                        input.pattern = '';
                        if (!validity.patternMismatch) return false;
                        input.pattern = 'a)(b';
                        if (validity.patternMismatch) return false;
                        input.pattern = 'abc|def';
                        input.value = 'abcdef';
                        if (!validity.patternMismatch) return false;
                        input.removeAttribute('pattern');
                        return !validity.patternMismatch;
                    } finally { RegExp.prototype.exec = original; }
                })()",
                "true",
            ),
            (
                "(() => {
                    const rect = new DOMRect();
                    const sentinel = {};
                    try { rect.x = { valueOf() { throw sentinel; } }; return false; }
                    catch (e) { if (e !== sentinel) return false; }
                    for (const value of [Symbol(), 1n]) {
                        try { rect.x = value; return false; }
                        catch (e) { if (!(e instanceof TypeError)) return false; }
                    }
                    for (const value of [-0, Number.MIN_VALUE, -1.25, NaN, Infinity,
                                         -(2 ** 31), 2 ** 31, 2 ** 32 - 1, 2 ** 32]) {
                        rect.x = value;
                        if (!Object.is(rect.x, value)) return false;
                        if (!Object.is(new CustomEvent('data', {detail: value}).detail, value)) return false;
                    }
                    const other = new DOMRect(3);
                    const getX = Object.getOwnPropertyDescriptor(DOMRect.prototype, 'x').get;
                    for (let i = 0; i < 20; ++i) {
                        rect.x = { valueOf() { other.x++; return other.x + 10; } };
                        if (getX.call(rect) !== i + 14 || getX.call(other) !== i + 4) return false;
                    }
                    try { getX.call(Object.create(rect)); return false; }
                    catch (e) { if (!(e instanceof TypeError)) return false; }
                    const input = document.createElement('input');
                    input.maxLength = 2 ** 48 + 7;
                    if (input.maxLength !== 7) return false;
                    input.type = 'number';
                    input.min = '-0.1'; input.step = '0.2'; input.value = '0.3';
                    if (input.validity.stepMismatch) return false;
                    input.value = '0.30000000000000004';
                    return input.validity.stepMismatch;
                })()",
                "true",
            ),
            (
                "(() => {
                    const input = document.createElement('input');
                    input.type = 'file';
                    input.required = true;
                    document.body.append(input);
                    const validity = input.validity;
                    if (!validity.valueMissing) return false;
                    let events = 0;
                    input.oninput = input.onchange = () => ++events;
                    const dt = new DataTransfer();
                    dt.items.add(new File(['x'], 'retained.txt'));
                    input.files = dt.files;
                    if (validity.valueMissing || !input.matches(':valid')) return false;
                    input.files = null;
                    if (input.files !== dt.files || validity.valueMissing || events) return false;
                    input.setAttribute('type', 'FILE');
                    if (input.getAttribute('type') !== 'FILE' || input.type !== 'file' ||
                        input.files !== dt.files || input.files[0].name !== 'retained.txt') return false;
                    input.value = '';
                    if (!validity.valueMissing || input.files.length || events) return false;
                    input.remove();
                    input.type = 'text';
                    input.value = 'abc';
                    input.setSelectionRange(1, 2);
                    input.type = 'unknown';
                    input.removeAttribute('type');
                    return input.type === 'text' && input.files === null && input.value === 'abc' &&
                        input.selectionStart === 1 && input.selectionEnd === 2;
                })()",
                "true",
            ),
            (
                "(() => {
                    const dt = new DataTransfer(), files = dt.files;
                    const a = new File(['abc'], 'first', {type:'text/plain', lastModified: 987});
                    const b = new File(['z'], 'last');
                    dt.items.add('text', 'text/plain');
                    const item = dt.items.add(a);
                    dt.items.add(b);
                    if (dt.files !== files || item.getAsFile() !== a || files[0] !== a ||
                        files.item(1) !== b || Object.keys(files).join() !== '0,1') return false;
                    const desc = Object.getOwnPropertyDescriptor(files, '0');
                    if (desc.value !== a || desc.writable || !desc.enumerable || !desc.configurable ||
                        Reflect.set(files, 0, b) || Reflect.set(files, 2, b) ||
                        Reflect.defineProperty(files, 0, {value: b}) || Reflect.deleteProperty(files, 1)) return false;
                    files.note = 1;
                    const copy = structuredClone([files, files]);
                    dt.items.remove(1);
                    if (files.length !== 1 || files[0] !== b || 1 in files) return false;
                    dt.items.clear();
                    const snapshot = copy[0];
                    return files.length === 0 && files.item(0) === null && files.note === 1 &&
                        snapshot instanceof FileList && snapshot === copy[1] && snapshot !== files &&
                        !('note' in snapshot) && snapshot.length === 2 && snapshot[0] !== a &&
                        snapshot[0].name === 'first' && snapshot[0].size === 3 &&
                        snapshot[0].lastModified === 987 && snapshot[1].name === 'last';
                })()",
                "true",
            ),
            (
                "(() => {
                    for (const value of [document.body.childNodes, new Proxy(new DataTransfer().files, {})]) {
                        try { structuredClone(value); return false; }
                        catch (e) { if (e.name !== 'DataCloneError') return false; }
                    }
                    return true;
                })()",
                "true",
            ),
            ("['+1', '01', '', 'ı', '4294967295'].every(k => document.body.children[k] === undefined)", "true"),
            ("document.body.children[0].tagName", "BUTTON"),
            (
                "document.getElementById('link').childNodes[0].textContent",
                "A link",
            ),
            ("document.getElementById('choice').length", "2"),
            (
                "document.getElementById('choice').options[1].text",
                "Blue",
            ),
            ("document.getElementById('last').style.color", "red"),
            ("document.getElementById('two').style.color", "blue"),
            (
                "(() => {
                    const {get, set} = Reflect;
                    try {
                        Reflect.get = Reflect.set = () => { throw Error('page override'); };
                        const a = document.createElement('div').style;
                        const b = document.createElement('div').style;
                        Object.defineProperty(a, 'cssText', {value: null, writable: false});
                        Object.defineProperty(a, 'probe', {get() { 'use strict'; return this; }});
                        return [set(a, 'cssText', 'color:red'), a.cssText === null,
                                set(b, 'cssText', 'color:blue'), b.color, get(a, 'probe', 37)].join();
                    } finally {
                        Reflect.get = get;
                        Reflect.set = set;
                    }
                })()",
                "false,true,true,blue,37",
            ),
            (
                "(() => {
                    const image = new Image(73, 31);
                    image.style.width = '91px';
                    image.style.height = '47px';
                    const sizes = [image.width, image.height];
                    document.body.append(image);
                    sizes.push(image.width, image.height);
                    image.remove();
                    image.width = 29;
                    return [...sizes, image.width, image.height].join();
                })()",
                "73,31,91,47,29,31",
            ),
            (
                "(() => {
                    const option = new Option('oak', 'v', true, true);
                    const div = document.createElement('div');
                    div.append('a', 'b', 'c');
                    div.append('d', 'e', 'f', 'g');
                    return [option.text, option.value, option.defaultSelected,
                            option.selected, div.textContent].join();
                })()",
                "oak,v,true,true,abcdefg",
            ),
            ("location.protocol", "data:"),
            ("String(location) === location.href", "true"),
            ("Object.prototype.toString.call(document.body)", "[object HTMLBodyElement]"),
            ("typeof window", "object"),
            ("window.btoa('ab')", "YWI="),
            ("window.btoa('éÿ')", "6f8="),
            (
                "(() => { const a = new ArrayBuffer(3); const obj = {a, view: new Uint8Array(a, 1), get late() { this.view[0] = 91; return this; }}; const b = structuredClone(obj, {transfer:[a]}); return [a.byteLength, b.late === b, b.a === b.view.buffer, b.view[0]].join(); })()",
                "0,true,true,91",
            ),
            (
                "(() => {
                    const empty = new ArrayBuffer(0), a = new Uint8Array([11, 23]);
                    const b = new Uint8Array([37, 41, 53]);
                    const r = new ArrayBuffer(4, {maxByteLength: 16});
                    const tracking = new Uint8Array(r, 2);
                    tracking[0] = 67;
                    const copy = structuredClone({a, tracking, empty, b, get nested() {
                        const c = new Uint8Array([83]);
                        return structuredClone(c, {transfer: [c.buffer]});
                    }}, {transfer: [b.buffer, r, empty, a.buffer]});
                    copy.tracking.buffer.resize(9);
                    return [a.length, b.length, r.byteLength, empty.detached,
                        copy.empty.detached, copy.a, copy.b, copy.tracking.length,
                        copy.tracking[0], copy.nested[0]].join();
                })()",
                "0,0,0,true,false,11,23,37,41,53,7,67,83",
            ),
            (
                "(() => {
                    const marker = {}, canvas = new OffscreenCanvas({valueOf: () => 3.9}, '0x2');
                    try { canvas.width = 2 ** 53; } catch (e) {
                        if (!(e instanceof TypeError)) return false;
                        try { canvas.height = {valueOf() { throw marker; }}; }
                        catch (err) { return err === marker && canvas.width === 3 && canvas.height === 2; }
                    }
                    return false;
                })()",
                "true",
            ),
            (
                "(() => {
                    const source = new OffscreenCanvas(3, 2);
                    const bytes = new Uint8Array([17]);
                    const {canvas, data} = structuredClone({canvas: source, data: bytes},
                        {transfer: [source, bytes.buffer]});
                    const ctx = canvas.getContext('2d');
                    ctx.fillStyle = '#ff0000';
                    ctx.fillRect(1, 0, 1, 1);
                    let error;
                    try { structuredClone(canvas, {transfer: [canvas]}); }
                    catch (e) { error = e.name; }
                    const image = canvas.transferToImageBitmap();
                    const moved = structuredClone(image, {transfer: [image]});
                    const cleared = ctx.getImageData(1, 0, 1, 1).data[3];
                    ctx.drawImage(moved, 0, 0);
                    return [source.width, bytes.length, data[0], error, image.width,
                        moved.width, moved.height, cleared, ctx.getImageData(1, 0, 1, 1).data].join();
                })()",
                "0,0,17,InvalidStateError,0,3,2,0,255,0,0,255",
            ),
            (
                "(() => { const a = new ArrayBuffer(2); try { structuredClone(a, {transfer:[a,a]}); } catch (e) { return e.name === 'DataCloneError' && a.byteLength === 2; } })()",
                "true",
            ),
            (
                "(() => { const a = new ArrayBuffer(2); const err = {}; try { structuredClone({get fail() { throw err; }}, {transfer:[a]}); } catch (e) { return e === err && a.byteLength === 2; } })()",
                "true",
            ),
            (
                "(() => { const img = new ImageData(1, 1); img.data[1] = 300; const copy = structuredClone([img, img]); img.data[1] = 2; return copy[0] === copy[1] && copy[0].data[1] === 255; })()",
                "true",
            ),
            (
                "(() => { try { structuredClone(Symbol()); } catch (e) { return e.name === 'DataCloneError' && Object.is(structuredClone(-0), -0) && structuredClone(1n << 128n) === (1n << 128n); } })()",
                "true",
            ),
            (
                "(() => {
                    const original = new DOMException('detail', 'CustomError');
                    original.extra = 1;
                    const [copy, alias, standard] = structuredClone([original, original, new DOMException()]);
                    return copy !== original && copy === alias && copy instanceof DOMException &&
                        Error.isError(copy) && copy.name === 'CustomError' && copy.code === 0 &&
                        copy.message === 'detail' && !('extra' in copy) && standard.name === 'Error';
                })()",
                "true",
            ),
            (
                "(() => { const r = new TextEncoder().encodeInto('ab', new Uint8Array(0)); return Object.hasOwn(r, 'read') && r.read === 0 && r.written === 0; })()",
                "true",
            ),
            (
                "(() => { const bytes = new Uint8Array(9).fill(42); const r = new TextEncoder().encodeInto('A😀é', bytes.subarray(2, 8)); return [r.read, r.written, ...bytes].join(); })()",
                "3,5,42,42,65,240,159,152,128,42,42",
            ),
            (
                "(() => { try { new TextEncoder().encodeInto('x', new Uint8ClampedArray(1)); } catch (e) { return e.name; } })()",
                "TypeError",
            ),
            (
                "(() => { const bytes = new TextEncoder().encode('abc'); return new TextDecoder().decode(new DataView(bytes.buffer, 1, 1), { get stream() { bytes[1] = 90; return false; } }); })()",
                "Z",
            ),
            (
                "(() => {
                    const meter = document.createElement('meter');
                    meter.min = Number.MAX_VALUE;
                    const equal = meter.optimum === Number.MAX_VALUE && meter.value === meter.min;
                    meter.setAttribute('value', 'invalid');
                    if (meter.value !== meter.min) return false;
                    meter.max = Number.MAX_VALUE;
                    meter.min = -Number.MAX_VALUE;
                    return equal && meter.optimum === 0 && meter.getAttribute('min') === String(meter.min);
                })()",
                "true",
            ),
            (
                "window.getComputedStyle(document.getElementById('one')).display",
                "inline-block",
            ),
        ] {
            let found = renderer.evaluate_script_sync(script)?;
            if found != expected {
                return Err(format!("{script} answered {found:?}, not {expected:?}"));
            }
        }
        renderer.evaluate_script_sync(
            "window.decodeResult = 'pending';
             const cached = new Image();
             cached.src = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==';
             cached.decode().then(() => {
                 const image = new Image();
                 image.src = cached.src;
                 const complete = image.complete;
                 const decoded = image.decode();
                 document.body.appendChild(document.createElement('picture')).appendChild(image);
                 return decoded.then(() => { window.decodeResult = [complete, image.naturalWidth].join(); });
             }).catch(error => { window.decodeResult = error.name; }); 'started'",
        )?;
        wait_for_page_value(&mut renderer, "window.decodeResult", "true,1", "cached picture attachment")
    }

    #[test]
    fn page_script_reads_a_collection_by_number() {
        let exe = std::env::current_exe().expect("current exe");
        let marker = "RV8_CHILD_TEST_COLLECTIONS";
        if std::env::var_os(marker).is_some() {
            let code = match page_script_reads_collection_items() {
                Ok(()) => {
                    println!("page script collection check passed");
                    0
                },
                Err(error) => {
                    eprintln!("page script collection check failed: {error}");
                    1
                },
            };
            std::process::exit(code);
        }

        // As above, the check runs in a child and must say that it ran.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("page_script_reads_a_collection_by_number"))
            .args(["--exact", "--nocapture"])
            .env(marker, "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("page script collection check passed"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// A script of the host runs in a world of its own. It uses the objects of
    /// the page, it has a `window` where the page cannot see what it stores,
    /// and what it stores is there for a later script of the host.
    fn host_world_is_its_own() -> Result<(), String> {
        let page = "<html><head><title>Host</title></head><body><button id='one'>First</button></body></html>";
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("data:text/html,{page}"))?;
        for (script, expected) in [
            ("document.title", "Host"),
            ("document.querySelectorAll('button')[0].id", "one"),
            ("location.protocol", "data:"),
            ("window.innerWidth", "800"),
            ("window.addEventListener('probe', () => window.__heard = true, {once:true}); window.dispatchEvent(new Event('probe')); window.__heard", "true"),
            ("typeof window.one", "undefined"),
            ("getComputedStyle(document.body).display", "block"),
            ("this === window", "true"),
            ("typeof window.__kept", "undefined"),
            ("window.__kept = 41; window.__kept + 1", "42"),
            ("typeof window.__pageKept", "undefined"),
        ] {
            let found = renderer.evaluate_in_host_world(script)?;
            if found != expected {
                return Err(format!("the host's {script} answered {found:?}, not {expected:?}"));
            }
        }
        for (script, expected) in [
            ("window.__pageKept = 'page'; window.__pageKept", "page"),
            ("typeof window.__kept", "undefined"),
        ] {
            let found = renderer.evaluate_script_sync(script)?;
            if found != expected {
                return Err(format!("the page's {script} answered {found:?}, not {expected:?}"));
            }
        }
        for (script, expected) in [
            ("window.__kept", "41"),
            ("typeof window.__pageKept", "undefined"),
            ("__pageKept", "page"),
        ] {
            let found = renderer.evaluate_in_host_world(script)?;
            if found != expected {
                return Err(format!("the host's {script} answered {found:?}, not {expected:?}"));
            }
        }

        // A page with a frame is read as itself, and not as its frame.
        let framed = "<html><head><title>Outer</title></head><body><h1>Outer</h1><iframe title='frame' src='about:blank'></iframe><button id='in'>In</button></body></html>";
        renderer.navigate(&format!("data:text/html,{framed}"))?;
        for (script, expected) in [
            ("document.title", "Outer"),
            ("document.querySelectorAll('button').length", "1"),
        ] {
            let found = renderer.evaluate_script_sync(script)?;
            if found != expected {
                return Err(format!("the page's {script} answered {found:?}, not {expected:?}"));
            }
        }
        Ok(())
    }

    #[test]
    fn host_script_world_is_its_own() {
        let exe = std::env::current_exe().expect("current exe");
        let marker = "RV8_CHILD_TEST_HOST_WORLD";
        if std::env::var_os(marker).is_some() {
            let code = match host_world_is_its_own() {
                Ok(()) => {
                    println!("host world check passed");
                    0
                },
                Err(error) => {
                    eprintln!("host world check failed: {error}");
                    1
                },
            };
            std::process::exit(code);
        }

        // As above, the check runs in a child and must say that it ran.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("host_script_world_is_its_own"))
            .args(["--exact", "--nocapture"])
            .env(marker, "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("host world check passed"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// A page script calls `document.createElement` and the new element appears
    /// in the rendered frame.
    #[test]
    fn page_script_created_element_renders() {
        let exe = std::env::current_exe().expect("current exe");
        if std::env::var_os("RV8_CHILD_TEST_CREATED_ELEMENT").is_some() {
            // Exit with a code rather than panicking, so a failure inside Servo
            // cannot leave the child hanging at teardown.
            let code = match created_element_box_pixels() {
                Ok(count) if count > 20_000 => {
                    println!("created-element box pixels: {count}");
                    0
                }
                Ok(count) => {
                    eprintln!(
                        "expected more than 20000 box pixels from the script-created element, found {count}"
                    );
                    1
                }
                Err(error) => {
                    eprintln!("created-element check failed: {error}");
                    2
                }
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child. The
        // child must report that it ran the check, because a child that matches
        // no test exits successfully without checking anything.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("page_script_created_element_renders"))
            .args(["--exact", "--nocapture"])
            .env("RV8_CHILD_TEST_CREATED_ELEMENT", "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("created-element box pixels"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// The height of the first `div` on the page, read from the host.
    fn box_height(renderer: &mut ServoRenderer) -> Result<f64, String> {
        match renderer.evaluate_script_value_sync(
            "document.querySelector('div').getBoundingClientRect().height",
        )? {
            JsValue::Number(height) => Ok(height),
            other => Err(format!("expected a number for the box height, got {other:?}")),
        }
    }

    /// Returns the box height and the box pixels in the frame, read before and
    /// after the host changes the box's style.
    fn live_dom_readings() -> Result<((f64, usize), (f64, usize)), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        let page = "<html><head><style>html,body{margin:0;background:white}body>div{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><script>box=document.createElement('div');box.id='box';box.textContent='live-dom';document.body.appendChild(box);</script></body></html>";
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let before = (
            box_height(&mut renderer)?,
            wait_for_box_pixels(&mut renderer, |pixels| pixels > 20_000)?,
        );
        renderer.evaluate_script_sync(
            "(() => {
                const text = document.createTextNode('abcdef');
                const range = document.createRange();
                range.setStart(text, 1);
                range.setEnd(text, 5);
                text.replaceData(2, 0xffffffff, 'é');
                if (text.data !== 'abé' || range.startOffset !== 1 || range.endOffset !== 2)
                    throw Error('oversized replacement must stop at the end of the text');
            })()",
        )?;
        renderer.evaluate_script_sync(
            "(() => {
                window.delivery = [];
                const first = new MutationObserver(records => {
                    delivery.push('a' + records.length);
                    if (delivery.length === 1) box.setAttribute('data-step', '3');
                });
                const later = new MutationObserver(records => delivery.push('b' + records.length));
                later.observe(box, {attributeFilter: []});
                box.setAttribute('data-step', '0');
                if (later.takeRecords().length) throw Error('empty filter matched');
                later.observe(box, {attributes: true});
                first.observe(box, {attributes: true});
                box.setAttribute('data-step', '1');
                box.setAttribute('data-step', '2');
                queueMicrotask(() => delivery.push('q'));
                Promise.resolve().then(() => delivery.push('p'));
            })()",
        )?;
        wait_for_page_value(
            &mut renderer,
            "delivery.join(',')",
            "a2,b3,q,p,a1",
            "reentrant mutation delivery in creation order",
        )?;
        renderer.evaluate_script_sync(
            "document.querySelector('div').setAttribute('style','height:80px')",
        )?;
        let after = (
            box_height(&mut renderer)?,
            wait_for_box_pixels(&mut renderer, |pixels| {
                before.1 > 0 && pixels > 0 && pixels < before.1 / 2
            })?,
        );
        Ok((before, after))
    }

    /// The host reads an element's size from the page, changes the element's
    /// style, and reads it again. Both readings come from the page's own script
    /// context, follow the page's current layout, and match the frame.
    #[test]
    fn embedder_reads_live_dom() {
        let exe = std::env::current_exe().expect("current exe");
        if std::env::var_os("RV8_CHILD_TEST_LIVE_DOM").is_some() {
            let code = match live_dom_readings() {
                Ok(((160.0, before), (80.0, after))) if after > 9_000 && after < before / 2 => {
                    println!("live-dom readings: height 160 then 80, box pixels {before} then {after}");
                    0
                }
                Ok(readings) => {
                    eprintln!(
                        "expected the box height to go from 160 to 80 and the box pixels in the frame to halve, got {readings:?}"
                    );
                    1
                }
                Err(error) => {
                    eprintln!("live DOM check failed: {error}");
                    2
                }
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child. The
        // child must report that it ran the check, because a child that matches
        // no test exits successfully without checking anything.
        let output = std::process::Command::new(exe)
            .arg(harness_test_name("embedder_reads_live_dom"))
            .args(["--exact", "--nocapture"])
            .env("RV8_CHILD_TEST_LIVE_DOM", "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains("live-dom readings"),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// A server that accepts connections and never answers them.
    fn start_hanging_server() -> (std::net::SocketAddr, std::thread::JoinHandle<()>) {
        use std::io::Read;
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind the hanging server");
        let address = listener.local_addr().expect("local address");
        let handle = std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else {
                    break;
                };
                // Hold each connection open until the engine closes it.
                let mut buffer = [0u8; 1024];
                while let Ok(read) = stream.read(&mut buffer) {
                    if read == 0 {
                        break;
                    }
                }
            }
        });
        (address, handle)
    }

    /// Navigates to a page that loads, then to a server that never answers.
    /// Returns how long the failed navigation took.
    fn hanging_navigation() -> Result<std::time::Duration, String> {
        let (address, server) = start_hanging_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        let page = "<html><head><style>html,body{margin:0;background:white}body>div{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><div>first-page</div></body></html>";
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let started = std::time::Instant::now();
        // Only the navigation that never answers gets the short limit.
        std::env::set_var("RV8_LOAD_TIMEOUT_SECS", "1");
        let result = renderer.navigate(&format!("http://{address}/"));
        std::env::remove_var("RV8_LOAD_TIMEOUT_SECS");
        let error = match result {
            Ok(()) => String::new(),
            Err(error) => error,
        };
        let elapsed = started.elapsed();
        drop(server);
        if error.is_empty() {
            return Err("navigation to a server that never answers returned Ok".to_string());
        }
        if !error.contains("load did not finish within 1 seconds") {
            return Err(format!("expected a load timeout error, got {error:?}"));
        }
        if elapsed > std::time::Duration::from_secs(10) {
            return Err(format!("the failed navigation took {elapsed:?}"));
        }
        // The renderer must still load a page after a failed navigation. The
        // new navigation takes the place of the one that did not finish, in the
        // same web view: the history of the view still holds the first page.
        let next = "<html><head><style>html,body{margin:0;background:white}body>div{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><div>recovered</div></body></html>";
        renderer.navigate(&format!("data:text/html,{next}"))?;
        let pixels = wait_for_box_pixels(&mut renderer, |pixels| pixels > 20_000)?;
        if pixels == 0 {
            return Err("no frame of the page loaded after the failed navigation".to_string());
        }
        expect_page_value(
            renderer.evaluate_script_sync("history.length")?,
            "2",
            "the history of the web view after a failed navigation",
        )?;
        Ok(elapsed)
    }

    /// A server whose first page leaves a note in the session storage of its
    /// web view, and whose second page says in its title whether it finds it.
    fn start_session_server() -> (std::net::SocketAddr, std::thread::JoinHandle<()>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind the session server");
        let address = listener.local_addr().expect("local address");
        let handle = std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else {
                    break;
                };
                let mut request = Vec::new();
                let mut buffer = [0u8; 4096];
                while !request.windows(4).any(|bytes| bytes == b"\r\n\r\n") {
                    let Ok(read) = stream.read(&mut buffer) else {
                        break;
                    };
                    if read == 0 {
                        break;
                    }
                    request.extend_from_slice(&buffer[..read]);
                }
                let request = String::from_utf8_lossy(&request).to_ascii_lowercase();
                let path = request.split_whitespace().nth(1).unwrap_or("/").to_string();
                if path == "/alias.css" {
                    let _ = write!(stream, "HTTP/1.1 302 Found\r\nLocation: /assets/theme.css\r\nConnection: close\r\n\r\n");
                    continue;
                }
                if path == "/assets/theme.css" {
                    let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: text/css\r\nConnection: close\r\n\r\nbody {{ background-image: url(pic.png) }}");
                    continue;
                }
                if path == "/sheet.css" {
                    let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: text/css\r\nConnection: close\r\n\r\nb {{ color: green }}");
                    continue;
                }
                let body = match path.as_str() {
                    "/module-child" => r#"<script>window.loadSheet = async () =>
                        (await import('/sheet.css', {with: {type: 'css'}})).default;</script>"#,
                    "/realm" => r#"<title>Child</title><script>
                        window.marker = 'child';
                        try { parent.observed = parent.marker; } catch {}
                    </script>"#,
                    "/frame" => r#"<body onbeforeunload="return {toString() {
                        localStorage.calls = String(Number(localStorage.calls) + 1);
                        return '';
                    }}"><script>localStorage.calls = '0'</script>"#,
                    "/first" => "<html><head><title>First page</title></head><body><script>sessionStorage.setItem('note', 'kept');</script></body></html>",
                    _ => "<html><head><title>Second page</title></head><body><script>document.title = sessionStorage.getItem('note') === 'kept' ? 'Second page kept the note' : 'Second page lost the note';</script></body></html>",
                };
                let _ = write!(
                    stream,
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
            }
        });
        (address, handle)
    }

    #[test]
    fn listeners_call_warmed_dom_methods_with_the_event_target() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<!doctype html><main></main>")?;
        expect_page_value(
            renderer.evaluate_script_sync(r#"(() => {
                const parent = document.querySelector('main');
                const child = parent.appendChild(document.createElement('span'));
                const remove = child.remove;
                remove.call(document.createElement('div'));
                child.addEventListener('test', remove);
                child.dispatchEvent(new Event('test'));
                return child.parentNode === null && parent.childNodes.length === 0;
            })()"#)?,
            "true",
            "an already invoked WebIDL function remains callable as a listener",
        )
    }

    #[test]
    fn synthetic_device_events_preserve_measurements() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        assert_eq!(renderer.evaluate_script_sync(r#"(() => {
            const motion = new DeviceMotionEvent('motion', {
                acceleration: {x: -1.25}, accelerationIncludingGravity: {y: 9.8},
                rotationRate: {beta: 3}, interval: 16, composed: true
            });
            const orientation = new DeviceOrientationEvent('orientation', {alpha: 7, absolute: true});
            return motion.acceleration === motion.acceleration && motion.acceleration.x === -1.25 &&
                motion.acceleration.y === null && motion.accelerationIncludingGravity.y === 9.8 &&
                motion.rotationRate.beta === 3 && motion.interval === 16 && motion.composed &&
                orientation.alpha === 7 && orientation.beta === null && orientation.absolute &&
                document.createEvent('DeviceMotionEvent').acceleration === null;
        })()"#)?, "true");
        Ok(())
    }

    #[test]
    fn window_access_follows_the_resolved_frame_origin() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let (other, _second_server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(r#"
            window.marker = 'parent';
            window.results = [];
            window.loadFrame = (src, sandbox) => {
                const f = document.createElement('iframe');
                const index = results.length;
                f.name = 'childFrame' + index;
                if (sandbox) f.setAttribute('sandbox', sandbox);
                f.onload = () => {
                    const child = f.contentWindow;
                    if (window[index] !== child || window[f.name] !== child) {
                        results.push('wrong frame');
                        return;
                    }
                    try {
                        results.push([window[index].marker, window[f.name].document.title,
                            child.window === child, child.parent === window,
                            child.document === f.contentDocument, child.DOMParser !== DOMParser,
                            window.observed].join(':'));
                    } catch {
                        results.push(f.contentDocument === null && !window.observed ? 'denied' : 'leak');
                    }
                };
                delete window.observed;
                f.src = src;
                document.body.append(f);
                return 'started';
            }; 'ready'
        "#)?;
        for (index, (url, sandbox, expected)) in [
            ("/realm", "", "child:Child:true:true:true:true:parent"),
            ("about:blank", "", "::true:true:true:true:"),
            (&format!("http://{other}/realm"), "", "denied"),
            ("/realm", "allow-scripts", "denied"),
            ("about:blank", "allow-scripts", "denied"),
            ("/realm", "allow-scripts allow-same-origin", "child:Child:true:true:true:true:parent"),
        ].into_iter().enumerate() {
            renderer.evaluate_script_sync(&format!("loadFrame('{url}', '{sandbox}')"))?;
            wait_for_page_value(&mut renderer, &format!("results[{index}]"), expected, url)?;
        }
        renderer.evaluate_script_sync(r#"
            (async () => {
                function denied() {
                    try {
                        void window[2].location.pathname;
                    } catch (error) {
                        return error.name;
                    }
                }
                const before = denied();
                const response = await fetch('/realm');
                await response.arrayBuffer();
                window.jobPaths = [location.pathname, window[0].location.pathname,
                    !!before && denied() === before].join(':');
            })(); 'started'
        "#)?;
        wait_for_page_value(
            &mut renderer,
            "window.jobPaths",
            "/first:/realm:true",
            "a resumed fetch job uses the caller's origin for Location reads",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(r#"(() => {
                const child = window[0];
                const proto = child.EventTarget.prototype;
                const inherited = proto.addEventListener;
                proto.addEventListener = function () { return this === child; };
                const bound = child.addEventListener();
                delete proto.addEventListener;
                const absent = !('addEventListener' in child);
                proto.addEventListener = inherited;
                return [child instanceof child.Window, child instanceof child.EventTarget,
                    child instanceof Window, bound, absent,
                    window.addEventListener === EventTarget.prototype.addEventListener].join(':');
            })()"#)?,
            "true:true:false:true:true:true",
            "child globals inherit live methods from their own realm",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(r#"(() => {
                const child = window[0];
                const getter = e => Object.getOwnPropertyDescriptor(e, 'isTrusted').get;
                const first = new child.Event('one');
                const second = new child.Event('two');
                const local = new Event('three');
                return getter(first) === getter(second) && getter(first) !== getter(local) &&
                    getter(first) instanceof child.Function && getter(first).call(local) === false &&
                    Object.getPrototypeOf(first) === child.Event.prototype;
            })()"#)?,
            "true",
            "unforgeable getters belong to the event's realm",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync(r#"(() => {
                const frames = document.querySelectorAll('iframe');
                for (const index of [0, 1, 0]) {
                    const focusChild = frames[index].contentWindow.focus;
                    focusChild();
                    if (document.activeElement !== frames[index]) return false;
                }
                return true;
            })()"#)?,
            "true",
            "detached focus methods synchronously select their own frame",
        )?;
        renderer.evaluate_script_sync(&format!(r#"
            const frame = document.querySelector('iframe');
            const outgoing = frame.contentWindow;
            frame.onload = () => {{
                try {{ results.push(outgoing.marker); }} catch {{ results.push('denied'); }}
            }};
            frame.src = 'http://{other}/realm'; 'started'
        "#))?;
        wait_for_page_value(&mut renderer, "results[6]", "denied", "outgoing window")?;
        expect_page_value(
            renderer.evaluate_script_sync("const saved = document.querySelector('iframe:last-of-type').contentWindow;
                document.domain = document.domain;
                (() => { try { return saved.marker; } catch { return 'denied'; } })()")?,
            "denied",
            "one-sided domain changes revoke access through saved references",
        )
    }

    #[test]
    fn iframe_src_runs_the_outgoing_handler_once() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"window.loads = 0;
               window.onbeforeunload = () => { localStorage.parentCalled = 'yes' };
               const frame = document.createElement('iframe');
               frame.onload = () => {
                   if (++loads === 1) frame.src = 'about:blank';
               };
               frame.src = '/frame';
               document.body.appendChild(frame); 'started'"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "[loads, localStorage.calls, localStorage.parentCalled].join(':')",
            "2:1:",
            "changing iframe src converts the child's beforeunload result, not the parent's",
        )
    }

    /// Loads a page, starts a navigation to a server that never answers, and
    /// loads another page before that navigation reaches its limit. The second
    /// page loads in the same web view and finds the note the first page left.
    /// Returns how long the second page took.
    fn pending_navigation_is_replaced() -> Result<std::time::Duration, String> {
        let (address, server) = start_session_server();
        let (hanging, hanging_server) = start_hanging_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        expect_page_value(
            renderer.evaluate_script_sync("document.title")?,
            "First page",
            "the first page",
        )?;
        // The navigation that never answers is started, and the host keeps
        // drawing while it is pending.
        renderer.start_navigation(&format!("http://{hanging}/"))?;
        renderer.pump_for(Duration::from_millis(300));
        let started = std::time::Instant::now();
        let loaded = renderer.navigate(&format!("http://{address}/second"));
        let elapsed = started.elapsed();
        drop(hanging_server);
        drop(server);
        loaded?;
        if elapsed > std::time::Duration::from_secs(5) {
            return Err(format!("the page loaded over a pending navigation took {elapsed:?}"));
        }
        expect_page_value(
            renderer.evaluate_script_sync("document.title")?,
            "Second page kept the note",
            "the page loaded over a pending navigation",
        )?;
        Ok(elapsed)
    }

    /// Returns how long a first page's first frame took from the start of
    /// navigation. Navigation used to wait a fixed 3.5 seconds first.
    fn first_frame_time() -> Result<std::time::Duration, String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        let page = "<html><head><style>html,body{margin:0;background:white}body>div{width:240px;height:160px;background:rgb(215,38,61);color:white}</style></head><body><div>first-frame</div></body></html>";
        let started = std::time::Instant::now();
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let pixels = wait_for_box_pixels(&mut renderer, |pixels| pixels > 20_000)?;
        if pixels == 0 {
            return Err("no frame with the page's box arrived".to_string());
        }
        let elapsed = started.elapsed();
        if elapsed >= std::time::Duration::from_secs(3) {
            return Err(format!("the first frame took {elapsed:?}"));
        }
        Ok(elapsed)
    }

    /// A new navigation takes the place of one that is still pending, in the
    /// same web view.
    #[test]
    fn a_new_navigation_replaces_a_pending_one() {
        let exe = std::env::current_exe().expect("current exe");
        let marker = "RV8_CHILD_TEST_NAV_REPLACE";
        if std::env::var_os(marker).is_some() {
            let code = match pending_navigation_is_replaced() {
                Ok(elapsed) => {
                    println!("navigation check {marker} passed in {elapsed:?}");
                    0
                },
                Err(error) => {
                    eprintln!("navigation check {marker} failed: {error}");
                    1
                },
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child. The
        // child must report that it ran its check, because a child that
        // matches no test exits successfully without checking anything.
        let output = std::process::Command::new(exe.clone())
            .arg(harness_test_name("a_new_navigation_replaces_a_pending_one"))
            .args(["--exact", "--nocapture"])
            .env(marker, "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains(&format!("navigation check {marker} passed")),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    #[test]
    fn hidden_webview_suspends_and_resumes_animation() {
        let mut renderer = ServoRenderer::new(320, 180).unwrap();
        renderer.navigate(concat!(
            "data:text/html,<title>start</title><body>Animation<script>",
            "let n=0;function tick(){document.title=String(++n);",
            "document.body.style.background=n%252?'red':'blue';",
            "requestAnimationFrame(tick)}requestAnimationFrame(tick)</script>"
        )).unwrap();
        let view = renderer.webview.clone().unwrap();
        renderer.pump_until(|| view.animating() && renderer.title() != "start", Duration::from_secs(3)).unwrap();
        view.hide();
        assert!(!view.animating());
        renderer.pump_for(Duration::from_millis(150));
        let paused = renderer.title();
        renderer.pump_for(Duration::from_millis(150));
        assert_eq!(renderer.title(), paused);
        view.show();
        assert!(view.animating());
        renderer.pump_until(|| renderer.title() != paused, Duration::from_secs(3)).unwrap();
    }

    /// A page like the sign-up form of Rover's suite sets the hash of its
    /// location when its form is sent, and reads it back.
    fn location_hash_is_set() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        let page = "<html><head><title>Sign up</title></head><body><form id=\"signup\"><input id=\"name\"><button id=\"send\" type=\"submit\">Send</button></form><script>document.getElementById('signup').addEventListener('submit', function (event) { event.preventDefault(); location.hash = 'sent'; document.title = location.hash; });</script></body></html>";
        renderer.navigate(&format!("data:text/html,{page}"))?;
        let point = renderer.evaluate_script_sync(
            "JSON.stringify(document.getElementById('send').getBoundingClientRect())",
        )?;
        let rect: serde_json::Value = serde_json::from_str(&point)
            .map_err(|error| format!("the rectangle of Send is not JSON: {error}"))?;
        let x = rect["x"].as_f64().unwrap_or(0.0) + rect["width"].as_f64().unwrap_or(0.0) / 2.0;
        let y = rect["y"].as_f64().unwrap_or(0.0) + rect["height"].as_f64().unwrap_or(0.0) / 2.0;
        renderer.handle_mouse_click_at(x as f32, y as f32);
        expect_page_value(
            renderer.evaluate_script_sync("document.title")?,
            "#sent",
            "the title after the form was sent",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync("location.href.slice(-5)")?,
            "#sent",
            "the address of the page after the form was sent",
        )?;
        expect_page_value(
            renderer.evaluate_script_sync("location.hash = 'other'; location.hash")?,
            "#other",
            "the hash the host set and read back",
        )?;
        Ok(())
    }

    /// Page script sets the hash of the location of its page and reads it back.
    #[test]
    fn page_script_sets_the_hash_of_its_location() {
        let exe = std::env::current_exe().expect("current exe");
        let marker = "RV8_CHILD_TEST_LOCATION_HASH";
        if std::env::var_os(marker).is_some() {
            let code = match location_hash_is_set() {
                Ok(()) => {
                    println!("location check {marker} passed");
                    0
                },
                Err(error) => {
                    eprintln!("location check {marker} failed: {error}");
                    1
                },
            };
            std::process::exit(code);
        }

        // Servo initialises once per process, so the check runs in a child. The
        // child must report that it ran its check, because a child that
        // matches no test exits successfully without checking anything.
        let output = std::process::Command::new(exe.clone())
            .arg(harness_test_name("page_script_sets_the_hash_of_its_location"))
            .args(["--exact", "--nocapture"])
            .env(marker, "1")
            .output()
            .expect("spawn child test");
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stdout.contains(&format!("location check {marker} passed")),
            "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
        assert!(
            output.status.success(),
            "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
            output.status
        );
    }

    /// Navigation reports a load that never finishes, and the first frame of a
    /// page arrives without a fixed wait.
    #[test]
    fn navigation_reports_failure_and_frames_arrive_quickly() {
        let exe = std::env::current_exe().expect("current exe");
        for (marker, check) in [
            (
                "RV8_CHILD_TEST_NAV_HANG",
                hanging_navigation as fn() -> Result<std::time::Duration, String>,
            ),
            ("RV8_CHILD_TEST_NAV_FRAME", first_frame_time),
        ] {
            if std::env::var_os(marker).is_some() {
                let code = match check() {
                    Ok(elapsed) => {
                        println!("navigation check {marker} passed in {elapsed:?}");
                        0
                    }
                    Err(error) => {
                        eprintln!("navigation check {marker} failed: {error}");
                        1
                    }
                };
                std::process::exit(code);
            }

            // Servo initialises once per process, so each check runs in a child.
            // The child must report that it ran its check, because a child that
            // matches no test exits successfully without checking anything.
            let output = std::process::Command::new(exe.clone())
                .arg(harness_test_name(
                    "navigation_reports_failure_and_frames_arrive_quickly",
                ))
                .args(["--exact", "--nocapture"])
                .env(marker, "1")
                .output()
                .expect("spawn child test");
            let stdout = String::from_utf8_lossy(&output.stdout);
            let stderr = String::from_utf8_lossy(&output.stderr);
            assert!(
                stdout.contains(&format!("navigation check {marker} passed")),
                "child ran no check: {:?}\nstdout: {stdout}\nstderr: {stderr}",
                output.status
            );
            assert!(
                output.status.success(),
                "child check failed: {:?}\nstdout: {stdout}\nstderr: {stderr}",
                output.status
            );
        }
    }

    #[test]
    fn merged_import_maps_prefer_specific_rules() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(r#"data:text/html,<!doctype html>
            <script type=importmap>{"imports":{"pkg/":"https://example.org/base/"}}</script>
            <script type=importmap>{"imports":{
                "pkg/a":"https://example.org/a",
                "pkg/lib/":"https://example.org/deep/",
                "pkg/none":null
            }}</script>
            <script type=module>
                window.resolved = ['pkg/a', 'pkg/lib/a', 'pkg/none', 'pkg/b', 'pkg/lib/../b']
                    .map(key => {
                        try { return import.meta.resolve(key); }
                        catch (error) { return error.name; }
                    }).join(',');
            </script>"#)?;
        assert_eq!(
            renderer.evaluate_script_sync("window.resolved")?,
            "https://example.org/a,https://example.org/deep/a,TypeError,https://example.org/base/b,TypeError"
        );
        Ok(())
    }

    #[test]
    fn detached_resolvers_keep_their_module_base() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(r#"data:text/html,<!doctype html>
            <base href='https://example.org/first/'>
            <script type=module>window.firstResolve = import.meta.resolve;</script>
            <script>document.querySelector('base').href = 'https://example.org/second/';</script>
            <script type=module>window.secondResolve = import.meta.resolve;</script>"#)?;
        assert_eq!(
            renderer.evaluate_script_sync(
                "[firstResolve, firstResolve, secondResolve, firstResolve].map(f => f('./x')).join(',')"
            )?,
            "https://example.org/first/x,https://example.org/first/x,https://example.org/second/x,https://example.org/first/x"
        );
        Ok(())
    }

    #[test]
    fn servo_v8_linking_smoke() {
        let mut renderer = ServoRenderer::new(800, 600).expect("servo renderer");
        renderer
            .navigate(
                "data:text/html,<html><head><title>RV8%20Link</title><script type=module>window.moduleResult=await Promise.resolve(42)</script></head><body><h1>Hello%20RV8</h1><p>Visible%20content</p></body></html>",
            )
            .expect("navigate data page");
        assert_eq!(
            renderer
                .evaluate_script_sync("window === globalThis && moduleResult")
                .expect("module writes a page global"),
            "42"
        );
        let frame = renderer.capture_frame(1).expect("frame");
        assert_eq!(frame.width, 800);
        assert_eq!(frame.height, 600);
        let non_white = frame
            .pixels
            .chunks_exact(4)
            .filter(|px| px[0] <= 245 || px[1] <= 245 || px[2] <= 245)
            .count();
        assert!(
            non_white > frame.pixels.len() / 4000,
            "expected visible non-white page pixels"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("document.readyState")
                .expect("readyState"),
            "complete"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("(() => 21 * 2)()")
                .expect("arrow function"),
            "42"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("['rv', 8].join('')")
                .expect("array join"),
            "rv8"
        );
        assert_eq!(
            renderer
                .evaluate_script_value_sync("1 + 1")
                .expect("typed numeric eval"),
            JsValue::Number(2.0)
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("document.title")
                .expect("document.title"),
            "RV8 Link"
        );
        let href = renderer
            .evaluate_script_sync("location.href")
            .expect("location.href");
        assert!(
            href.starts_with("data:text/html"),
            "expected data URL href, got: {href}"
        );
        assert_eq!(
            renderer
                .evaluate_in_page_scope("document.title")
                .expect("page-scope title"),
            "RV8 Link"
        );
        renderer.evaluate_in_page_scope("globalThis.runs=(globalThis.runs||0)+1;void 0").unwrap();
        assert_eq!(renderer.evaluate_script_sync("runs").unwrap(), "1");
        assert_eq!(
            renderer.evaluate_in_page_scope(
                "var n=0; addEventListener('x', function(){ n=1; }); dispatchEvent(new Event('x')); String(n)"
            ).expect("native EventTarget"),
            "1"
        );
        assert_eq!(
            renderer.evaluate_in_page_scope(r#"(() => {
                const options = {composed: true, detail: -3};
                const key = new KeyboardEvent('keydown', options);
                const input = new CompositionEvent('compositionupdate', {...options, data: 'あ'});
                return key.composed && key.detail === -3 && input.composed &&
                    input.detail === -3 && input.data === 'あ' && !input.isTrusted;
            })()"#).expect("UI event initialization"),
            "true"
        );
        assert_eq!(
            renderer.evaluate_in_page_scope(r#"(() => {
                const transfer = new DataTransfer();
                const drag = new DragEvent('drag', {dataTransfer: transfer, clientX: 42, view: window});
                const text = document.createEvent('TextEvent');
                text.initTextEvent('textInput', true, true, window, 'あ');
                document.body.addEventListener('textInput', () => text.initTextEvent('changed'), {once: true});
                document.body.dispatchEvent(text);
                const touch = new TouchEvent('touchstart');
                const lists = [touch.touches, touch.targetTouches, touch.changedTouches];
                return drag instanceof MouseEvent && drag.target === null && drag.clientX === 42 &&
                    drag.dataTransfer === transfer && text instanceof UIEvent && text.data === 'あ' &&
                    text.type === 'textInput' && text.view === window && new Set(lists).size === 3 &&
                    lists.every(list => list.length === 0) && touch.touches === lists[0];
            })()"#).expect("synthetic UI events"),
            "true"
        );
        assert_eq!(
            renderer.evaluate_in_page_scope(r#"(() => {
                const box = document.createElement('div');
                box.style.cssText = 'position:absolute;left:12px;top:31px;border:3px solid;padding:7px';
                document.body.append(box);
                const mouse = new MouseEvent('probe', {clientX:50, clientY:20});
                let offsets;
                box.addEventListener('probe', e => offsets = [e.offsetX, e.offsetY]);
                box.dispatchEvent(mouse);
                box.remove();
                return [...offsets, mouse.offsetX, mouse.offsetY].join();
            })()"#).expect("mouse offsets during and after dispatch"),
            "35,-14,50,20"
        );
        assert_eq!(
            renderer.evaluate_in_page_scope(r#"(() => {
                let reads = 0, reported, continued = false;
                const thrown = { get message() { ++reads; throw 42; } };
                const target = new EventTarget();
                window.addEventListener('error', e => {
                    e.preventDefault();
                    reported = e.error;
                }, {once: true});
                target.addEventListener('probe', () => { throw thrown; });
                target.addEventListener('probe', () => { continued = true; });
                target.dispatchEvent(new Event('probe'));
                return reads === 0 && reported === thrown && continued;
            })()"#).expect("listener exceptions preserve identity without reading getters"),
            "true"
        );
        assert_eq!(
            renderer.evaluate_in_page_scope(r#"(() => {
                let reads = 0;
                const options = Object.create({get bubbles() { ++reads; return true; }});
                const event = new Event('test', options);
                const sentinel = new Error('getter');
                try { new Event('test', {get cancelable() { throw sentinel; }}); }
                catch (error) {
                    return event.bubbles && !event.cancelable && reads === 1 && error === sentinel;
                }
                return false;
            })()"#).expect("WebIDL dictionary getters"),
            "true"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("typeof Promise")
                .expect("Promise type"),
            "function"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("JSON.stringify({a:1})")
                .expect("JSON.stringify"),
            "{\"a\":1}"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("[1,2,3].length")
                .expect("array length"),
            "3"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("Object.keys({a:1,b:2}).length")
                .expect("Object.keys"),
            "2"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("typeof Symbol")
                .expect("Symbol type"),
            "function"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("typeof Map")
                .expect("Map type"),
            "function"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("typeof Set")
                .expect("Set type"),
            "function"
        );
        assert_eq!(
            renderer
                .evaluate_script_sync("typeof Proxy")
                .expect("Proxy type"),
            "function"
        );
    }
    /// Not a pass/fail test — it inspects what Servo receives and dumps diagnostics.
    pub fn diagnose_page(renderer: &mut ServoRenderer, label: &str) {
        // Phase 1: ES syntax baseline — no optional chaining, no destructuring
        // to rule out parser issues
        let raw_checks = [
            ("typeof document !== 'undefined'", "has_document"),
            ("typeof document.body", "typeof_body"),
            ("typeof document.documentElement", "typeof_htmlel"),
            ("typeof document.getElementById", "typeof_getId"),
            ("typeof document.querySelector", "typeof_qs"),
            ("typeof document.querySelectorAll", "typeof_qsa"),
            ("typeof navigator", "typeof_nav"),
            ("typeof window", "typeof_win"),
            ("typeof window.innerWidth", "typeof_iw"),
            ("typeof window.innerHeight", "typeof_ih"),
            ("typeof document.cookie", "typeof_cookie"),
            ("typeof fetch", "typeof_fetch"),
            ("typeof Promise === 'function'", "has_Promise"),
            ("typeof Symbol === 'function'", "has_Symbol"),
            ("'serviceWorker' in window", "has_sw"),
            ("typeof Proxy === 'function'", "has_Proxy"),
        ];
        for (script, key) in &raw_checks {
            match renderer.evaluate_script_sync(script) {
                Ok(v) => println!("  [{label}] {key} = {v}"),
                Err(e) => println!("  [{label}] {key} = ERR: {e}"),
            }
        }
        // Phase 2: test new evaluate_in_page_scope fix
        println!("  [{label}] --- evaluate_in_page_scope ---");
        let fixed = [
            ("document.title", "doc_title_fixed"),
            ("typeof document", "typeof_doc_fixed"),
            ("typeof window", "typeof_win_fixed"),
            ("typeof navigator", "typeof_nav_fixed"),
            ("typeof location", "typeof_loc_fixed"),
            ("typeof fetch", "typeof_fetch_fixed"),
            ("typeof globalThis", "typeof_global_fixed"),
            ("document.URL.substring(0, 50)", "doc_url_fixed"),
        ];
        for (script, key) in &fixed {
            match renderer.evaluate_in_page_scope(script) {
                Ok(v) => println!("  [{label}] {key} = {v}"),
                Err(e) => println!("  [{label}] {key} = ERR: {e}"),
            }
        }

        // Phase 3: raw value tests — what does Servo actually return?
        let dom_checks = [
            ("document.title", "doc_title_raw"),
            ("typeof document", "typeof_doc"),
            ("typeof window", "typeof_win2"),
            ("typeof location", "typeof_loc"),
            ("typeof navigator", "typeof_nav2"),
            ("typeof this", "typeof_this"),
            ("this === undefined", "this_is_undef"),
            ("typeof globalThis", "typeof_global"),
            ("String(1+1)", "str_2"),
            ("typeof (1+1)", "typeof_2"),
        ];
        for (script, key) in &dom_checks {
            match renderer.evaluate_script_sync(script) {
                Ok(v) => println!("  [{label}] {key} = {v}"),
                Err(e) => println!("  [{label}] {key} = ERR: {e}"),
            }
        }
    }

    #[test]
    fn nested_blob_slices_stay_within_the_parent_after_url_creation() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(async () => {
                const blob = new Blob(['0123456789']);
                const part = blob.slice(2, 7);
                const read = async b => String.fromCharCode(...new Uint8Array(await b.arrayBuffer()));
                const check = async () => [part.size, await read(part.slice(-2)),
                    await read(part.slice(0, 50)), part.slice(6).size,
                    await read(new Blob([part.slice(1, -1)]))].join(':');
                const result = [await check(), await read(blob.slice(-8, -3).slice(-4, -1)),
                    await part.slice(-3).text()];
                const url = URL.createObjectURL(part);
                result.push(await part.slice(1, -1).text(), await check());
                URL.revokeObjectURL(url);
                window.slices = result.join('|');
            })().catch(error => window.slices = String(error))"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.slices",
            "5:56:23456:0:345|345|456|345|5:56:23456:0:345",
            "nested Blob slice bytes and size",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_delete_waits_for_open_connection_and_writer_before_reopening() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const log = [];
                const record = e => log.push(e.type, e.oldVersion, e.newVersion === null);
                const first = indexedDB.open('delete', 3);
                first.onupgradeneeded = () => first.result.createObjectStore('s');
                first.onsuccess = () => {
                    const db = first.result;
                    db.onversionchange = record;
                    const deletion = indexedDB.deleteDatabase('delete');
                    deletion.onblocked = e => {
                        record(e);
                        const tx = db.transaction('s', 'readwrite');
                        tx.oncomplete = () => log.push('complete');
                        tx.objectStore('s').put('pending', 1).onsuccess = () => log.push('write');
                        db.close();
                    };
                    deletion.onsuccess = record;
                    const reopen = indexedDB.open('delete');
                    reopen.onupgradeneeded = e => {
                        log.push(e.type, e.oldVersion, e.newVersion, reopen.result.objectStoreNames.length);
                    };
                    reopen.onsuccess = () => {
                        reopen.result.close();
                        window.rows = JSON.stringify(log);
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            r#"["versionchange",3,true,"blocked",3,true,"write","complete","success",3,true,"upgradeneeded",0,1,0]"#,
            "blocked delete waits for the closing writer before a queued open creates a fresh database",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_upgrade_waits_for_closing_writer_and_restores_deleted_rows() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const log = [];
                const first = indexedDB.open('upgrade', 1);
                first.onupgradeneeded = () => first.result.createObjectStore('s', {autoIncrement:true});
                first.onsuccess = () => {
                    const db = first.result;
                    const tx = db.transaction('s', 'readwrite');
                    tx.oncomplete = () => log.push('complete');
                    tx.objectStore('s').add('original').onsuccess = () => {
                        db.close();
                        const next = indexedDB.open('upgrade', 2);
                        next.onupgradeneeded = () => {
                            log.push('upgrade');
                            const s = next.transaction.objectStore('s');
                            s.get(1).onsuccess = e => log.push(e.target.result);
                            s.put('changed', 1).onsuccess = () => {
                                next.result.deleteObjectStore('s');
                                const replacement = next.result.createObjectStore('s', {autoIncrement:true});
                                try { s.get(1); } catch (error) { log.push(error.name); }
                                try { s.name = 'stale'; } catch (error) { log.push(error.name); }
                                replacement.add('new').onsuccess = () => next.transaction.abort();
                            };
                        };
                        next.onerror = () => {
                            log.push(next.error.name);
                            const read = indexedDB.open('upgrade');
                            read.onsuccess = () => {
                                log.push(read.result.version);
                                const store = read.result.transaction('s', 'readwrite').objectStore('s');
                                store.getAll().onsuccess = e => log.push(e.target.result);
                                store.add('probe').onsuccess = e => log.push(e.target.result);
                                store.transaction.oncomplete = () => {
                                    read.result.close();
                                    window.rows = JSON.stringify(log);
                                };
                            };
                        };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            r#"["complete","upgrade","original","InvalidStateError","InvalidStateError","AbortError",1,["original"],2]"#,
            "closing writer and aborted schema replacement",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_rename_preserves_rows_and_store_local_indexes() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const open = indexedDB.open('rename', 1);
                open.onupgradeneeded = () => {
                    const s = open.result.createObjectStore('old', {autoIncrement:true});
                    s.createIndex('by', 'a');
                    open.result.createObjectStore('other').createIndex('by', 'b');
                    s.add({a:42});
                    s.name = 'new';
                };
                open.onsuccess = () => {
                    open.result.close();
                    const read = indexedDB.open('rename');
                    read.onsuccess = () => {
                        const db = read.result;
                        const tx = db.transaction(['new', 'other'], 'readwrite');
                        const s = tx.objectStore('new');
                        const log = [Array.from(db.objectStoreNames), s.index('by').keyPath,
                                     tx.objectStore('other').index('by').keyPath];
                        s.get(1).onsuccess = e => log.push(e.target.result.a);
                        s.add({a:43}).onsuccess = e => log.push(e.target.result);
                        tx.oncomplete = () => { db.close(); window.rows = JSON.stringify(log); };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            r#"[["new","other"],"a","b",42,2]"#,
            "renamed store rows, generator and scoped index definitions after reopen",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_success_reaches_capture_listeners_without_target_listeners() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const open = indexedDB.open('capture', 1);
                open.onupgradeneeded = () => open.result.createObjectStore('rows');
                open.onsuccess = () => {
                    const db = open.result, log = [];
                    function write(key, parent) {
                        const tx = db.transaction('rows', 'readwrite');
                        const store = tx.objectStore('rows');
                        const request = store.add('value', key);
                        if (parent) {
                            const target = parent === 'db' ? db : tx;
                            target.addEventListener('success', event => {
                                log.push(parent, event.target === request, event.isTrusted);
                            }, {capture: true, once: true});
                        }
                        tx.oncomplete = () => {
                            log.push(request.readyState, request.result,
                                request.source === store, request.transaction === tx);
                            if (key === 1) write(2, 'tx');
                            else if (key === 2) write(3, 'db');
                            else { db.close(); window.rows = log.join('|'); }
                        };
                    }
                    write(1);
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            "done|1|true|true|tx|true|true|done|2|true|true|db|true|true|done|3|true|true",
            "completed results and capture-only IndexedDB success listeners",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_upgrade_backfills_multi_entry_index_across_batches() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const seed = indexedDB.open('backfill', 1);
                seed.onupgradeneeded = () => {
                    const store = seed.result.createObjectStore('rows', {
                        keyPath: 'meta.id', autoIncrement: true
                    });
                    store.createIndex('inline', ['tags', 'meta.id']);
                    for (let n = 1; n <= 260; n++) {
                        store.add({n, tags: ['shared', 'shared', 261 - n]});
                    }
                    store.add({});
                    store.add({tags: [null]});
                };
                seed.onsuccess = () => {
                    seed.result.close();
                    const upgrade = indexedDB.open('backfill', 2);
                    upgrade.onupgradeneeded = () => {
                        const store = upgrade.transaction.objectStore('rows');
                        store.createIndex('byTag', 'tags', {multiEntry: true});
                        store.createIndex('backfilled', ['tags', 'meta.id']);
                    };
                    upgrade.onsuccess = () => {
                        upgrade.result.close();
                        const read = indexedDB.open('backfill');
                        read.onsuccess = () => {
                            const db = read.result;
                            const store = db.transaction('rows').objectStore('rows');
                            const index = store.index('byTag');
                            const total = index.count(), shared = index.count('shared');
                            const first = index.getKey('shared');
                            const keys = [133, 132, 5, 4, 1].map(tag => index.getKey(tag));
                            const last = index.get(1);
                            const compound = ['inline', 'backfilled'].flatMap(name => {
                                const idx = store.index(name);
                                return [idx.count(), idx.getKey([['shared', 'shared', 4], 257])];
                            });
                            store.transaction.oncomplete = () => {
                                window.rows = [total.result, shared.result, first.result,
                                    ...keys.map(r => r.result), last.result.meta.id, last.result.n,
                                    ...compound.map(r => r.result),
                                    first.source === index, last.source === index].join('|');
                                db.close();
                            };
                        };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            "520|260|1|128|129|256|257|260|260|260|260|257|260|257|true|true",
            "backfilled index entries, generated keys and request sources after reopen",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_assigns_inline_keys_when_the_writer_starts() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const open = indexedDB.open('overlap');
                open.onupgradeneeded = () => open.result.createObjectStore('s', {
                    keyPath: 'meta.id', autoIncrement: true
                });
                open.onsuccess = () => {
                    const db = open.result;
                    const write = () => db.transaction('s', 'readwrite');
                    const first = write();
                    first.objectStore('s').put({v:'first'}).onsuccess = () => {
                        const second = write();
                        const put = second.objectStore('s').put({v:'second'});
                        second.oncomplete = () => {
                            const s = db.transaction('s').objectStore('s');
                            const all = s.getAll(), one = s.get(2), records = s.getAllRecords();
                            const last = s.openCursor(null, 'prev');
                            s.transaction.oncomplete = () => {
                                window.rows = [put.result, ...all.result.map(r => r.v + r.meta.id),
                                    one.result.meta.id, records.result[1].value.meta.id,
                                    last.result.value.meta.id].join('|');
                                db.close();
                            };
                        };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            "2|first1|second2|2|2|2",
            "overlapping writes and generated keys on every read path",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_generators_follow_successful_writes_across_store_switches() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const open = indexedDB.open('generators');
                open.onupgradeneeded = () => {
                    for (const name of ['a', 'b']) {
                        const store = open.result.createObjectStore(name, {autoIncrement: true});
                        store.createIndex('unique', 'tag', {unique: true});
                    }
                };
                open.onsuccess = () => {
                    const db = open.result;
                    const tx = db.transaction(['a', 'b'], 'readwrite');
                    const a = tx.objectStore('a'), b = tx.objectStore('b');
                    const first = a.add({tag: 'x'});
                    const duplicate = a.add({tag: 'x'}, 100);
                    duplicate.onerror = e => {
                        e.preventDefault();
                        const next = a.add({tag: 'y'});
                        const other = b.add({tag: 'x'});
                        const last = a.add({tag: 'z'});
                        tx.oncomplete = () => {
                            window.keys = [duplicate.error.name, first.result, next.result,
                                other.result, last.result].join('|');
                            db.close();
                        };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.keys",
            "ConstraintError|1|2|1|3",
            "a canceled unique constraint error must not advance either store's generator",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_registers_writers_before_their_first_request() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const a = indexedDB.open('order', 1);
                a.onupgradeneeded = () => a.result.createObjectStore('s', {autoIncrement:true});
                a.onsuccess = () => {
                    const b = indexedDB.open('order');
                    b.onsuccess = () => {
                        const first = a.result.transaction('s', 'readwrite');
                        a.result.transaction('s', 'readwrite');
                        const second = b.result.transaction('s', 'readwrite');
                        a.result.close();
                        second.objectStore('s').add('second');
                        first.objectStore('s').add('first');
                        b.result.close();
                        const upgrade = indexedDB.open('order', 2);
                        upgrade.onupgradeneeded = () => {
                            const read = upgrade.transaction.objectStore('s').getAll();
                            read.onsuccess = () => { window.rows = read.result.join('|'); };
                        };
                        upgrade.onsuccess = () => upgrade.result.close();
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            "first|second",
            "transaction creation order across closing connections and an empty writer",
        )
    }

    #[cfg(feature = "experimental-indexeddb")]
    #[test]
    fn indexeddb_worker_shutdown_rolls_back_and_releases_the_writer() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const open = indexedDB.open('worker');
                open.onupgradeneeded = () => {
                    open.result.createObjectStore('a');
                    open.result.createObjectStore('b');
                };
                open.onsuccess = () => {
                    const db = open.result;
                    const source = `const open = indexedDB.open('worker');
                        open.onsuccess = () => {
                            const store = open.result.transaction('a', 'readwrite').objectStore('a');
                            store.put('first', 1).onsuccess = () => {
                                store.put('second', 2);
                                postMessage('closing');
                                self.close();
                            };
                        };`;
                    const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
                    const worker = new Worker(url);
                    worker.onmessage = () => {
                        URL.revokeObjectURL(url);
                        const tx = db.transaction('b', 'readwrite');
                        tx.objectStore('b').put('live', 1);
                        tx.oncomplete = () => {
                            const read = db.transaction(['a', 'b']);
                            const a = read.objectStore('a').getAll(), b = read.objectStore('b').getAll();
                            read.oncomplete = () => {
                                window.rows = JSON.stringify([a.result, b.result]);
                                db.close();
                            };
                        };
                    };
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.rows",
            r#"[[],["live"]]"#,
            "worker rollback and disjoint writer completion",
        )
    }

    #[test]
    fn worker_transfers_preserve_mixed_buffer_order_and_views() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const source = `onmessage = ({data: [a, b, c, d]}) => {
                    b.buffer.resize(5);
                    b[4] = 31;
                    postMessage([a, b, c, d], [d.buffer, b.buffer, c, a.buffer]);
                }`;
                const url = URL.createObjectURL(new Blob([source], {type:'text/javascript'}));
                const worker = new Worker(url);
                const a = new Uint8Array([11, 12]);
                const b = new Uint8Array(new ArrayBuffer(2, {maxByteLength: 7}));
                const c = new ArrayBuffer(0);
                const d = new Uint8Array([21, 22, 23]).subarray(1);
                worker.onmessage = ({data: [x, y, z, w]}) => {
                    window.mixed = [a.length, b.length, d.length, x.join(','), y.length,
                        y[4], y.buffer.maxByteLength, z.byteLength, w.byteOffset, w.join(',')].join('|');
                    worker.terminate();
                    URL.revokeObjectURL(url);
                };
                worker.onerror = e => window.mixed = e.message;
                worker.postMessage([a, b, c, d], [a.buffer, c, b.buffer, d.buffer]);
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.mixed",
            "0|0|0|11,12|5|31|7|0|1|22,23",
            "worker transfer list order, resizable length and byte offset",
        )
    }

    #[test]
    fn terminating_busy_worker_releases_urls_without_firing_error() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const script = `const b = new Blob(['payload']);
                    postMessage([URL.createObjectURL(b), URL.createObjectURL(b)]);
                    const end = Date.now() + 5000;
                    while (Date.now() < end) {}`;
                const url = URL.createObjectURL(new Blob([script], {type:'text/javascript'}));
                const worker = new Worker(url);
                worker.onerror = e => window.workerError = e.message;
                worker.onmessage = async ({data: [a, b]}) => {
                    const claim = new Request(a);
                    worker.terminate();
                    worker.terminate();
                    URL.revokeObjectURL(url);
                    const read = u => fetch(u).then(r => r.text(), () => 'revoked');
                    const original = await read(claim);
                    do {
                        await new Promise(resolve => setTimeout(resolve, 20));
                        window.workerURLs = [original, await read(a), await read(b)].join('|');
                    } while (window.workerURLs !== 'payload|revoked|revoked');
                };
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.workerError || window.workerURLs",
            "payload|revoked|revoked",
            "worker termination and prior Blob request",
        )
    }

    #[test]
    fn blob_url_ranges_and_claims_are_local_to_the_slice() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(async () => {
                const parent = new Blob(['0123456789'], {type:'text/plain'});
                const part = parent.slice(2, 8, 'application/x-slice');
                const url = URL.createObjectURL(part);
                const other = URL.createObjectURL(part);
                if (url === other) throw Error('reused URL');
                const req = new Request(url, {headers:{Range:'bytes=1-3'}});
                URL.revokeObjectURL(url);
                const response = await fetch(req.clone());
                const fresh = await fetch(url).then(() => 'accepted', () => 'rejected');
                const sibling = await (await fetch(other)).text();
                URL.revokeObjectURL(other);
                window.sliceURL = [response.status, response.headers.get('Content-Range'),
                    response.headers.get('Content-Type'), await response.text(), fresh, sibling].join('|');
            })().catch(error => window.sliceURL = String(error))"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.sliceURL",
            "206|bytes 1-3/6|application/x-slice|345|rejected|234567",
            "independent slice URLs and revoked Request claim",
        )
    }

    #[test]
    fn writer_ready_tracks_backpressure_and_settles_after_write() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(async () => {
                const events = [];
                let inSink, drain;
                const writer = new WritableStream({
                    write(chunk) {
                        if (chunk === 'observe') inSink = writer.ready;
                        if (chunk === 'hold') return new Promise(resolve => drain = resolve);
                    }
                }).getWriter();
                const initial = writer.ready;
                await initial;
                const write = writer.write('observe');
                const pending = writer.ready;
                pending.then(() => events.push('ready'));
                write.then(() => events.push('write'));
                await Promise.all([write, pending]);
                if (pending === initial || pending !== inSink || pending !== writer.ready)
                    throw Error('observed ready identity');

                await writer.write('unobserved');
                const fresh = writer.ready;
                if (fresh === pending || fresh !== writer.ready) throw Error('stale ready');
                fresh.then(() => events.push('fresh'));
                await Promise.resolve();
                events.push('checkpoint');

                const held = writer.write('hold');
                const closing = writer.ready;
                const closed = writer.close();
                await closing;
                if (closing === fresh || closing !== writer.ready) throw Error('close ready identity');
                drain();
                await Promise.all([held, closed]);

                const other = new WritableStream().getWriter();
                const last = other.write(1);
                const released = other.ready;
                other.releaseLock();
                await released.catch(e => events.push(e.name));
                await last;
                window.readyEvents = events.join();
            })().catch(e => window.readyEvents = String(e)); 'started'"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.readyEvents",
            "write,ready,fresh,checkpoint,TypeError",
            "writer.ready identity and settlement order",
        )
    }

    #[test]
    fn terminal_stream_reads_release_iterator_locks_synchronously() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let locks = renderer.evaluate_script_sync(
            r#"(() => {
                const locks = [];
                const reads = [];
                for (const pending of [true, false]) {
                    for (const fail of [false, true]) {
                        let controller;
                        const stream = new ReadableStream({start(c) { controller = c; }});
                        const iterator = stream.values();
                        const reason = {};
                        let read = pending && iterator.next();
                        if (fail) controller.error(reason);
                        else controller.close();
                        if (!pending) read = iterator.next();
                        locks.push(stream.locked);
                        reads.push(read.then(r => !fail && r.done && r.value === undefined,
                                             e => fail && e === reason));
                    }
                }
                Promise.all(reads).then(results => window.readResults = results.join());
                return locks.join();
            })()"#,
        )?;
        assert_eq!(locks, "false,false,false,false");
        assert_eq!(renderer.evaluate_script_sync("window.readResults")?, "true,true,true,true");
        Ok(())
    }

    #[test]
    fn custom_document_timelines_follow_animation_frames() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const lag = new DocumentTimeline({originTime: 123.5});
                const lead = new DocumentTimeline({originTime: -9.25});
                const matches = time => time === document.timeline.currentTime &&
                    lag.currentTime === time - 123.5 && lead.currentTime === time + 9.25;
                requestAnimationFrame(first => {
                    const initial = matches(first);
                    requestAnimationFrame(second => {
                        window.framesMatched = initial && second > first && matches(second);
                    });
                });
            })()"#,
        )?;
        wait_for_page_value(&mut renderer, "window.framesMatched", "true", "timeline offsets")
    }

    #[test]
    fn css_modules_use_response_urls_and_importing_realms() -> Result<(), String> {
        let (local, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{local}/first"))?;
        renderer.evaluate_script_sync(r#"
            (async () => {
                const load = async url => (await import(url, {with: {type: 'css'}})).default;
                const sheet = await load('/alias.css');
                if (sheet !== await load('/alias.css')) return 'identity';
                document.adoptedStyleSheets = [sheet];
                const image = () => getComputedStyle(document.body).backgroundImage;
                if (!image().includes('/assets/pic.png')) return image();
                sheet.replaceSync('body { background-image: url(next.png) }');
                if (!image().includes('/assets/next.png')) return image();
                const parent = await load('/sheet.css');
                const frame = document.createElement('iframe');
                const ready = new Promise(resolve => frame.onload = resolve);
                frame.src = '/module-child';
                document.body.appendChild(frame);
                await ready;
                const child = frame.contentWindow, other = await child.loadSheet();
                if (Object.getPrototypeOf(other) !== child.CSSStyleSheet.prototype) return 'realm';
                for (const [doc, own, foreign] of [[document, parent, other], [child.document, other, parent]]) {
                    doc.adoptedStyleSheets = [own];
                    try { doc.adoptedStyleSheets = [foreign]; return 'foreign'; }
                    catch (e) { if (e.name !== 'NotAllowedError') return e.name; }
                    if (doc.adoptedStyleSheets[0] !== own) return 'partial';
                }
                return 'ok';
            })().then(value => window.moduleCheck = value, e => window.moduleCheck = String(e));
        "#)?;
        wait_for_page_value(&mut renderer, "window.moduleCheck", "ok", "CSS module realm")?;
        wait_for_page_value(
            &mut renderer,
            "performance.getEntriesByName(location.origin + '/sheet.css', 'resource')[0]?.initiatorType",
            "script",
            "CSS module fetch initiator",
        )
    }

    #[test]
    fn reenabling_a_stylesheet_link_installs_a_fresh_sheet() -> Result<(), String> {
        let (local, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{local}/first"))?;
        renderer.evaluate_script_sync(r#"
            const link = document.createElement('link');
            link.rel = 'stylesheet';
            link.href = '/sheet.css';
            window.loads = 0;
            link.onload = () => ++window.loads;
            document.head.append(link);
        "#)?;
        wait_for_page_value(&mut renderer, "window.loads", "1", "initial stylesheet")?;
        let detached = renderer.evaluate_script_sync(r#"
            const oldSheet = link.sheet;
            link.disabled = true;
            link.sheet === null && oldSheet.ownerNode === null && !oldSheet.disabled &&
                document.styleSheets.length === 0
        "#)?;
        assert_eq!(detached, "true");
        renderer.evaluate_script_sync("link.disabled = false")?;
        wait_for_page_value(&mut renderer, "window.loads", "2", "replacement stylesheet")?;
        assert_eq!(renderer.evaluate_script_sync(r#"
            link.sheet !== oldSheet && link.sheet.ownerNode === link && oldSheet.ownerNode === null &&
                document.styleSheets.length === 1 && document.styleSheets[0] === link.sheet
        "#)?, "true");
        Ok(())
    }

    #[test]
    fn imported_stylesheets_keep_independent_access_and_media() -> Result<(), String> {
        let (local, _server) = start_session_server();
        let (other, _remote) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{local}/first"))?;
        renderer.evaluate_script_sync(&format!(r#"
            const style = document.createElement('style');
            style.onload = () => window.importsReady = true;
            style.textContent = `@import '/sheet.css'; @import 'http://{other}/sheet.css';
                @import '/skip.css' supports(not (display: block)) print;`;
            document.head.appendChild(style);
            window.pendingMedia = style.sheet.cssRules[0].media;
        "#))?;
        wait_for_page_value(&mut renderer, "window.importsReady", "true", "CSS imports")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const [first, second, skipped] = document.styleSheets[0].cssRules;
            if (skipped.styleSheet !== null || skipped.href !== '/skip.css' ||
                skipped.supportsText !== 'not (display: block)' ||
                skipped.media.mediaText !== 'print') return 'unsupported import';
            const local = first.styleSheet, remote = second.styleSheet;
            const media = local.media;
            local.media = 'screen';
            if (local.media !== media || media.mediaText !== 'screen') return 'media';
            if (first.media !== pendingMedia || pendingMedia.mediaText !== 'screen') return 'pending';
            first.media = 'print';
            if (media.mediaText !== 'print') return 'forwarded media';
            if (local.ownerRule !== first || local.cssRules.length !== 1) return 'owner';
            for (const op of [() => remote.cssRules, () => remote.deleteRule(0),
                              () => remote.insertRule('i {}')]) {
                try { op(); return 'readable'; }
                catch (e) { if (e.name !== 'SecurityError') return e.name; }
            }
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn detached_groups_keep_descendant_rule_links_without_a_sheet() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync('@media all { a {} b {} } @keyframes x { from { opacity: 0 } to { opacity: 1 } }');
            const [group, frames] = sheet.cssRules;
            const a = group.cssRules[0], from = frames.cssRules[0];
            if (a.parentRule !== group || from.parentRule !== frames ||
                from.parentStyleSheet !== sheet) return 'attached';
            sheet.deleteRule(0);
            if (a.parentRule !== group || a.parentStyleSheet !== null ||
                group.cssRules[1].parentStyleSheet !== null) return 'detached group';
            group.deleteRule(0);
            frames.deleteRule('from');
            if (a.parentRule !== null || from.parentRule !== null ||
                from.parentStyleSheet !== null) return 'removed children';
            sheet.replaceSync('p {}');
            const to = frames.cssRules[0];
            if (to.parentRule !== frames || to.parentStyleSheet !== null) return 'late reflection';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn css_escape_preserves_wide_units_between_ascii_escapes() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const cases = [
                ['0\ud800 \udfff', '\\30 \ud800\\ \udfff'],
                ['-\ud8000', '-\ud8000'],
                ['-1界-1', '-\\31 界-1'],
                ['\0\ufffd\ud800\0', '\ufffd\ufffd\ud800\ufffd'],
            ];
            return cases.every(([input, expected]) => CSS.escape(input) === expected);
        })()"#)?;
        assert_eq!(result, "true");
        Ok(())
    }

    #[test]
    fn nested_frame_style_reads_apply_size_before_deferred_events() -> Result<(), String> {
        let (address, _server) = start_session_server();
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate(&format!("http://{address}/first"))?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const outer = document.createElement('iframe');
            outer.width = '100';
            document.body.append(outer);
            const doc = outer.contentDocument;
            doc.body.style.margin = '0';
            const inner = doc.createElement('iframe');
            inner.style.cssText = 'width:100%;border:none';
            doc.body.append(inner);
            const win = inner.contentWindow;
            win.document.body.innerHTML = '<style>body {margin:0;--base:1} @media(min-width:150px) {body {--wide:1}}</style>';
            const style = win.getComputedStyle(win.document.body);
            const wide = () => Array.from(style).includes('--wide');
            const mq = win.matchMedia('(min-width:150px)');
            if (wide() || mq.matches || style.width !== '100px') return 'initial';
            window.frameEvents = [];
            win.onresize = () => frameEvents.push('resize:' + mq.matches);
            mq.onchange = e => frameEvents.push('change:' + e.matches);
            outer.width = '200';
            if (!wide() || !mq.matches || style.width !== '200px') return 'grow';
            outer.width = '100';
            if (mq.matches || wide() || win.innerWidth !== 100) return 'shrink';
            outer.width = '220';
            if (win.innerWidth !== 220 || !mq.matches || !wide()) return 'final';
            window.repeatResize = () => {
                frameEvents.length = 0;
                for (let i = 0; i < 16; ++i) {
                    outer.width = '100';
                    if (win.innerWidth !== 100) return 'shrink';
                    outer.width = '220';
                    if (win.innerWidth !== 220) return 'grow';
                }
                requestAnimationFrame(() => requestAnimationFrame(() => {
                    window.settledEvents = frameEvents.join(',');
                }));
                return frameEvents.length ? 'synchronous' : 'ok';
            };
            return frameEvents.length ? 'synchronous' : 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        wait_for_page_value(
            &mut renderer,
            "frameEvents.join(',')",
            "resize:true,change:true",
            "nested viewport events",
        )?;
        assert_eq!(renderer.evaluate_script_sync("repeatResize()")?, "ok");
        wait_for_page_value(
            &mut renderer,
            "window.settledEvents || 'pending'",
            "resize:true,change:true",
            "coalesced nested viewport events",
        )
    }

    #[test]
    fn computed_property_names_follow_inheritance_and_live_edits() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<style>b::before { content:'x'; --pseudo: 1 }</style><body><div><b></b></div></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const el = document.querySelector('b'), parent = el.parentElement;
            parent.style.cssText = Array.from({length: 16}, (_, i) => `--k${i}: ${i}`).join(';');
            el.style.cssText = '--k0: 99; --k1: var(--missing); --empty: ;';
            const style = getComputedStyle(el);
            const names = s => Array.from(s).filter(n => n.startsWith('--'));
            const initial = names(style);
            if (initial.length !== 16 || new Set(initial).size !== 16 ||
                initial.includes('--k1') || !initial.includes('--empty')) return 'override';
            const pseudo = getComputedStyle(el, '::before');
            if (!names(pseudo).includes('--pseudo')) return 'pseudo';
            document.querySelector('style').sheet.cssRules[0].style.removeProperty('--pseudo');
            void el.offsetWidth;
            if (names(pseudo).includes('--pseudo')) return 'stale pseudo';
            el.style.removeProperty('--k1');
            if (!names(style).includes('--k1')) return 'removed';
            parent.style.display = 'none';
            parent.style.setProperty('--hidden', '1');
            if (!names(style).includes('--hidden')) return 'hidden';
            if (style[style.length] !== undefined || style.item(style.length) !== '') return 'bounds';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn retained_property_names_follow_adoption_after_layout() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body style='--outer:1'><b></b><iframe></iframe>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const el = document.querySelector('b');
            const inner = document.querySelector('iframe').contentDocument.body;
            inner.style.setProperty('--inner', '1');
            const style = getComputedStyle(el);
            const names = () => Array.from(style).filter(n => n.startsWith('--')).join();
            if (names() !== '--outer') return 'initial';
            inner.appendChild(el);
            void inner.offsetWidth;
            if (names() !== '--inner') return 'adopted';
            document.body.appendChild(el);
            void el.offsetWidth;
            return names();
        })()"#)?;
        assert_eq!(result, "--outer");
        Ok(())
    }

    #[test]
    fn computed_pseudo_styles_follow_the_cascade_without_generated_boxes() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body><div></div></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const div = document.querySelector('div');
            div.style.cssText = 'display:flex;position:relative;color:red';
            const before = getComputedStyle(div, String.raw`::\000042efore`);
            if (before.display !== 'block' || before.position !== 'static' ||
                before.width !== 'auto' || before.color !== 'rgb(255, 0, 0)') return 'initial';
            const style = document.head.appendChild(document.createElement('style'));
            style.textContent = 'div::before { color: green; content: none }';
            if (before.color !== 'rgb(0, 128, 0)') return 'suppressed';
            style.textContent = 'div::before { content: "x"; color: blue }';
            if (before.color !== 'rgb(0, 0, 255)') return 'generated';
            style.remove();
            if (before.color !== 'rgb(255, 0, 0)') return 'removed';
            for (const invalid of [': :before', ':: before', '::before ', ':marker', '::before(x)'])
                if (getComputedStyle(div, invalid).length !== 0) return invalid;
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn retained_computed_styles_follow_slot_assignment_and_reattachment() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body><div><b></b></div></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const host = document.querySelector('div'), child = host.firstChild;
            const shadow = host.attachShadow({mode: 'open'});
            shadow.innerHTML = '<slot name="x"><i></i></slot>';
            const style = getComputedStyle(child);
            const fallback = getComputedStyle(shadow.querySelector('i'));
            const empty = s => s.length === 0 && s[0] === undefined && s.item(0) === '' && s.color === '';
            const visible = s => s.length > 0 && s[0] === s.item(0) && s.color !== '';
            if (!empty(style) || !visible(fallback)) return 'unassigned';
            child.slot = 'x';
            if (!visible(style) || !empty(fallback)) return 'assigned';
            host.remove();
            if (!empty(style) || !empty(fallback)) return 'detached';
            document.body.append(host);
            if (!visible(style) || !empty(fallback)) return 'reattached';
            child.removeAttribute('slot');
            if (!empty(style) || !visible(fallback)) return 'fallback';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn stylesheet_titles_follow_owners_without_replacing_the_sheet() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body><div></div></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const add = (parent, title) => {
                const node = document.createElement('style');
                node.title = title;
                node.textContent = 'i { color: red }';
                parent.appendChild(node);
                return node;
            };
            const shadow = document.querySelector('div').attachShadow({mode:'open'});
            if (add(shadow, 'shadow').sheet.title !== null) return 'shadow';
            const first = add(document.head, 'one'), second = add(document.head, 'two');
            const sheet = second.sheet, rule = sheet.cssRules[0];
            if (first.sheet.disabled || !sheet.disabled) return 'selection';
            sheet.disabled = false;
            second.title = 'three';
            rule.style.color = 'green';
            if (sheet !== second.sheet || sheet.title !== 'three' || sheet.disabled ||
                sheet.cssRules[0] !== rule) return 'renamed';
            second.remove();
            second.removeAttribute('title');
            if (sheet.ownerNode !== null || sheet.title !== 'three') return 'detached';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn sticky_insets_follow_the_scroller_content_edges() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const outer = document.body.appendChild(document.createElement('div'));
            outer.style.cssText = 'width:200px;height:100px;padding:10px 20px 30px 40px;overflow:hidden;border:3px solid';
            outer.innerHTML = '<div style="width:700px;height:800px"><div style="position:sticky;top:50%;left:50%;width:10px;height:10px"></div></div>';
            const child = outer.firstChild.firstChild;
            const check = (top, left, y, x) => {
                const style = getComputedStyle(child);
                const a = outer.getBoundingClientRect(), b = child.getBoundingClientRect();
                return style.top === `${top}px` && style.left === `${left}px` &&
                    b.top - a.top === y && b.left - a.left === x;
            };
            if (!check(50, 100, 63, 143)) return 'initial';
            outer.scrollTop = 90;
            outer.scrollLeft = 140;
            if (!check(50, 100, 63, 143)) return 'scroll';
            outer.style.padding = '1px 2px';
            if (!check(50, 100, 54, 105)) return 'padding';
            outer.style.height = '160px';
            outer.style.width = '240px';
            if (!check(80, 120, 84, 125)) return 'resize';
            child.style.display = 'inline-block';
            child.style.verticalAlign = 'top';
            const spacer = document.createElement('div');
            spacer.style.height = '20px';
            child.before(spacer);
            return check(80, 120, 84, 125) ? 'ok' : 'anonymous line';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn text_edits_preserve_utf16_boundaries_and_observer_values() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const root = document.createElement('div');
            const text = root.appendChild(new Text('A😀B'));
            const observer = new MutationObserver(() => {});
            observer.observe(text, {characterData: true, characterDataOldValue: true});
            if (text.length !== 4) return 'length';
            const tail = text.splitText(2);
            if (text.length !== 2 || text.data !== 'A\ud83d' || tail.data !== '\ude00B' ||
                text.wholeText !== 'A😀B' || root.textContent !== 'A😀B') return 'split';
            const range = document.createRange();
            range.setStart(text, 1);
            range.setEnd(tail, 1);
            if (range.toString() !== '😀') return 'range';
            root.normalize();
            if (text.length !== 4 || text.data !== 'A😀B' || range.toString() !== '😀')
                return 'normalize';
            text.replaceData(1, 1, 'xy');
            if (text.length !== 5 || text.cloneNode().data !== 'Axy\ude00B') return 'replace';
            const records = observer.takeRecords();
            if (records.length !== 3 || records[1].oldValue !== 'A\ud83d') return 'observer';
            text.data = null;
            if (text.data !== '') return 'null conversion';
            text.data = {toString() { tail.data = 'inner\ud800'; return 'outer'; }};
            if (text.data !== 'outer' || tail.data !== 'inner\ud800') return 'nested setter';
            const failure = new Error('conversion');
            try {
                text.data = {toString() { throw failure; }};
                return 'missing exception';
            } catch (e) {
                if (e !== failure || text.data !== 'outer') return 'failed conversion';
            }
            text.data = 'é\0界';
            text.appendData('!');
            if (text.data !== 'é\0界!' || text.length !== 4) return 'setter and method';
            for (const value of ['😀', 'abcd', '界!', '\ud800!', 'éé', '']) {
                text.data = value;
                if (text.length !== value.length || text.data !== value) return 'setter length';
                text.appendData('😀');
                if (text.length !== value.length + 2) return 'append length';
            }
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn mathml_inline_style_stays_live_across_assignment_and_attribute_edits() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            if (!Object.hasOwn(MathMLElement.prototype, 'style')) return 'prototype';
            const mi = document.createElementNS('http://www.w3.org/1998/Math/MathML', 'mi');
            const style = mi.style;
            mi.style = 'color: red';
            if (mi.style !== style || style.color !== 'red') return 'forwarded assignment';
            mi.setAttribute('style', 'color: blue');
            if (style.color !== 'blue') return 'attribute edit';
            style.color = 'green';
            if (mi.getAttribute('style') !== 'color: green;') return 'declaration edit';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn font_face_descriptors_follow_their_rule_across_shared_sheet_edits() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const [a, b] = [1, 2].map(() => {
                const node = document.createElement('style');
                node.textContent = '@font-face {font-family: Test; src: local(Example)}';
                document.head.append(node);
                return node.sheet;
            });
            const rule = a.cssRules[0], style = rule.style, other = b.cssRules[0].style;
            style.fontWeight = '200 500';
            style.fontWeight = '100 junk';
            style.setProperty('font-display', 'swap', 'important');
            if (style.fontWeight !== '200 500' || style.fontDisplay || other.fontWeight)
                return 'descriptor edit';
            rule.style = 'font-family: Last; src: local(Last)';
            if (rule.style !== style || style.fontFamily !== 'Last' || style.fontWeight ||
                other.fontFamily !== 'Test') return 'replacement';
            a.deleteRule(0);
            style.fontFamily = 'After';
            if (style.parentRule !== rule || !rule.cssText.includes('After') ||
                other.fontFamily !== 'Test') return 'detached';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn shared_style_edits_preserve_wrappers_and_isolate_the_other_sheet() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body><b></b></body>")?;
        let result = renderer.evaluate_script_sync(r#"(() => {
            const [a, b] = [1, 2].map(() => {
                const node = document.createElement('style');
                node.textContent = 'i { color: red }';
                document.head.append(node);
                return node;
            });
            const sheet = a.sheet, list = sheet.cssRules, rule = list[0], style = rule.style;
            const other = b.sheet.cssRules[0];
            if (rule.selectorText !== 'i' || style.color !== 'red') return 'initial';
            if (style.parentRule !== rule || a.style.parentRule !== null) return 'parent';
            for (let i = 0; i < 160; ++i) {
                const transient = document.createElement('style');
                transient.textContent = `.temp${i} { color: green }`;
                document.head.append(transient);
                transient.remove();
            }
            rule.selectorText = 'b';
            if (sheet !== a.sheet || sheet.ownerNode !== a || list !== sheet.cssRules ||
                rule !== list[0] || rule.style !== style) return 'identity';
            style.color = 'blue';
            if (other.selectorText !== 'i' || other.style.color !== 'red') return 'shared';
            if (getComputedStyle(document.querySelector('b')).color !== 'rgb(0, 0, 255)')
                return 'cascade';
            a.remove();
            if (sheet.ownerNode !== null || a.sheet !== null) return 'detach';
            if (style.parentRule !== rule || other.style.parentRule !== other) return 'retained parent';
            return 'ok';
        })()"#)?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn retained_stylesheet_lists_follow_replacements_and_tail_edits() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body><b></b><div></div></body>")?;
        let result = renderer.evaluate_script_sync(
            r#"(() => {
                const red = new CSSStyleSheet(), blue = new CSSStyleSheet();
                red.replaceSync('i { color: green }');
                const rules = red.cssRules, old = rules[0];
                red.replaceSync('b { color: red } i { color: blue }');
                if (rules !== red.cssRules || rules.length !== 2 || old.parentStyleSheet !== null ||
                    old.selectorText !== 'i' || rules[0].selectorText !== 'b') return 'stale rules';
                blue.replaceSync('b { color: blue }');
                const shadow = document.querySelector('div').attachShadow({mode:'open'});
                shadow.appendChild(document.createElement('b'));
                for (const root of [document, shadow]) {
                    const list = root.adoptedStyleSheets;
                    const color = () => getComputedStyle(root.querySelector('b')).color;
                    root.adoptedStyleSheets = [red];
                    list.push(blue, red);
                    if (list !== root.adoptedStyleSheets || color() !== 'rgb(255, 0, 0)') return 'order';
                    if (list.pop() !== red || color() !== 'rgb(0, 0, 255)') return 'duplicate';
                    try { list[1] = document.body; return 'accepted invalid sheet'; }
                    catch (e) { if (!(e instanceof TypeError)) return e.name; }
                    if (list[1] !== blue || color() !== 'rgb(0, 0, 255)') return 'partial edit';
                    list.length = 1;
                    if (root.styleSheets.length || color() !== 'rgb(255, 0, 0)') return 'truncation';
                }
                return 'ok';
            })()"#,
        )?;
        assert_eq!(result, "ok");
        Ok(())
    }

    #[test]
    fn retained_search_params_follow_href_replacement() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        let result = renderer.evaluate_script_sync(
            r#"(() => {
                const url = new URL('https://a.test/?old=1');
                const params = url.searchParams;
                params.append('old', '2');
                url.href = 'https://b.test/?new=2%203&new=~#frag';
                if (params !== url.searchParams) return 'lost identity';
                params.append('last', 'a b');
                params.append('last', '+&');
                const updated = url.href;
                url.search = '?a=%2f&&b';
                params.append('x', '');
                if (url.search !== '?a=%2F&b=&x=') return 'stale query';
                params.delete('a');
                params.append('a', '1');
                if (url.search !== '?b=&x=&a=1') return 'stale deletion';
                params.set('a', 'lost');
                url.href = 'https://c.test/?b=&x=&a=1';
                if (params.get('a') !== '1') return 'pending edit survived replacement';
                params.append('b', 'duplicate');
                params.set('b', 'changed');
                params.sort();
                url.hash = 'after';
                if (url.toJSON() !== 'https://c.test/?a=1&b=changed&x=#after') return 'stale sort';
                params.append('last', 'x y');
                if (url.search !== '?a=1&b=changed&x=&last=x+y') return 'stale suffix';
                params.delete('x');
                url.search = '?raw=~';
                if (url.search !== '?raw=~') return 'eager normalization';
                params.delete('missing');
                if (url.search !== '?raw=%7E') return 'missing normalization';
                url.href = 'https://c.test/';
                return updated + ':' + params.size;
            })()"#,
        )?;
        assert_eq!(result, "https://b.test/?new=2+3&new=%7E&last=a+b&last=%2B%26#frag:0");
        Ok(())
    }

    #[test]
    fn lazy_images_preserve_the_pages_observer_globals() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(() => {
                const observer = window.IntersectionObserver;
                const entry = window.IntersectionObserverEntry;
                const image = new Image();
                image.loading = 'lazy';
                image.onload = () => window.observerCheck = [image.naturalWidth,
                    window.IntersectionObserver === observer,
                    window.IntersectionObserverEntry === entry].join();
                image.src = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==';
                document.body.appendChild(image);
                return 'started';
            })()"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.observerCheck",
            "1,true,true",
            "lazy image load preserves the original observer globals",
        )
    }

    #[test]
    fn shared_image_loads_preserve_events_and_decodes() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(async () => {
                const gif = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==';
                const parent = document.createElement('div');
                const child = new Image();
                parent.appendChild(child);
                const events = [];
                parent.addEventListener('load', e => events.push(e.target === child), true);
                const detached = new Image();
                detached.onload = () => events.push('load');
                detached.addEventListener('loadend', () => events.push('end'));
                const group = [child, detached, ...Array.from({length: 30}, () => new Image())];
                for (const image of group) image.src = gif;
                await Promise.all(group.map(image => image.decode()));
                const broken = new Image();
                broken.onerror = () => events.push('error');
                broken.src = 'data:image/gif,broken';
                await broken.decode().catch(e => events.push(e.name));
                window.imageEvents = [group.filter(i => i.naturalWidth === 1).length,
                                      ...events.sort()].join();
            })().catch(e => window.imageEvents = String(e)); 'started'"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.imageEvents",
            "32,EncodingError,end,error,load,true",
            "shared image decodes, detached listeners and parent capture",
        )
    }

    #[test]
    fn responsive_images_follow_density_and_atomic_moves() -> Result<(), String> {
        let mut renderer = ServoRenderer::new(800, 600)?;
        renderer.navigate("data:text/html,<body></body>")?;
        renderer.evaluate_script_sync(
            r#"(async () => {
                const images = [
                    'data:,a 0.25x, data:,b 0.75x, data:,c 0.5x',
                    'data:,a 3x, data:,b 1.5x, data:,c 1.75x',
                    'data:,a 0.5x, data:,b 2x, data:,c 1.25x',
                    'data:,a 1.4x, data:,b 1.4x, data:,c 0.1x',
                    'data:,a 10w, data:,b 40w, data:,c 25w',
                ].map(set => {
                    const image = new Image();
                    image.sizes = '20px';
                    image.srcset = set;
                    return image;
                });
                const left = document.createElement('picture');
                const right = document.createElement('picture');
                const source = document.createElement('source');
                const a = new Image(), b = new Image();
                document.body.append(left, right);
                source.srcset = 'data:,s';
                a.src = 'data:,a';
                b.src = 'data:,b';
                left.append(source, a);
                right.append(b);
                await Promise.resolve();
                const urls = images.map(i => i.currentSrc);
                urls.push(a.currentSrc, b.currentSrc);
                right.moveBefore(source, b);
                await Promise.resolve();
                urls.push(a.currentSrc, b.currentSrc);
                right.moveBefore(source, null);
                await Promise.resolve();
                urls.push(a.currentSrc, b.currentSrc);
                window.selected = urls.join('|');
            })().catch(e => window.selected = String(e)); 'started'"#,
        )?;
        wait_for_page_value(
            &mut renderer,
            "window.selected",
            "data:,b|data:,b|data:,c|data:,a|data:,c|data:,s|data:,b|data:,a|data:,s|data:,a|data:,b",
            "responsive image selection at each promise continuation",
        )
    }

    #[test]
    fn test_evaluate_script_sync_edge_cases() {
        let mut renderer = ServoRenderer::new(800, 600).expect("servo renderer");

        // 1. Error before navigation (raw)
        let res = renderer.evaluate_script_sync("1 + 1");
        assert!(res.is_err(), "Expected error before navigation");
        assert_eq!(res.unwrap_err(), "JavaScript evaluation requested before navigation");

        // 2. Error before navigation
        let res = renderer.evaluate_script_sync("document.title");
        assert!(res.is_err(), "Expected error before navigation");
        assert_eq!(res.unwrap_err(), "JavaScript evaluation requested before navigation");

        // Navigate to establish context
        renderer
            .navigate("data:text/html,<html><body></body></html>")
            .expect("navigate data page");

        // Ensure navigation settled
        assert_eq!(
            renderer
                .evaluate_script_sync("document.readyState")
                .expect("ready state"),
            "complete"
        );

        // 3. Syntax error
        let res = renderer.evaluate_script_sync("]invalid[");
        assert!(res.is_err(), "Expected error on invalid syntax");

        // 4. Runtime exception
        let res = renderer.evaluate_script_sync("throw new Error('test_error')");
        assert!(res.is_err(), "Expected error on exception");
    }

    #[test]
    #[ignore = "diagnose google.com rendering"]
    fn diagnose_google() {
        let mut renderer = ServoRenderer::new(1280, 800).expect("servo renderer");
        renderer
            .navigate("https://google.com")
            .expect("navigate google.com");
        diagnose_page(&mut renderer, "google");
        let frame = renderer.capture_frame(1).expect("frame");
        let total = frame.pixels.len() / 4;
        let rgba = &frame.pixels;
        let mut color_buckets: std::collections::HashMap<u32, u32> =
            std::collections::HashMap::new();
        for px in rgba.chunks_exact(4) {
            let key = ((px[0] as u32) << 16) | ((px[1] as u32) << 8) | (px[2] as u32);
            *color_buckets.entry(key >> 4).or_insert(0) += 1; // bucket by upper 4 bits per channel
        }
        let total_mapped: u32 = color_buckets.values().sum();
        println!(
            "  [google] frame {}x{} = {} pixels, {} unique color buckets",
            frame.width,
            frame.height,
            total,
            color_buckets.len()
        );
        let mut sorted: Vec<_> = color_buckets.into_iter().collect();
        sorted.sort_by_key(|&(_, count)| std::cmp::Reverse(count));
        for (color_bucket, count) in sorted.iter().take(12) {
            let r = (color_bucket >> 16) << 4;
            let g = ((color_bucket >> 8) & 0xFF) << 4;
            let b = (color_bucket & 0xFF) << 4;
            let pct = (*count as f64) / (total_mapped as f64) * 100.0;
            println!("  [google]   {:.1}%  rgb({r},{g},{b})", pct,);
        }
    }

    #[test]
    #[ignore = "google.com — run with --ignored to check google rendering"]
    fn google_com_renders_homepage() {
        let mut renderer = ServoRenderer::new(1280, 800).expect("servo renderer");
        renderer
            .navigate("https://google.com")
            .expect("navigate google.com");
        assert_eq!(
            renderer
                .evaluate_script_sync("document.readyState")
                .expect("ready state"),
            "complete"
        );
        let title = renderer
            .evaluate_script_sync("document.title")
            .expect("title");
        assert!(
            title.contains("Google"),
            "expected 'Google' in title, got: {}",
            title
        );
        let frame = renderer.capture_frame(1).expect("frame after google.com");
        let total = frame.pixels.len() / 4;
        let non_white = frame
            .pixels
            .chunks_exact(4)
            .filter(|px| px[0] > 240 && px[1] > 240 && px[2] > 240)
            .count();
        let colored = total - non_white;
        assert!(
            colored > 50,
            "expected visible colored pixels (Google logo/buttons), got {colored}/{total}"
        );
    }
}

// ── Thread-safe ServoHost ──
// ServoRenderer uses Rc internally (!Send). ServoHost spawns it on a
// dedicated OS thread so the handle is Send + Sync for gpui/async use.

use std::sync::mpsc;

/// Result from a Servo navigation command.
pub struct ServoHostResult {
    pub title: String,
    pub frame: Option<RenderFrame>,
}

enum ServoCmd {
    Wake,
    Navigate {
        url: String,
        tx: mpsc::Sender<Result<ServoHostResult, String>>,
    },
    EvaluateScript {
        script: String,
        tx: mpsc::Sender<Result<String, String>>,
    },
    MouseMove {
        x: f32,
        y: f32,
    },
    MouseClick {
        x: f32,
        y: f32,
    },
    Scroll {
        position: Option<(f32, f32)>,
        delta_x: f32,
        delta_y: f32,
    },
    KeyEvent {
        event: keyboard_types::KeyboardEvent,
    },
    CaptureFrame {
        tx: mpsc::Sender<Option<RenderFrame>>,
    },
    #[cfg(target_os = "macos")]
    CurrentSurface {
        tx: mpsc::Sender<Option<SendableIOSurface>>,
    },
    Shutdown,
}

/// Thread-safe handle to a Servo renderer on a dedicated thread.
/// Clone to upgrade to multiple command producers.
#[derive(Clone)]
pub struct ServoHost {
    tx: Arc<mpsc::Sender<ServoCmd>>,
}

impl ServoHost {
    /// Launch a Servo renderer thread and return a handle.
    pub fn launch(width: u32, height: u32) -> Result<Self, String> {
        Self::start(width, height, None)
    }

    /// Present through current_surface or capture_frame when notified. A slow
    /// presenter only needs one notification for the latest painted frame.
    pub fn launch_presenter(
        width: u32,
        height: u32,
        updates: tokio::sync::mpsc::Sender<()>,
    ) -> Result<Self, String> {
        Self::start(width, height, Some(updates))
    }

    fn start(width: u32, height: u32, updates: Option<tokio::sync::mpsc::Sender<()>>) -> Result<Self, String> {
        let (tx, rx) = mpsc::channel::<ServoCmd>();
        let handle = Self { tx: Arc::new(tx) };
        let wake = Arc::downgrade(&handle.tx);
        // ponytail: spawn a dedicated thread; Servo's Rc types live here.
        thread::Builder::new()
            .name("servo-renderer".into())
            .spawn(move || {
                let queued = Arc::new(AtomicBool::new(false));
                let pending = queued.clone();
                let mut renderer = match ServoRenderer::with_waker(width, height, move || {
                    if !pending.swap(true, Ordering::AcqRel) {
                        if let Some(tx) = wake.upgrade() {
                            let _ = tx.send(ServoCmd::Wake);
                        }
                    }
                }) {
                    Ok(r) => r,
                    Err(e) => {
                        log::error!("ServoHost: init failed: {e}");
                        return;
                    }
                };
                let mut next_frame = Instant::now();
                loop {
                    let interval = Duration::from_millis(16);
                    let mut wait = renderer.animating().then_some(interval);
                    if let Some(updates) = updates.as_ref().filter(|_| renderer.can_present()) {
                        if Instant::now() >= next_frame {
                            let _ = updates.try_send(());
                            renderer.frame_ready.store(false, Ordering::Relaxed);
                            next_frame = Instant::now() + interval;
                        } else {
                            wait = Some(next_frame.saturating_duration_since(Instant::now()));
                        }
                    }
                    let cmd = if let Some(wait) = wait {
                        match rx.recv_timeout(wait) {
                            Ok(cmd) => cmd,
                            Err(mpsc::RecvTimeoutError::Timeout) => { renderer.tick(); continue; }
                            Err(mpsc::RecvTimeoutError::Disconnected) => break,
                        }
                    } else if let Ok(cmd) = rx.recv() {
                        cmd
                    } else {
                        break;
                    };
                    match cmd {
                        ServoCmd::Wake => {
                            queued.store(false, Ordering::Release);
                            renderer.tick();
                        }
                        ServoCmd::Shutdown => break,
                        ServoCmd::Navigate { url, tx } => {
                            let result = (|| -> Result<ServoHostResult, String> {
                                renderer.navigate(&url)?;
                                let title = renderer.title();
                                let frame = if updates.is_none() { renderer.capture_frame(1) } else { None };
                                Ok(ServoHostResult { title, frame })
                            })();
                            let _ = tx.send(result);
                        }
                        ServoCmd::EvaluateScript { script, tx } => {
                            let _ = tx.send(renderer.evaluate_script_sync(&script));
                        }
                        ServoCmd::MouseMove { x, y } => {
                            renderer.handle_mouse_move(x, y);
                        }
                        ServoCmd::MouseClick { x, y } => {
                            renderer.handle_mouse_click_at(x, y);
                        }
                        ServoCmd::Scroll { position, delta_x, delta_y } => match position {
                            Some((x, y)) => renderer.scroll_at(x, y, delta_x, delta_y),
                            None => renderer.scroll_by(delta_x, delta_y),
                        },
                        ServoCmd::KeyEvent { event } => {
                            renderer.handle_key_event(event);
                        }
                        ServoCmd::CaptureFrame { tx } => {
                            let frame = if updates.is_some() {
                                renderer.read_pixels(0, Vec::new())
                            } else {
                                renderer.capture_frame(0)
                            };
                            let _ = tx.send(frame);
                        }
                        #[cfg(target_os = "macos")]
                        ServoCmd::CurrentSurface { tx } => {
                            let _ = tx.send(renderer.current_surface().map(SendableIOSurface));
                        }
                    }
                }
                log::info!("ServoHost: thread exiting");
            })
            .map_err(|e| format!("ServoHost thread spawn: {e}"))?;
        Ok(handle)
    }

    /// Navigate to a URL and wait for the result.
    pub fn navigate(&self, url: &str) -> Result<ServoHostResult, String> {
        let (tx, rx) = mpsc::channel();
        self.tx
            .send(ServoCmd::Navigate {
                url: url.to_string(),
                tx,
            })
            .map_err(|e| format!("ServoHost send: {e}"))?;
        rx.recv().map_err(|e| format!("ServoHost recv: {e}"))?
    }

    /// Evaluate JavaScript on the renderer thread through the linked Soliloquy V8 path.
    pub fn evaluate_script(&self, script: &str) -> Result<String, String> {
        let (tx, rx) = mpsc::channel();
        self.tx
            .send(ServoCmd::EvaluateScript {
                script: script.to_string(),
                tx,
            })
            .map_err(|e| format!("ServoHost send: {e}"))?;
        rx.recv().map_err(|e| format!("ServoHost recv: {e}"))?
    }

    pub fn handle_mouse_move(&self, x: f32, y: f32) {
        let _ = self.tx.send(ServoCmd::MouseMove { x, y });
    }

    pub fn handle_mouse_click_at(&self, x: f32, y: f32) {
        let _ = self.tx.send(ServoCmd::MouseClick { x, y });
    }

    pub fn scroll_by(&self, delta_x: f32, delta_y: f32) {
        let _ = self.tx.send(ServoCmd::Scroll { position: None, delta_x, delta_y });
    }

    pub fn scroll_at(&self, x: f32, y: f32, delta_x: f32, delta_y: f32) {
        let _ = self.tx.send(ServoCmd::Scroll { position: Some((x, y)), delta_x, delta_y });
    }

    pub fn handle_key_event(&self, event: keyboard_types::KeyboardEvent) {
        let _ = self.tx.send(ServoCmd::KeyEvent { event });
    }

    pub fn capture_frame(&self) -> Result<Option<RenderFrame>, String> {
        let (tx, rx) = mpsc::channel();
        self.tx
            .send(ServoCmd::CaptureFrame { tx })
            .map_err(|e| format!("ServoHost send: {e}"))?;
        rx.recv().map_err(|e| format!("ServoHost recv: {e}"))
    }

    #[cfg(target_os = "macos")]
    #[allow(deprecated)]
    pub fn current_surface(&self) -> Result<Option<IOSurface>, String> {
        let (tx, rx) = mpsc::channel();
        self.tx
            .send(ServoCmd::CurrentSurface { tx })
            .map_err(|e| format!("ServoHost send: {e}"))?;
        rx.recv()
            .map_err(|e| format!("ServoHost recv: {e}"))?
            .map(|s| Ok(Some(s.0)))
            .unwrap_or(Ok(None))
    }

    /// Shut down the renderer thread.
    pub fn shutdown(&self) {
        let _ = self.tx.send(ServoCmd::Shutdown);
    }
}
