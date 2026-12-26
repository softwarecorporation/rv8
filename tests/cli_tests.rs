use rv8::ipc::{self, BrowserMessage, IpcReceiver, IpcSender, IpcServer, RendererMessage};
use std::process::Command;
use std::time::Duration;

fn with_renderer(
    check: impl FnOnce(IpcSender<RendererMessage>, IpcReceiver<BrowserMessage>) + Send + 'static,
) {
    let (name, server) = IpcServer::create_bootstrap_server().unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=renderer")
        .arg(format!("--channel-id={name}"))
        .arg("--tab-id=4294967311")
        .spawn()
        .unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let (_, renderer) = server.accept().unwrap();
        let (browser_tx, events) = ipc::channel().unwrap();
        renderer
            .send(RendererMessage::Initialize { browser_tx })
            .unwrap();
        check(renderer, events);
        let _ = tx.send(());
    });
    let done = rx.recv_timeout(Duration::from_secs(15));
    if done.is_err() {
        let _ = child.kill();
    }
    let status = child.wait().unwrap();
    done.expect("renderer IPC check failed or timed out");
    assert!(status.success());
}

#[test]
fn renderer_replies_to_the_assigned_tab_and_exits_on_disconnect() {
    with_renderer(|renderer, events| {
        renderer
            .send(RendererMessage::ExecuteScript {
                script: "1 + 2".into(),
                callback_id: 17,
            })
            .unwrap();
        drop(renderer);
        assert!(matches!(
            events.recv().unwrap(),
            BrowserMessage::ScriptResult {
                tab_id: 4294967311,
                callback_id: 17,
                ..
            }
        ));
        assert!(events.recv().is_err());
    });
}

#[cfg(feature = "servo-render")]
#[test]
fn renderer_reports_page_changes_without_another_command() {
    with_renderer(|renderer, events| {
        let page = "data:text/html,<title>initial</title><style>html{background:red}</style>";
        renderer
            .send(RendererMessage::Navigate { url: page.into() })
            .unwrap();
        let mut url = String::new();
        let mut title = String::new();
        let mut pixel = None;
        loop {
            match events.recv().unwrap() {
                BrowserMessage::Navigate { url: next, .. } => url = next,
                BrowserMessage::TitleChanged { title: next, .. } => title = next,
                BrowserMessage::FrameReady { frame, .. } => pixel = Some(frame.pixels[..4].to_vec()),
                BrowserMessage::LoadComplete { .. } => break,
                _ => (),
            }
        }
        assert_eq!(url, url::Url::parse(page).unwrap().as_str());
        assert_eq!(title, "initial");
        assert_eq!(pixel.unwrap(), [0, 0, 255, 255]);
        renderer
            .send(RendererMessage::ExecuteScript {
                script: "setTimeout(() => requestAnimationFrame(() => {
                    document.title = ''; document.documentElement.style.background = 'lime';
                }), 50)".into(),
                callback_id: 18,
            })
            .unwrap();
        let mut green = false;
        while !green || !title.is_empty() {
            match events.recv().unwrap() {
                BrowserMessage::TitleChanged { title: next, .. } => title = next,
                BrowserMessage::FrameReady { frame, .. } => green = frame.pixels[..4] == [0, 255, 0, 255],
                BrowserMessage::ScriptResult { result, .. } => { result.unwrap(); }
                other => panic!("unexpected page event: {other:?}"),
            }
        }
        renderer.send(RendererMessage::Shutdown).unwrap();
    });
}

#[test]
fn test_unknown_process_type() {
    let output = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=unknown")
        .output()
        .expect("Failed to execute process");

    assert!(!output.status.success());

    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stderr.contains("Unknown process type: unknown") || stdout.contains("Unknown process type: unknown"),
        "Expected error message not found. stdout: {}, stderr: {}", stdout, stderr
    );
}

#[test]
fn test_renderer_process_requires_channel_id() {
    let output = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=renderer")
        .output()
        .expect("Failed to execute process");

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stderr.contains("Renderer process requires --channel-id") || stdout.contains("Renderer process requires --channel-id"),
        "Expected panic message not found. stdout: {}, stderr: {}", stdout, stderr
    );
}

#[test]
fn test_gpu_process_requires_channel_id() {
    let output = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=gpu")
        .output()
        .expect("Failed to execute process");

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stderr.contains("GPU process requires --channel-id") || stdout.contains("GPU process requires --channel-id"),
        "Expected panic message not found. stdout: {}, stderr: {}", stdout, stderr
    );
}

#[test]
fn test_network_process_requires_channel_id() {
    let output = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=network")
        .output()
        .expect("Failed to execute process");

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stderr.contains("Network process requires --channel-id") || stdout.contains("Network process requires --channel-id"),
        "Expected panic message not found. stdout: {}, stderr: {}", stdout, stderr
    );
}

#[test]
fn test_utility_process_requires_channel_id() {
    let output = Command::new(env!("CARGO_BIN_EXE_rv8"))
        .arg("--type=utility")
        .output()
        .expect("Failed to execute process");

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);

    assert!(
        stderr.contains("Utility process requires --channel-id") || stdout.contains("Utility process requires --channel-id"),
        "Expected panic message not found. stdout: {}, stderr: {}", stdout, stderr
    );
}
