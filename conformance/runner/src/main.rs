#[path = "../../protocol.rs"]
mod protocol;
use protocol::{Reply, Request};
use rover_browser_agent::conformance::{self, ConformanceEngine};
use rover_browser_agent::{fixture, testing};
use rover_browser_agent::{
    executor::PageWorker, snapshot, ControlState, Element, EngineError as Error, PageEngine,
    Snapshot, TabId, World,
};
use std::cell::Cell;
use std::collections::HashMap;
use std::io::{self, BufRead, BufReader, Write};
use std::process::{Child, Command, ExitCode, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

struct Tab {
    child: Child,
    replies: Receiver<Reply>,
    address: String,
    loaded: Cell<bool>,
}

impl Drop for Tab {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Tab {
    fn spawn() -> io::Result<Self> {
        let path = std::env::current_exe()?.with_file_name("rv8-conformance-renderer");
        let mut child = Command::new(path)
            .env("RV8_LOAD_TIMEOUT_SECS", "15")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let output = child.stdout.take().expect("piped renderer output");
        let (send, replies) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines().map_while(Result::ok) {
                if let Some(json) = line.strip_prefix("RV8:") {
                    let reply = serde_json::from_str(json).unwrap_or_else(|e| Err(e.to_string()));
                    if send.send(reply).is_err() {
                        break;
                    }
                }
            }
        });
        Ok(Self {
            child,
            replies,
            address: String::new(),
            loaded: Cell::new(false),
        })
    }

    fn send(&self, request: Request) -> Result<(), Error> {
        let mut input = self.child.stdin.as_ref().expect("piped renderer input");
        let line = serde_json::to_string(&request).map_err(|e| Error::Internal(e.to_string()))?;
        writeln!(input, "{line}").map_err(|e| Error::Internal(e.to_string()))
    }

    fn receive(&self) -> Result<String, Error> {
        self.replies
            .recv_timeout(Duration::from_secs(65))
            .map_err(|e| Error::Internal(format!("renderer: {e}")))?
            .map_err(Error::Script)
    }

    fn call(&self, request: Request) -> Result<String, Error> {
        if !self.loaded.get() {
            return Err(Error::Unavailable("navigation pending".into()));
        }
        self.send(request)?;
        self.receive()
    }

    fn script(&self, script: String) -> Result<String, Error> {
        self.call(Request::Evaluate(script))
    }
}

#[derive(Default)]
struct Engine {
    tabs: HashMap<TabId, Tab>,
    next: u64,
}

impl Engine {
    fn tab(&self, id: TabId) -> Result<&Tab, Error> {
        self.tabs.get(&id).ok_or(Error::TabClosed(id))
    }
}

impl ConformanceEngine for Engine {
    fn open(address: &str) -> Result<(PageWorker<Self>, TabId), Error> {
        let mut engine = Self::default();
        let id = Self::open_in(&mut engine, address)?;
        Ok((PageWorker::new(engine), id))
    }

    fn open_in(engine: &mut Self, address: &str) -> Result<TabId, Error> {
        let mut tab = Tab::spawn().map_err(|e| Error::Internal(e.to_string()))?;
        tab.address = address.into();
        tab.send(Request::Navigate(address.into()))?;
        tab.receive()?;
        tab.loaded.set(true);
        engine.next += 1;
        let id = TabId(engine.next);
        engine.tabs.insert(id, tab);
        Ok(id)
    }

    fn close(&mut self, tab: TabId) -> bool {
        self.tabs.remove(&tab).is_some()
    }

    fn navigate(&mut self, id: TabId, address: &str) -> Result<(), Error> {
        let tab = self.tabs.get_mut(&id).ok_or(Error::TabClosed(id))?;
        if !tab.loaded.get() {
            return Err(Error::Unavailable("navigation pending".into()));
        }
        tab.send(Request::Navigate(address.into()))?;
        tab.address = address.into();
        tab.loaded.set(false);
        Ok(())
    }

    fn is_loaded(&self, id: TabId, address: &str) -> Result<bool, Error> {
        let tab = self.tab(id)?;
        if tab.address != address {
            return Ok(false);
        }
        if !tab.loaded.get() {
            match tab.replies.try_recv() {
                Ok(reply) => {
                    reply.map_err(Error::Internal)?;
                    tab.loaded.set(true);
                }
                Err(TryRecvError::Empty) => return Ok(false),
                Err(TryRecvError::Disconnected) => {
                    return Err(Error::Internal("renderer exited".into()))
                }
            }
        }
        Ok(true)
    }

    fn draw_frame() {
        // The renderer pumps Servo independently, including during navigate().
        std::thread::sleep(Duration::from_millis(16));
    }
}

impl PageEngine for Engine {
    fn read(&self, tab: TabId) -> Result<Snapshot, Error> {
        self.read_after(tab, 0)
    }

    /// The read runs in the world of the host, as it does in the engines of Rover.
    fn read_after(&self, tab: TabId, skip: usize) -> Result<Snapshot, Error> {
        let json = self
            .tab(tab)?
            .call(Request::EvaluateInHostWorld(format!("({})({skip})", snapshot::SCRIPT)))?;
        snapshot::parse(&json, tab)
    }

    fn activate(&self, tab: TabId, element: &Element) -> Result<(), Error> {
        let (x, y) = element.click_point();
        if !(0.0..800.0).contains(&x) || !(0.0..600.0).contains(&y) {
            return Err(Error::Unavailable(format!("({x}, {y}) outside viewport")));
        }
        self.tab(tab)?.call(Request::Click(x as f32, y as f32))?;
        Ok(())
    }

    fn scroll_into_view(&self, tab: TabId, element: &Element) -> Result<(), Error> {
        let result = self.tab(tab)?.script(snapshot::scroll_script(element))?;
        if result != "scrolled" {
            return Err(Error::Script(format!("scroll returned {result:?}")));
        }
        Ok(())
    }

    /// Gives new text to a field as the engines of Rover do. A script of the
    /// host watches the click, and selects the whole text of the field when
    /// the click reached it and the field kept the focus. The text is typed
    /// over the selection, and an empty text deletes the selection with one
    /// key. Nothing depends on where the click leaves the caret, and a field
    /// whose click moves the focus to another is left as it is.
    fn type_text(&self, tab: TabId, element: &Element, text: &str) -> Result<(), Error> {
        refuse_control_characters(text)?;
        let (prepare, script) = snapshot::selection_scripts(element);
        let view = self.tab(tab)?;
        if view.call(Request::EvaluateInHostWorld(prepare))? != "ready" {
            return Err(Error::Script("the field is gone".to_string()));
        }
        self.activate(tab, element)?;
        // The click reaches the page through other threads, so the script of the
        // host answers `waiting` until it has seen it.
        let deadline = Instant::now() + Duration::from_secs(2);
        let selected = loop {
            let answer = view.call(Request::EvaluateInHostWorld(script.clone()))?;
            if answer != "waiting" || Instant::now() >= deadline {
                break answer;
            }
            Self::draw_frame();
        };
        if selected != "selected" && selected != "empty" {
            return Err(Error::Script(
                "the field did not select its whole text".to_string(),
            ));
        }
        if text.is_empty() && selected == "selected" {
            view.call(Request::Delete { backward: true })?;
        }
        self.type_and_wait(tab, element, text)
    }

    fn choose_option(&self, tab: TabId, element: &Element, option: &str) -> Result<(), Error> {
        refuse_control_characters(option)?;
        let view = self.tab(tab)?;
        if view.script(snapshot::choice_script(element, option))? != "found" {
            return Err(Error::Script(format!("no option {option:?}")));
        }
        if self.state_of(tab, element)?.option.as_deref() == Some(option) {
            return Ok(());
        }
        if view.script(snapshot::focus_script(element))? != "focused" {
            return Err(Error::Script("choice did not take focus".into()));
        }
        self.type_and_wait(tab, element, option)
    }

    fn state_of(&self, tab: TabId, element: &Element) -> Result<ControlState, Error> {
        snapshot::parse_state(&self.tab(tab)?.script(snapshot::state_script(element))?)
    }

    fn evaluate(&self, tab: TabId, world: World, expression: &str) -> Result<String, Error> {
        let view = self.tab(tab)?;
        match world {
            World::Page => view.script(expression.into()),
            World::Isolated => view.call(Request::EvaluateInHostWorld(expression.into())),
        }
    }
}

/// A field cannot be given a control character other than a space, such as
/// a line break. The text is refused before any key reaches the page.
fn refuse_control_characters(text: &str) -> Result<(), Error> {
    match text.chars().find(|character| character.is_control() && *character != ' ') {
        Some(character) => Err(Error::Script(format!(
            "a field cannot be given the control character U+{:04X}",
            character as u32
        ))),
        None => Ok(()),
    }
}

impl Engine {
    fn type_and_wait(&self, tab: TabId, element: &Element, text: &str) -> Result<(), Error> {
        self.tab(tab)?.call(Request::Type(text.into()))?;
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            let held = self.state_of(tab, element)?;
            if held.value() == text {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(Error::Timeout(format!(
                    "control holds {:?} instead of {text:?}",
                    held.value()
                )));
            }
            Self::draw_frame();
        }
    }
}

/// Tests of the engine of RV8 that the suite it shares with WebKit does not
/// hold. Each returns the reason when it fails.
fn own_tests() -> Vec<(&'static str, fn() -> Result<(), String>)> {
    vec![(
        "rv8_replacement_stays_in_the_clicked_field",
        replacement_stays_in_the_clicked_field,
    )]
}

/// New text replaces the whole text of each kind of field, an empty text
/// clears a field, and a field whose click moves the focus to another field
/// is given nothing: the text does not go into the other field.
fn replacement_stays_in_the_clicked_field() -> Result<(), String> {
    use rover_browser_agent::actions::ActionReport;
    use rover_browser_agent::{SafetyClass, Terminal};

    let html = r#"<textarea>old 🐕 text</textarea><input type=email value='old@example.org'>
        <input type=number value=12345><input onclick='document.querySelector("textarea").focus()' value=keep>"#;
    let (mut worker, tab) = Engine::open(&fixture::data_url(html)).map_err(|error| format!("{error:?}"))?;
    testing::served(&mut worker, |executor| {
        let actions = conformance::actions(&executor);
        let read = executor.read(tab).map_err(|error| format!("{error:?}"))?;
        let set = |index: usize, id: &str, value: &str| -> Result<ActionReport, String> {
            let name = executor
                .target(&read.observation_id, tab, &read.controls[index].tag)
                .map_err(|error| format!("{error:?}"))?;
            actions
                .set_value(id, &name, value, SafetyClass::Reversible, testing::deadline())
                .map_err(|error| format!("{id}: {error:?}"))
        };
        for (index, id, value) in [(0, "clear", ""), (1, "email", "a@b.org"), (2, "number", "42")] {
            let report = set(index, id, value)?;
            if !matches!(report.terminal, Terminal::Succeeded { .. }) {
                return Err(format!("{id}: {:?}", report.reason));
            }
        }
        let report = set(3, "redirect", "wrong")?;
        if report.reason.is_none() {
            return Err("the field whose click moves the focus was given text".to_string());
        }
        let expected = ["", "a@b.org", "42", "keep"];
        for (index, expected) in expected.iter().enumerate() {
            let state = executor
                .state_of(&read.observation_id, tab, &read.controls[index].tag)
                .map_err(|error| format!("{error:?}"))?;
            if state.text != *expected {
                return Err(format!(
                    "control {index} holds {:?} instead of {:?}",
                    state.text, expected
                ));
            }
        }
        Ok(())
    })
}

/// Runs the tests of the engine of RV8, in the way `conformance::run` runs the others.
fn run_own_tests(only: Option<&str>) -> bool {
    let mut passed = true;
    for (name, test) in own_tests() {
        if only.is_some_and(|only| only != name) {
            continue;
        }
        match test() {
            Ok(()) => println!("test {name} ... ok"),
            Err(reason) => {
                println!("test {name} ... FAILED: {reason}");
                passed = false;
            },
        }
        let _ = io::stdout().flush();
    }
    passed
}

fn main() -> io::Result<ExitCode> {
    let shared = conformance::tests::<Engine>();
    let own = own_tests();
    if let Some(name) = std::env::args().nth(1) {
        let passed = if shared.iter().any(|(test, _)| *test == name) {
            conformance::run::<Engine>(Some(&name))
        } else if own.iter().any(|(test, _)| *test == name) {
            run_own_tests(Some(&name))
        } else {
            false
        };
        return Ok(if passed { ExitCode::SUCCESS } else { ExitCode::from(101) });
    }

    // Keep Rover's runner on a main thread and collapse multiline assertion messages.
    // Every test runs in a process of its own, because Servo starts once per process.
    let executable = std::env::current_exe()?;
    let mut passed = true;
    for name in shared.iter().map(|(name, _)| *name).chain(own.iter().map(|(name, _)| *name)) {
        let output = Command::new(&executable).arg(name).output()?;
        let stdout = String::from_utf8_lossy(&output.stdout);
        if output.status.success() && stdout.contains(&format!("test {name} ... ok")) {
            println!("{name} pass");
        } else {
            passed = false;
            let stderr = String::from_utf8_lossy(&output.stderr);
            let reason = stdout
                .split_once(&format!("test {name} ... FAILED: "))
                .and_then(|(_, rest)| rest.rsplit_once("\ntest result:"))
                .map(|(reason, _)| reason.to_owned())
                .unwrap_or_else(|| {
                    stdout
                        .split_once(&format!("test {name} ... FAILED: "))
                        .map(|(_, reason)| reason.trim().to_owned())
                        .unwrap_or_else(|| format!("{}: {}", output.status, stderr.trim()))
                });
            println!("{name} fail {}", reason.replace(['\n', '\r'], " "));
        }
    }
    Ok(if passed { ExitCode::SUCCESS } else { ExitCode::from(101) })
}
