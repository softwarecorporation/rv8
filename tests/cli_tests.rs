use rv8::ipc::{self, BrowserMessage, IpcReceiver, IpcSender, IpcServer, RendererMessage};
use std::process::Command;
use std::time::Duration;

#[cfg(unix)]
#[test]
fn renderer_exit_before_connect_does_not_leave_a_blocked_accept() {
    use rv8::core::{ProcessManager, TabId};

    // The manager launches the current executable. The Rust test harness rejects
    // renderer arguments and exits without connecting to the bootstrap server.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    let result = runtime.block_on(async {
        let manager = ProcessManager::new_multi_process();
        tokio::time::timeout(Duration::from_secs(3), manager.spawn_renderer(TabId(1))).await
    });
    // Bound shutdown even if a regression strands a blocking IPC worker.
    runtime.shutdown_timeout(Duration::from_secs(1));
    assert!(matches!(result, Ok(Err(error)) if error.contains("disconnected")));
}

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
        if tx.send(()).is_err() {
            return;
        }
        let (browser_tx, events) = ipc::channel().unwrap();
        renderer
            .send(RendererMessage::Initialize { browser_tx })
            .unwrap();
        check(renderer, events);
        let _ = tx.send(());
    });
    // A cold executable can still be in the macOS loader after 15 seconds.
    // Start the IPC deadline only once the renderer has connected.
    let connected = rx.recv_timeout(Duration::from_secs(180));
    let done = connected.and_then(|()| rx.recv_timeout(Duration::from_secs(15)));
    if done.is_err() {
        let _ = child.kill();
    }
    let status = child.wait().unwrap();
    connected.expect("renderer failed to connect or timed out during startup");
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
fn renderer_exits_when_the_browser_cannot_receive_frames() {
    with_renderer(|renderer, events| {
        drop(events);
        renderer
            .send(RendererMessage::Navigate {
                url: "data:text/html,<title>frame</title>".into(),
            })
            .unwrap();
        // Keep the command channel open until the renderer itself disconnects.
        while renderer.send(RendererMessage::Stop).is_ok() {
            std::thread::sleep(Duration::from_millis(25));
        }
    });
}

#[cfg(feature = "servo-render")]
#[test]
fn background_navigation_resumes_with_the_new_document() {
    with_renderer(|renderer, events| {
        let navigate = |color: &str, script: &str| {
            let url = format!(
                "data:text/html,<title>{color}</title><style>html{{background:{color}}}</style><body><script>{script}</script>"
            );
            renderer.send(RendererMessage::Navigate { url }).unwrap();
        };
        navigate("red", "");
        let initial = loop {
            if let BrowserMessage::FrameReady { frame, .. } = events.recv().unwrap() {
                assert_eq!(frame.pixels[..4], [0, 0, 255, 255]);
                break frame.id;
            }
        };
        renderer.send(RendererMessage::SetFrameDelivery(false)).unwrap();
        renderer.send(RendererMessage::FrameConsumed { id: initial }).unwrap();
        navigate("blue", concat!(
            "const initial = document.visibilityState;",
            "requestAnimationFrame(() => { document.title = 'frame:' + document.visibilityState });",
            "setTimeout(() => { document.title = 'timer:' + initial + ':' + document.visibilityState }, 100)"
        ));
        let mut paused = false;
        let mut loaded = false;
        let mut fired = false;
        while !loaded || !fired {
            match events.recv().unwrap() {
                BrowserMessage::FrameDeliveryPaused { tab_id: 4294967311 } => paused = true,
                BrowserMessage::FrameReady { frame, .. } => {
                    assert!(!paused, "background pixels");
                    renderer.send(RendererMessage::FrameConsumed { id: frame.id }).unwrap();
                }
                BrowserMessage::LoadProgress { .. } => assert!(paused),
                BrowserMessage::LoadComplete { .. } if paused => loaded = true,
                BrowserMessage::TitleChanged { title, .. } if title.starts_with("timer:") => {
                    assert_eq!(title, "timer:hidden:hidden");
                    fired = true;
                }
                BrowserMessage::TitleChanged { title, .. } => assert!(!title.starts_with("frame:")),
                _ => (),
            }
        }
        renderer.send(RendererMessage::SetFrameDelivery(true)).unwrap();
        let mut presented = false;
        let mut resumed = false;
        while !presented || !resumed {
            match events.recv().unwrap() {
                BrowserMessage::FrameReady { frame, .. } => {
                    assert!(frame.id > initial);
                    assert_eq!(frame.pixels[..4], [255, 0, 0, 255]);
                    presented = true;
                }
                BrowserMessage::TitleChanged { title, .. } if title.starts_with("frame:") => {
                    assert_eq!(title, "frame:visible");
                    resumed = true;
                }
                _ => (),
            }
        }
        renderer.send(RendererMessage::Shutdown).unwrap();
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
        let mut initial = None;
        loop {
            match events.recv().unwrap() {
                BrowserMessage::Navigate { url: next, .. } => url = next,
                BrowserMessage::TitleChanged { title: next, .. } => title = next,
                BrowserMessage::FrameReady { frame, .. } => {
                    assert_eq!(frame.pixels[..4], [0, 0, 255, 255]);
                    initial = Some(frame.id);
                }
                BrowserMessage::LoadComplete { .. } => break,
                _ => (),
            }
        }
        assert_eq!(url, url::Url::parse(page).unwrap().as_str());
        assert_eq!(title, "initial");
        let initial = initial.unwrap();
        renderer.send(RendererMessage::FrameConsumed { id: initial }).unwrap();
        renderer
            .send(RendererMessage::ExecuteScript {
                script: "setTimeout(() => requestAnimationFrame(() => {
                    document.title = ''; document.documentElement.style.background = 'lime';
                }), 50)".into(),
                callback_id: 18,
            })
            .unwrap();
        let mut green = None;
        while green.is_none() || !title.is_empty() {
            match events.recv().unwrap() {
                BrowserMessage::TitleChanged { title: next, .. } => title = next,
                BrowserMessage::FrameReady { frame, .. } => {
                    if frame.pixels[..4] == [0, 255, 0, 255] {
                        green = Some(frame.id);
                    } else {
                        renderer.send(RendererMessage::FrameConsumed { id: frame.id }).unwrap();
                    }
                }
                BrowserMessage::ScriptResult { result, .. } => { result.unwrap(); }
                other => panic!("unexpected page event: {other:?}"),
            }
        }
        // A stale acknowledgment must not release the current frame. Scripts
        // and title changes still run while the browser holds the image.
        renderer.send(RendererMessage::FrameConsumed { id: initial }).unwrap();
        renderer.send(RendererMessage::ExecuteScript {
            script: "document.documentElement.style.background = 'blue';
                requestAnimationFrame(() => requestAnimationFrame(() => document.title = 'blue'))".into(),
            callback_id: 19,
        }).unwrap();
        let mut replied = false;
        while !replied || title != "blue" {
            match events.recv().unwrap() {
                BrowserMessage::TitleChanged { title: next, .. } => title = next,
                BrowserMessage::ScriptResult { result, callback_id: 19, .. } => {
                    result.unwrap();
                    replied = true;
                }
                BrowserMessage::FrameReady { .. } => panic!("a stale acknowledgment released a frame"),
                other => panic!("unexpected event while holding the frame: {other:?}"),
            }
        }
        renderer.send(RendererMessage::FrameConsumed { id: green.unwrap() }).unwrap();
        let BrowserMessage::FrameReady { frame, .. } = events.recv().unwrap() else {
            panic!("expected the latest frame");
        };
        assert_eq!(frame.pixels[..4], [255, 0, 0, 255]);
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
