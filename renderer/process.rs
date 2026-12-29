//! Renderer Process
//!
//! This module implements the renderer process which is responsible for
//! parsing HTML/CSS, executing JavaScript (via V8), and generating render frames.

use log::{debug, error, info};
use tokio::sync::mpsc;

use crate::ipc::{BrowserMessage, IpcSender, RendererChannel, RendererMessage};
use crate::servo_embed::{ServoConfig, ServoEmbedder};

/// Renderer process state
pub struct RendererProcess {
    /// Tab ID this renderer is for
    tab_id: u64,
    /// Channel to browser process
    browser_channel: RendererChannel,
    /// Servo embedder for rendering
    embedder: ServoEmbedder,
    /// Monotonic within this tab, including reloads of the same URL.
    document_id: u64,
    /// Is shutting down
    shutting_down: bool,
}

impl RendererProcess {
    /// Create a new renderer process
    pub async fn new(
        tab_id: u64,
        browser_tx: IpcSender<BrowserMessage>,
        config: ServoConfig,
    ) -> Result<Self, String> {
        info!("Creating renderer process for tab {}", tab_id);

        let embedder = ServoEmbedder::new(config).await?;
        let browser_channel = RendererChannel::new(tab_id, browser_tx);

        Ok(RendererProcess {
            tab_id,
            browser_channel,
            embedder,
            document_id: 0,
            shutting_down: false,
        })
    }

    /// Run the renderer event loop
    pub async fn run(&mut self, mut rx: mpsc::UnboundedReceiver<RendererMessage>) {
        info!("Renderer {} starting event loop", self.tab_id);

        while !self.shutting_down {
            tokio::select! {
                message = rx.recv() => {
                    let Some(msg) = message else { break };
                    self.handle_message(msg).await;
                }
                _ = self.embedder.wait_for_work() => {
                    self.embedder.poll_timers().await;
                }
            }

            #[cfg(feature = "servo-render")]
            if !self.shutting_down {
                if self.embedder.refresh_url() {
                    self.report_url();
                }
                if self.embedder.refresh_title() {
                    let _ = self.browser_channel.send_title_changed(self.embedder.title());
                }
                if let Some(frame) = self.embedder.pending_frame() {
                    if let Err(error) = self.browser_channel.send_frame_ready(frame) {
                        error!("Failed to send frame for tab {}: {error}", self.tab_id);
                        break;
                    }
                }
            }

            #[cfg(feature = "rv8-v8")]
            {
                let mut engine = self.embedder.js_engine.lock().await;
                engine.perform_microtask_checkpoint();
            }
        }

        info!("Renderer {} shutting down", self.tab_id);
    }

    /// Handle incoming message
    async fn handle_message(&mut self, msg: RendererMessage) {
        match msg {
            RendererMessage::Initialize { .. } => {
                info!("Received late Initialize message, ignoring");
            }
            RendererMessage::Navigate { url } => {
                self.load(Some(&url)).await;
            }
            RendererMessage::Reload => {
                self.load(None).await;
            }
            RendererMessage::Stop => {
                debug!("Stop loading requested");
            }
            RendererMessage::GoBack => {
                debug!("Go back requested");
                self.embedder.go_back().await;
            }
            RendererMessage::GoForward => {
                debug!("Go forward requested");
                self.embedder.go_forward().await;
            }
            RendererMessage::ExecuteScript {
                script,
                callback_id,
            } => {
                self.execute_script(&script, callback_id).await;
            }
            RendererMessage::ExecuteExtensionScript { document_id, script, callback_id } => {
                if self.is_current_document(document_id) {
                    self.execute_script(&script, callback_id).await;
                } else {
                    let _ = self.browser_channel.send_script_result(
                        callback_id, Err("The target document changed before execution".into()),
                    );
                }
            }
            RendererMessage::InjectContentScripts { document_id, scripts } => {
                if self.is_current_document(document_id) {
                    self.embedder.inject_content_scripts(scripts).await;
                }
            }
            RendererMessage::SetFrameDelivery(enabled) => {
                #[cfg(feature = "servo-render")]
                {
                    self.embedder.set_frame_delivery(enabled);
                    if !enabled {
                        let _ = self.browser_channel.to_browser.send(
                            BrowserMessage::FrameDeliveryPaused { tab_id: self.tab_id },
                        );
                    }
                }
                #[cfg(not(feature = "servo-render"))]
                let _ = enabled;
            }
            RendererMessage::FrameConsumed { id } => {
                #[cfg(feature = "servo-render")]
                self.embedder.frame_consumed(id);
                #[cfg(not(feature = "servo-render"))]
                let _ = id;
            }
            RendererMessage::Shutdown => {
                self.shutting_down = true;
            }
        }
    }

    fn is_current_document(&self, document_id: u64) -> bool {
        document_id != 0 && document_id == self.document_id && self.embedder.document_ready()
    }

    fn report_url(&mut self) {
        self.document_id += 1;
        let _ = self.browser_channel.to_browser.send(BrowserMessage::Navigate {
            tab_id: self.tab_id,
            document_id: self.document_id,
            url: self.embedder.current_url().to_owned(),
        });
    }

    async fn load(&mut self, url: Option<&str>) {
        let _ = self
            .browser_channel
            .to_browser
            .send(BrowserMessage::LoadProgress {
                tab_id: self.tab_id,
                progress: 10,
            });

        let result = match url {
            Some(url) => self.embedder.navigate(url).await,
            None => self.embedder.reload().await,
        };
        if let Err(e) = result {
            error!("Navigation failed: {}", e);
            return;
        }

        self.report_url();
        let _ = self.browser_channel.send_title_changed(self.embedder.title());

        if let Some(frame) = self.embedder.frame_for_delivery() {
            if let Err(error) = self.browser_channel.send_frame_ready(frame) {
                error!("Failed to send frame for tab {}: {error}", self.tab_id);
                self.shutting_down = true;
                return;
            }
        }

        let _ = self.browser_channel.send_load_complete();
    }

    /// Execute JavaScript
    async fn execute_script(&mut self, script: &str, callback_id: u64) {
        let result = self.embedder.execute_script_value(script).await;
        match &result {
            Ok(value) => debug!("Script result for callback {}: {:?}", callback_id, value),
            Err(error) => error!(
                "Script execution failed for callback {}: {}",
                callback_id, error
            ),
        }

        if let Err(error) = self.browser_channel.send_script_result(callback_id, result) {
            error!("Failed to send script result: {}", error);
        }
    }

    /// Get current URL
    pub fn current_url(&self) -> &str {
        self.embedder.current_url()
    }

    /// Get tab ID
    pub fn tab_id(&self) -> u64 {
        self.tab_id
    }
}
