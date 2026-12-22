//! Roverite desktop browser shell — pocb-style gpui chrome with Servo rendering.
//! Build: cargo run --features chrome,servo-render --bin roverite
//! Shell: cargo run --features chrome --bin roverite

use gpui::prelude::*;
use rv8::extensions::ExtensionRuntime;
use std::sync::Arc;

mod chrome_surface;
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use chrome_surface::{NativeSurface, SurfaceConverter};

#[cfg(feature = "servo-render")]
use gpui::img;
use gpui::{
    actions, div, point, px, rgb, size, AnyElement, App, Bounds, FocusHandle, Focusable, KeyBinding,
    Render, Window, WindowBounds, WindowOptions,
};
#[cfg(feature = "servo-render")]
use image::RgbaImage;
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use std::cell::RefCell;
#[cfg(all(target_os = "macos", feature = "servo-render"))]
use std::rc::Rc;


#[cfg(feature = "servo-render")]
use rv8::servo_embed::ServoHost;

// ── Theme ──
const BG: u32 = 0x000000;
const TOOLBAR_BG: u32 = 0x1c1c1e;
const SIDEBAR_BG: u32 = 0x000000;
const HOVER: u32 = 0x222222;
const BORDER: u32 = 0x38383a;
const TEXT: u32 = 0xe4e4e7;
const TEXT_MUTED: u32 = 0x8e8e93;

const TOPBAR_H: f32 = 40.0;
const BTN_SIZE: f32 = 28.0;
const ADDR_H: f32 = 28.0;
const SIDEBAR_W: f32 = 240.0;
const TRAFFIC_H: f32 = 52.0;

actions!(
    roverite,
    [NewTab, CloseTab, GoBack, GoForward, Reload, FocusUrl]
);

struct Tab {
    #[allow(dead_code)]
    id: u64,
    url: String,
    title: String,
    history: Vec<String>,
    history_pos: usize,
    #[cfg(all(target_os = "macos", feature = "servo-render"))]
    frame_surface: Option<io_surface::IOSurface>,
    #[cfg(feature = "servo-render")]
    frame_img: Option<Arc<gpui::RenderImage>>,
}

impl Tab {
    fn new(id: u64, url: &str) -> Self {
        Self {
            id,
            url: url.to_string(),
            title: Self::title_from(url),
            history: vec![url.to_string()],
            history_pos: 0,
            #[cfg(all(target_os = "macos", feature = "servo-render"))]
            frame_surface: None,
            #[cfg(feature = "servo-render")]
            frame_img: None,
        }
    }
    fn title_from(url: &str) -> String {
        url.trim()
            .strip_prefix("https://")
            .or_else(|| url.trim().strip_prefix("http://"))
            .unwrap_or(url.trim())
            .split('/')
            .next()
            .unwrap_or(url.trim())
            .to_string()
    }
}

struct Chrome {
    tabs: Vec<Tab>,
    active: usize,
    next_id: u64,
    url_text: String,
    url_edit: Option<String>,
    focus_handle: FocusHandle,
    #[cfg(feature = "servo-render")]
    servo_host: Option<ServoHost>,
    #[cfg(all(target_os = "macos", feature = "servo-render"))]
    surface_converter: Rc<RefCell<SurfaceConverter>>,
    extension_runtime: Arc<ExtensionRuntime>,
}

impl Chrome {
    fn new(cx: &mut Context<Self>) -> Self {
        let url = "https://google.com".to_string();
        let app_data = dirs::data_dir().unwrap_or_else(std::env::temp_dir).join("roverite");
        let extension_runtime = Arc::new(ExtensionRuntime::new(app_data.join("extensions")));
        let ext_count = extension_runtime.clone().bind().load_all().unwrap_or(0);
        if ext_count > 0 {
            tracing::info!("roverite: loaded {} extension(s)", ext_count);
        }
        Self {
            tabs: vec![Tab::new(1, &url)],
            active: 0,
            next_id: 2,
            url_text: url,
            url_edit: None,
            focus_handle: cx.focus_handle(),
            #[cfg(feature = "servo-render")]
            servo_host: None,
            #[cfg(all(target_os = "macos", feature = "servo-render"))]
            surface_converter: Rc::new(RefCell::new(SurfaceConverter::new())),
            extension_runtime,
        }
    }

    fn init(&mut self, cx: &mut Context<Self>) {
        #[cfg(feature = "servo-render")]
        {
            let (tx, mut frames) = tokio::sync::mpsc::channel(1);
            self.servo_host = Some(ServoHost::launch_presenter(1280, 800, tx).expect("ServoHost launch"));
            cx.spawn(async move |view, cx| {
                while frames.recv().await.is_some() {
                    if view.update(cx, Self::present).is_err() {
                        break;
                    }
                }
            }).detach();
        }
        let url = self.url_text.clone();
        self.navigate_to(&url, cx);
    }

    #[cfg(feature = "servo-render")]
    fn present(&mut self, cx: &mut Context<Self>) {
        let (Some(host), Some(tab)) = (&self.servo_host, self.tabs.get_mut(self.active)) else { return };
        #[cfg(target_os = "macos")]
        {
            tab.frame_surface = host.current_surface().ok().flatten();
            if tab.frame_surface.is_some() {
                tab.frame_img = None;
                cx.notify();
                return;
            }
        }
        if let Ok(Some(frame)) = host.capture_frame() {
            if let Some(rgba) = RgbaImage::from_raw(frame.width, frame.height, frame.pixels) {
                tab.frame_img = Some(Arc::new(gpui::RenderImage::new([image::Frame::new(rgba)])));
                cx.notify();
            }
        }
    }

    fn navigate_to(&mut self, raw: &str, cx: &mut Context<Self>) {
        let url = normalize_url(raw);
        tracing::debug!("navigate_to: raw='{}' normalized='{}'", raw, url);
        self.url_text.clone_from(&url);
        self.url_edit = None;
        if let Some(tab) = self.tabs.get_mut(self.active) {
            let id = tab.id;
            tab.url = url.clone();
            tab.title = Tab::title_from(&tab.url);
            self.extension_runtime.update_tab_url(id, &url);
            if tab.history.get(tab.history_pos) != Some(&url) {
                tab.history.truncate(tab.history_pos + 1);
                tab.history.push(url.clone());
                tab.history_pos = tab.history.len() - 1;
            }
        }
        #[cfg(feature = "servo-render")]
        self.servo_render(&url);
        cx.notify();
    }

    #[cfg(feature = "servo-render")]
    #[allow(deprecated)]
    fn servo_render(&mut self, url: &str) {
        let Some(host) = &self.servo_host else { return };
        match host.navigate(url) {
            Ok(result) if !result.title.is_empty() => self.tabs[self.active].title = result.title,
            Ok(_) => (),
            Err(e) => log::error!("ServoHost: {e}"),
        }
    }

    fn do_new_tab(&mut self, _: &NewTab, _: &mut Window, cx: &mut Context<Self>) {
        let id = self.next_id;
        self.next_id += 1;
        let url = "https://google.com".to_string();
        self.tabs.push(Tab::new(id, &url));
        self.active = self.tabs.len() - 1;
        self.extension_runtime.new_tab(id, &url);
        self.extension_runtime.set_active_tab(id);
        self.url_text = url.clone();
        self.navigate_to(&url, cx);
    }

    fn do_close_tab(&mut self, _: &CloseTab, _: &mut Window, cx: &mut Context<Self>) {
        if self.tabs.len() <= 1 {
            return;
        }
        let closed_id = self.tabs[self.active].id;
        self.tabs.remove(self.active);
        self.active = self.active.min(self.tabs.len().saturating_sub(1));
        self.extension_runtime.close_tab(closed_id);
        self.extension_runtime.set_active_tab(self.tabs[self.active].id);
        self.url_text.clone_from(&self.tabs[self.active].url);
        cx.notify();
    }

    fn select_tab(&mut self, idx: usize, cx: &mut Context<Self>) {
        if idx >= self.tabs.len() || idx == self.active {
            return;
        }
        self.active = idx;
        self.extension_runtime.set_active_tab(self.tabs[idx].id);
        self.url_text.clone_from(&self.tabs[idx].url);
        #[cfg(feature = "servo-render")]
        {
            let url = self.url_text.clone();
            self.servo_render(&url);
        }
        cx.notify();
    }

    fn start_url_edit(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.url_edit.is_none() {
            self.url_edit = Some(self.url_text.clone());
            tracing::debug!("omnibar: started edit with '{}'", self.url_text);
        }
        window.focus(&self.focus_handle);
        cx.notify();
    }

    fn set_url_edit(&mut self, text: String, cx: &mut Context<Self>) {
        tracing::debug!("omnibar: set edit text to '{}'", text);
        self.url_edit = Some(text);
        cx.notify();
    }

    fn commit_url_edit(&mut self, cx: &mut Context<Self>) {
        let url = self
            .url_edit
            .take()
            .unwrap_or_else(|| self.url_text.clone());
        tracing::debug!("omnibar: commit '{}'", url);
        self.navigate_to(&url, cx);
    }

    fn cancel_url_edit(&mut self, cx: &mut Context<Self>) {
        tracing::debug!("omnibar: cancelled edit");
        self.url_edit = None;
        cx.notify();
    }

    fn do_reload(&mut self, _: &Reload, _: &mut Window, cx: &mut Context<Self>) {
        let url = self.url_text.clone();
        tracing::debug!("reload: '{}'", url);
        self.navigate_to(&url, cx);
    }
    fn do_nav(&mut self, _: &GoBack, _: &mut Window, cx: &mut Context<Self>) {
        let url = self.tabs.get(self.active).and_then(|tab| {
            tab.history_pos
                .checked_sub(1)
                .and_then(|i| tab.history.get(i).cloned())
        });
        if let Some(url) = url {
            tracing::debug!("go back: '{}'", url);
            self.tabs[self.active].history_pos -= 1;
            self.url_text.clone_from(&url);
            #[cfg(feature = "servo-render")]
            self.servo_render(&url);
            if let Some(tab) = self.tabs.get_mut(self.active) {
                tab.url = url.clone();
                tab.title = Tab::title_from(&tab.url);
            }
            cx.notify();
        }
    }
    fn do_fwd(&mut self, _: &GoForward, _: &mut Window, cx: &mut Context<Self>) {
        let url = self
            .tabs
            .get(self.active)
            .and_then(|tab| tab.history.get(tab.history_pos + 1).cloned());
        if let Some(url) = url {
            tracing::debug!("go forward: '{}'", url);
            self.tabs[self.active].history_pos += 1;
            self.url_text.clone_from(&url);
            #[cfg(feature = "servo-render")]
            self.servo_render(&url);
            if let Some(tab) = self.tabs.get_mut(self.active) {
                tab.url = url.clone();
                tab.title = Tab::title_from(&tab.url);
            }
            cx.notify();
        }
    }
    fn do_focus(&mut self, _: &FocusUrl, window: &mut Window, cx: &mut Context<Self>) {
        self.start_url_edit(window, cx);
    }

    #[cfg(feature = "servo-render")]
    fn content_to_viewport(position: gpui::Point<gpui::Pixels>, window: &Window) -> Option<(f32, f32)> {
        let origin = point(px(SIDEBAR_W), px(TOPBAR_H + 1.));
        let viewport = window.viewport_size();
        let content = Bounds::new(origin, size(viewport.width - origin.x, viewport.height - origin.y));
        let frame = gpui::ObjectFit::Contain.get_bounds(content, size(1280.into(), 800.into()));
        frame.contains(&position).then(|| (
            (position.x - frame.origin.x) / frame.size.width * 1280.,
            (position.y - frame.origin.y) / frame.size.height * 800.,
        ))
    }

    #[cfg(feature = "servo-render")]
    fn handle_mouse_move(&mut self, x: f32, y: f32, cx: &mut Context<Self>) {
        tracing::debug!("mouse move: {} {}", x, y);
        if let Some(ref host) = self.servo_host {
            host.handle_mouse_move(x, y);
            cx.notify();
        }
    }

    #[cfg(feature = "servo-render")]
    fn handle_mouse_click(&mut self, x: f32, y: f32, cx: &mut Context<Self>) {
        tracing::debug!("mouse click: {} {}", x, y);
        if let Some(ref host) = self.servo_host {
            host.handle_mouse_click_at(x, y);
            cx.notify();
        }
    }

    #[cfg(feature = "servo-render")]
    fn handle_scroll(&mut self, event: &gpui::ScrollWheelEvent, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(ref host) = self.servo_host {
            let Some((x, y)) = Self::content_to_viewport(event.position, window) else { return };
            let delta = event.delta.pixel_delta(window.line_height());
            host.scroll_at(x, y, delta.x.into(), delta.y.into());
            cx.notify();
        }
    }

    #[cfg(feature = "servo-render")]
    fn handle_key_event(&mut self, event: &gpui::KeyDownEvent, cx: &mut Context<Self>) {
        use keyboard_types::{Key, KeyState, Modifiers};
        use std::str::FromStr;
        tracing::debug!(
            "servo key: key='{}' key_char={:?}",
            event.keystroke.key,
            event.keystroke.key_char
        );
        if let Some(ref host) = self.servo_host {
            let key = Key::from_str(&event.keystroke.key)
                .unwrap_or_else(|_| Key::Character(event.keystroke.key.clone()));
            let mut modifiers = Modifiers::empty();
            if event.keystroke.modifiers.control {
                modifiers |= Modifiers::CONTROL;
            }
            if event.keystroke.modifiers.alt {
                modifiers |= Modifiers::ALT;
            }
            if event.keystroke.modifiers.shift {
                modifiers |= Modifiers::SHIFT;
            }
            if event.keystroke.modifiers.platform {
                modifiers |= Modifiers::META;
            }
            if event.keystroke.modifiers.function {
                modifiers |= Modifiers::FN;
            }
            let keyboard_event = keyboard_types::KeyboardEvent {
                state: KeyState::Down,
                key,
                modifiers,
                ..Default::default()
            };
            host.handle_key_event(keyboard_event);
            cx.notify();
        }
    }
}

fn normalize_url(input: &str) -> String {
    let t = input.trim();
    if t.is_empty() {
        return "about:blank".into();
    }
    if t.contains("://") || t.starts_with("about:") || t.starts_with("data:") {
        return t.to_string();
    }
    if t.contains('.') && !t.contains(' ') {
        format!("https://{t}")
    } else {
        format!("https://duckduckgo.com/?q={}", t.replace(' ', "+"))
    }
}

fn make_icon(glyph: &'static str, color: u32) -> gpui::Div {
    div().flex().items_center().justify_center().size(px(16.)).text_size(px(16.)).text_color(rgb(color)).child(glyph)
}

impl Render for Chrome {
    fn render(&mut self, _window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let secure = self.url_text.starts_with("https://");

        // ── Sidebar tabs ──
        let mut tab_rows: Vec<AnyElement> = Vec::new();
        for (i, tab) in self.tabs.iter().enumerate() {
            let sel = i == self.active;
            let idx = i;
            tab_rows.push(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(px(8.))
                    .w_full()
                    .px(px(12.))
                    .py(px(6.))
                    .rounded(px(6.))
                    .bg(rgb(if sel { HOVER } else { SIDEBAR_BG }))
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(HOVER)))
                    .on_mouse_down(
                        gpui::MouseButton::Left,
                        cx.listener(
                            move |this: &mut Chrome,
                                  _: &gpui::MouseDownEvent,
                                  _: &mut Window,
                                  cx: &mut Context<Chrome>| {
                                this.select_tab(idx, cx)
                            },
                        ),
                    )
                    .child(make_icon("◎", TEXT_MUTED))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .overflow_hidden()
                            .text_sm()
                            .text_color(rgb(TEXT))
                            .child(tab.title.clone()),
                    )
                    .into_any_element(),
            );
        }

        let sidebar = div()
            .id("sidebar")
            .flex()
            .flex_col()
            .w(px(SIDEBAR_W))
            .min_w(px(SIDEBAR_W))
            .bg(rgb(SIDEBAR_BG))
            .border_r_1()
            .border_color(rgb(BORDER))
            .child(
                div()
                    .flex_1()
                    .flex()
                    .flex_col()
                    .pt(px(TRAFFIC_H))
                    .gap(px(2.))
                    .px(px(4.))
                    .children(tab_rows),
            )
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(px(8.))
                    .px(px(16.))
                    .py(px(10.))
                    .border_t_1()
                    .border_color(rgb(BORDER))
                    .cursor_pointer()
                    .on_mouse_down(
                        gpui::MouseButton::Left,
                        cx.listener(
                            |this: &mut Chrome,
                             _: &gpui::MouseDownEvent,
                             window: &mut Window,
                             cx: &mut Context<Chrome>| {
                                this.do_new_tab(&NewTab, window, cx)
                            },
                        ),
                    )
                    .child(make_icon("⊕", TEXT_MUTED))
                    .child(div().text_sm().text_color(rgb(TEXT_MUTED)).child("New Tab")),
            );

        // ── Content ──
        #[cfg(feature = "servo-render")]
        let frame = self.tabs.get(self.active).and_then(|tab| {
            #[cfg(target_os = "macos")]
            if let Some(surface) = &tab.frame_surface {
                return Some(NativeSurface::new(surface.clone(), self.surface_converter.clone())
                    .w_full().h_full().object_fit(gpui::ObjectFit::Contain).into_any_element());
            }
            tab.frame_img.as_ref().map(|image| img(image.clone())
                .w_full().h_full().object_fit(gpui::ObjectFit::Contain).into_any_element())
        });
        #[cfg(feature = "servo-render")]
        let content: AnyElement = if let Some(frame) = frame {
            div()
                .flex_1()
                .w_full()
                .overflow_hidden()
                .bg(rgb(BG))
                .child(frame)
                .on_mouse_move(cx.listener(
                    |this: &mut Chrome,
                     event: &gpui::MouseMoveEvent,
                     window: &mut Window,
                     cx: &mut Context<Chrome>| {
                        if let Some((x, y)) = Self::content_to_viewport(event.position, window) {
                            this.handle_mouse_move(x, y, cx);
                        }
                    },
                ))
                .on_mouse_down(
                    gpui::MouseButton::Left,
                    cx.listener(
                        |this: &mut Chrome,
                         event: &gpui::MouseDownEvent,
                         window: &mut Window,
                         cx: &mut Context<Chrome>| {
                            this.cancel_url_edit(cx);
                            if let Some((x, y)) = Self::content_to_viewport(event.position, window) {
                                this.handle_mouse_click(x, y, cx);
                            }
                        },
                    ),
                )
                .on_scroll_wheel(cx.listener(Self::handle_scroll))
                .into_any_element()
        } else {
            div().flex_1().w_full().bg(rgb(BG)).into_any_element()
        };

        #[cfg(not(feature = "servo-render"))]
        let content: AnyElement = div().flex_1().w_full().bg(rgb(BG)).into_any_element();

        // ── Topbar ──
        let topbar = div()
            .id("topbar")
            .flex()
            .flex_row()
            .items_center()
            .gap(px(2.))
            .h(px(TOPBAR_H))
            .px(px(8.))
            .py(px(4.))
            .bg(rgb(TOOLBAR_BG))
            .child(btn_with_action(
                cx,
                "‹",
                |this, window, cx| this.do_nav(&GoBack, window, cx),
            ))
            .child(btn_with_action(
                cx,
                "›",
                |this, window, cx| this.do_fwd(&GoForward, window, cx),
            ))
            .child(btn_with_action(
                cx,
                "↻",
                |this, window, cx| this.do_reload(&Reload, window, cx),
            ))
            .child(
                div()
                    .flex_1()
                    .flex()
                    .flex_row()
                    .items_center()
                    .h(px(ADDR_H))
                    .px(px(10.))
                    .gap(px(6.))
                    .rounded(px(7.))
                    .bg(rgb(0x222224))
                    .border_1()
                    .border_color(rgb(if self.url_edit.is_some() {
                        0x0a84ff
                    } else {
                        BORDER
                    }))
                    .child(if secure {
                        make_icon("🔒", 0x34d399)
                    } else {
                        make_icon("◎", TEXT_MUTED)
                    })
                    .child(
                        div()
                            .id("url-bar")
                            .flex_1()
                            .flex()
                            .flex_row()
                            .items_center()
                            .h_full()
                            .text_sm()
                            .text_color(rgb(if secure { 0x34d399 } else { TEXT }))
                            .overflow_hidden()
                            .cursor_text()
                            .on_click(cx.listener(
                                |this: &mut Chrome,
                                 _: &gpui::ClickEvent,
                                 window: &mut Window,
                                 cx: &mut Context<Chrome>| {
                                    tracing::debug!("omnibar: clicked, starting edit");
                                    this.start_url_edit(window, cx);
                                },
                            ))
                            .child(self.url_edit.as_ref().unwrap_or(&self.url_text).clone()),
                    ),
            )
            .child(btn_with_action(cx, "plus", |this, window, cx| {
                this.do_new_tab(&NewTab, window, cx)
            }));

        // ── Root layout ──
        div()
            .id("root")
            .size_full()
            .flex()
            .flex_row()
            .bg(rgb(BG))
            .track_focus(&self.focus_handle)
            .on_action(cx.listener(Self::do_new_tab))
            .on_action(cx.listener(Self::do_close_tab))
            .on_action(cx.listener(Self::do_nav))
            .on_action(cx.listener(Self::do_fwd))
            .on_action(cx.listener(Self::do_reload))
            .on_action(cx.listener(Self::do_focus))
            .on_key_down(cx.listener(
                |this: &mut Chrome,
                 event: &gpui::KeyDownEvent,
                 _: &mut Window,
                 cx: &mut Context<Chrome>| {
                    let key = event.keystroke.key.as_str();
                    let editing = this.url_edit.is_some();
                    tracing::debug!(
                        "key down: key='{}' key_char={:?} editing={} modifiers=ctrl:{} cmd:{}",
                        key,
                        event.keystroke.key_char,
                        editing,
                        event.keystroke.modifiers.control,
                        event.keystroke.modifiers.platform
                    );
                    if editing {
                        if key == "backspace" || key == "delete" {
                            let mut text = this.url_edit.clone().unwrap_or_default();
                            if !text.is_empty() {
                                text.pop();
                            }
                            this.set_url_edit(text, cx);
                        } else if key == "enter" || key == "return" {
                            this.commit_url_edit(cx);
                        } else if key == "escape" {
                            this.cancel_url_edit(cx);
                        } else if let Some(ch) = event.keystroke.key_char.as_ref() {
                            if ch.len() == 1
                                && !event.keystroke.modifiers.control
                                && !event.keystroke.modifiers.platform
                            {
                                let mut text = this.url_edit.clone().unwrap_or_default();
                                text.push_str(ch);
                                this.set_url_edit(text, cx);
                            }
                        }
                    } else {
                        #[cfg(feature = "servo-render")]
                        this.handle_key_event(event, cx);
                    }
                },
            ))
            .child(sidebar)
            .child(
                div()
                    .flex_1()
                    .flex()
                    .flex_col()
                    .child(topbar)
                    .child(div().h(px(1.)).bg(rgb(BORDER)))
                    .child(content),
            )
    }
}

fn btn_with_action(
    cx: &mut Context<Chrome>,
    name: &'static str,
    on_click: impl Fn(&mut Chrome, &mut Window, &mut Context<Chrome>) + 'static,
) -> impl IntoElement {
    div()
        .size(px(BTN_SIZE))
        .flex()
        .items_center()
        .justify_center()
        .rounded(px(6.))
        .hover(|s| s.bg(rgb(HOVER)))
        .cursor_pointer()
        .on_mouse_down(
            gpui::MouseButton::Left,
            cx.listener(
                move |this: &mut Chrome,
                      _: &gpui::MouseDownEvent,
                      window: &mut Window,
                      cx: &mut Context<Chrome>| on_click(this, window, cx),
            ),
        )
        .child(make_icon(name, TEXT_MUTED))
}

impl Focusable for Chrome {
    fn focus_handle(&self, _cx: &App) -> FocusHandle {
        self.focus_handle.clone()
    }
}

fn bind_keys(cx: &mut gpui::App) {
    cx.bind_keys([
        KeyBinding::new("cmd-t", NewTab, None),
        KeyBinding::new("cmd-w", CloseTab, None),
        KeyBinding::new("cmd-l", FocusUrl, None),
        KeyBinding::new("cmd-r", Reload, None),
        KeyBinding::new("cmd-[", GoBack, None),
        KeyBinding::new("cmd-]", GoForward, None),
    ]);
}

fn main() {
    tracing_subscriber::fmt::init();
    gpui::Application::new().run(move |cx: &mut gpui::App| {
        bind_keys(cx);
        let opts = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(Bounds {
                origin: point(px(64.), px(48.)),
                size: size(px(1280.), px(840.)),
            })),
            titlebar: Some(gpui::TitlebarOptions {
                title: None,
                appears_transparent: true,
                traffic_light_position: {
                    #[cfg(target_os = "macos")]
                    {
                        Some(point(px(18.), px(18.)))
                    }
                    #[cfg(not(target_os = "macos"))]
                    {
                        None
                    }
                },
            }),
            window_min_size: Some(size(px(640.), px(400.))),
            app_id: Some("rv8.chrome".into()),
            focus: true,
            show: true,
            kind: gpui::WindowKind::Normal,
            is_movable: true,
            is_resizable: true,
            is_minimizable: true,
            display_id: None,
            window_background: gpui::WindowBackgroundAppearance::Opaque,
            window_decorations: None,
            tabbing_identifier: None,
        };
        cx.open_window(opts, |window, cx| {
            let entity = cx.new(|cx| {
                let mut chrome = Chrome::new(cx);
                chrome.init(cx);
                chrome
            });
            window.focus(&entity.focus_handle(cx));
            entity
        })
        .unwrap();
    });
}
