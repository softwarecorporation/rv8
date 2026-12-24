#[path = "../protocol.rs"]
mod protocol;
use keyboard_types::{Code, Key, KeyState, KeyboardEvent, NamedKey};
use protocol::{Reply, Request};
use rv8::servo_embed::ServoRenderer;
use std::io::{self, BufRead, Write};
use std::sync::mpsc;
use std::time::Duration;

fn press(view: &mut ServoRenderer, key: NamedKey, code: Code) {
    for state in [KeyState::Down, KeyState::Up] {
        view.handle_key_event(KeyboardEvent {
            state,
            code,
            key: Key::Named(key),
            ..Default::default()
        });
    }
}

fn execute(view: &mut ServoRenderer, request: Request) -> Reply {
    match request {
        Request::Navigate(url) => view.navigate(&url)?,
        Request::Evaluate(script) => return view.evaluate_script_sync(&script),
        Request::EvaluateInHostWorld(script) => return view.evaluate_in_host_world(&script),
        Request::Click(x, y) => view.handle_mouse_click_at(x, y),
        Request::Type(text) => {
            for c in text.chars() {
                view.handle_key_press(&c.to_string());
            }
        }
        Request::Delete { backward: true } => press(view, NamedKey::Backspace, Code::Backspace),
        Request::Delete { backward: false } => press(view, NamedKey::Delete, Code::Delete),
        Request::Tab => press(view, NamedKey::Tab, Code::Tab),
    }
    Ok(String::new())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        for line in io::stdin().lock().lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    let mut view = ServoRenderer::new(800, 600)?;
    loop {
        match rx.recv_timeout(Duration::from_millis(5)) {
            Ok(line) => {
                let reply = execute(&mut view, serde_json::from_str(&line)?);
                println!("RV8:{}", serde_json::to_string(&reply)?);
                io::stdout().flush()?;
            }
            Err(mpsc::RecvTimeoutError::Timeout) => view.tick(),
            Err(mpsc::RecvTimeoutError::Disconnected) => return Ok(()),
        }
    }
}
