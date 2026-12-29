#[path = "../protocol.rs"]
mod protocol;
use embedder_traits::{
    InputEvent, MouseButtonAction, MouseButtonEvent, MouseMoveEvent, WebViewPoint,
};
use keyboard_types::{Code, Key, KeyState, KeyboardEvent, Location, Modifiers, NamedKey};
use protocol::{Reply, Request};
use rv8::servo_embed::ServoRenderer;
use servo::DevicePoint;
use std::io::{self, BufRead, Write};
use std::sync::mpsc;
use std::time::Duration;

fn press(view: &mut ServoRenderer, key: NamedKey, code: Code) -> Result<(), String> {
    let mut result = Ok(());
    for state in [KeyState::Down, KeyState::Up] {
        let ack = view.key_event_and_wait(KeyboardEvent {
            state,
            code,
            key: Key::Named(key),
            ..Default::default()
        });
        result = result.and(ack);
    }
    result
}

fn execute(view: &mut ServoRenderer, request: Request) -> Reply {
    match request {
        Request::Navigate(url) => view.navigate(&url)?,
        Request::Evaluate(script) => return view.evaluate_script_sync(&script),
        Request::EvaluateInHostWorld(script) => return view.evaluate_in_host_world(&script),
        Request::Click(x, y) => view.click_and_wait(x, y)?,
        Request::MouseMove(x, y) => view.input_event_and_wait(InputEvent::MouseMove(
            MouseMoveEvent::new(WebViewPoint::Device(DevicePoint::new(x, y))),
        ))?,
        Request::MouseButton { x, y, button, down } => {
            let action = if down {
                MouseButtonAction::Down
            } else {
                MouseButtonAction::Up
            };
            view.input_event_and_wait(InputEvent::MouseButton(MouseButtonEvent::new(
                action,
                button.into(),
                WebViewPoint::Device(DevicePoint::new(x, y)),
            )))?;
        }
        Request::Type(text) => {
            for c in text.chars() {
                view.key_press_and_wait(&c.to_string())?;
            }
        }
        Request::Delete { backward: true } => press(view, NamedKey::Backspace, Code::Backspace)?,
        Request::Delete { backward: false } => press(view, NamedKey::Delete, Code::Delete)?,
        Request::Tab => press(view, NamedKey::Tab, Code::Tab)?,
        Request::Key {
            key,
            code,
            down,
            shift,
        } => {
            let code = code.parse().map_err(|_| format!("Unknown code: {code}"))?;
            view.key_event_and_wait(KeyboardEvent {
                state: if down { KeyState::Down } else { KeyState::Up },
                key: key.parse().map_err(|_| format!("Unknown key: {key}"))?,
                code,
                location: match code {
                    Code::ShiftLeft => Location::Left,
                    Code::NumpadEnter => Location::Numpad,
                    _ => Location::Standard,
                },
                modifiers: if shift {
                    Modifiers::SHIFT
                } else {
                    Modifiers::empty()
                },
                ..Default::default()
            })?;
        }
    }
    Ok(String::new())
}

enum Event {
    Command(String),
    Wake,
    Eof,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    // Every event pumps Servo, so a queued command also covers a concurrent wake.
    let (tx, rx) = mpsc::sync_channel(1);
    let wake = tx.clone();
    std::thread::spawn(move || {
        for line in io::stdin().lock().lines().map_while(Result::ok) {
            if tx.send(Event::Command(line)).is_err() {
                return;
            }
        }
        let _ = tx.send(Event::Eof);
    });
    let (width, height) = match std::env::var("RV8_CONFORMANCE_VIEWPORT").as_deref() {
        Err(std::env::VarError::NotPresent) | Ok("800x600") => (800, 600),
        Ok("850x650") => (850, 650),
        _ => return Err("RV8_CONFORMANCE_VIEWPORT must be 800x600 or 850x650".into()),
    };
    let mut view = ServoRenderer::with_waker(width, height, move || {
        let _ = wake.try_send(Event::Wake);
    })?;
    loop {
        let event = if view.animating() {
            match rx.recv_timeout(Duration::from_millis(16)) {
                Ok(event) => event,
                Err(mpsc::RecvTimeoutError::Timeout) => Event::Wake,
                Err(mpsc::RecvTimeoutError::Disconnected) => return Ok(()),
            }
        } else {
            rx.recv()?
        };
        view.tick();
        match event {
            Event::Command(line) => {
                let reply = execute(&mut view, serde_json::from_str(&line)?);
                println!("RV8:{}", serde_json::to_string(&reply)?);
                io::stdout().flush()?;
            }
            Event::Wake => (),
            Event::Eof => return Ok(()),
        }
    }
}
