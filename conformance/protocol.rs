#[derive(serde::Serialize, serde::Deserialize)]
pub enum Request {
    Navigate(String),
    Evaluate(String),
    Click(f32, f32),
    Type(String),
    Delete { backward: bool },
}

pub type Reply = Result<String, String>;
