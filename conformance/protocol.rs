#[derive(serde::Serialize, serde::Deserialize)]
pub enum Request {
    Navigate(String),
    Evaluate(String),
    /// Evaluates the script in the world of the host of the page.
    EvaluateInHostWorld(String),
    Click(f32, f32),
    MouseMove(f32, f32),
    MouseButton {
        x: f32,
        y: f32,
        button: u8,
        down: bool,
    },
    Type(String),
    Tab,
    Delete {
        backward: bool,
    },
    Key {
        key: String,
        code: String,
        down: bool,
        shift: bool,
    },
}

pub type Reply = Result<String, String>;
