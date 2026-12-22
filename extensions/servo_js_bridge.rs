//! Servo and standalone builds use the same per-extension V8 isolate and shim.

#[path = "js_bridge.rs"]
mod bridge;

pub use bridge::BackgroundScriptRuntime;
