use std::process::Command;

#[test]
fn renderer_replies_to_the_assigned_tab_and_exits_on_disconnect() {
    use rv8::ipc::{self, BrowserMessage, IpcServer, RendererMessage};
    use std::time::Duration;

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
        renderer
            .send(RendererMessage::ExecuteScript {
                script: "1 + 2".into(),
                callback_id: 17,
            })
            .unwrap();
        drop(renderer);
        let reply = events.recv().unwrap();
        assert!(events.recv().is_err());
        tx.send(reply).unwrap();
    });
    let reply = rx.recv_timeout(Duration::from_secs(10));
    if reply.is_err() {
        let _ = child.kill();
    }
    assert!(child.wait().unwrap().success());
    assert!(matches!(
        reply.unwrap(),
        BrowserMessage::ScriptResult {
            tab_id: 4294967311,
            callback_id: 17,
            ..
        }
    ));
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
