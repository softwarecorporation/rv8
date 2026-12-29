//! WebExtensions API dispatcher.
//!
//! `ApiRequest` carries a `namespace` and `method` plus JSON arguments.
//! Namespaces may contain a dot for events, e.g. `runtime.onMessage` or
//! `tabs.onCreated`. The dispatcher routes to per-namespace handlers in
//! `namespaces.rs`.

use serde_json::Value;

use super::permissions::PermissionSet;
use super::runtime::{ExtensionId, ExtensionRuntime, ExtensionTab};

/// A request from an extension JavaScript context to the adapter.
#[derive(Debug, Clone)]
pub struct ApiRequest {
    pub namespace: String,
    pub method: String,
    pub args: Vec<Value>,
    pub extension_id: ExtensionId,
}

impl ApiRequest {
    pub fn new(namespace: &str, method: &str, extension_id: ExtensionId) -> Self {
        Self {
            namespace: namespace.to_string(),
            method: method.to_string(),
            args: Vec::new(),
            extension_id,
        }
    }

    pub fn with_args(mut self, args: Vec<Value>) -> Self {
        self.args = args;
        self
    }

    /// Convenience: first positional argument as JSON object.
    pub fn options(&self, idx: usize) -> Option<&serde_json::Map<String, Value>> {
        self.args.get(idx).and_then(|v| v.as_object())
    }

    /// Convenience: first positional argument as string.
    pub fn string_arg(&self, idx: usize) -> Option<&str> {
        self.args.get(idx).and_then(|v| v.as_str())
    }

    /// Convenience: argument as u64.
    pub fn u64_arg(&self, idx: usize) -> Option<u64> {
        self.args.get(idx).and_then(|v| v.as_u64())
    }

    /// Convenience: argument as i64.
    pub fn i64_arg(&self, idx: usize) -> Option<i64> {
        self.args.get(idx).and_then(|v| v.as_i64())
    }

    // Carry the exact document checked here through the queue to the renderer.
    pub(super) fn injection(
        &self,
        runtime: &ExtensionRuntime,
        granted: &PermissionSet,
    ) -> Result<(&serde_json::Map<String, Value>, ExtensionTab), String> {
        let target = self.options(0).and_then(|details| {
            let id = details.get("target")?.get("tabId")?.as_u64()?;
            Some((details, id))
        });
        let (details, id) = target.ok_or_else(|| {
            format!("scripting.{} requires target.tabId", self.method)
        })?;
        Ok((details, check_tab_access(self, granted, runtime.tab(id))?))
    }
}

pub type ApiResponse = Result<Value, String>;

/// Public dispatch entry used by `ExtensionRuntime::call_api`.
pub fn dispatch(runtime: &ExtensionRuntime, req: ApiRequest) -> ApiResponse {
    let granted = check_permissions(runtime, &req)?;
    namespaces::handle(runtime, req, &granted)
}

/// Dotted storage areas and events inherit their namespace's permission.
/// The two menu names and the two DNR grants are alternatives, not cumulative.
fn required_permissions(namespace: &str, method: &str) -> &'static [&'static str] {
    let ns = namespace.split_once('.').map_or(namespace, |(ns, _)| ns);
    match ns {
        "storage" => &["storage"],
        "alarms" => &["alarms"],
        "bookmarks" => &["bookmarks"],
        "history" => &["history"],
        "downloads" => &["downloads"],
        "notifications" => &["notifications"],
        "contextMenus" | "menus" => &["contextMenus", "menus"],
        "cookies" => &["cookies"],
        "scripting" => &["scripting"],
        // This adapter implements eval with the same tab script driver.
        "devtools" if namespace == "devtools.inspectedWindow" && method == "eval" => &["scripting"],
        "declarativeNetRequest" => &[
            "declarativeNetRequest",
            "declarativeNetRequestWithHostAccess",
        ],
        "identity" => &["identity"],
        "userScripts" => &["userScripts"],
        "webRequest" => &["webRequest"],
        "webNavigation" => &["webNavigation"],
        "management" if !matches!(method, "getSelf" | "uninstallSelf") => &["management"],
        _ => &[],
    }
}

// The bridge also checks local executeScript calls here. Cookie and DevTools
// handlers use the returned grants when resolving their own targets.
pub(super) fn check_permissions(
    runtime: &ExtensionRuntime,
    req: &ApiRequest,
) -> Result<PermissionSet, String> {
    let required = required_permissions(&req.namespace, &req.method);
    let granted = runtime
        .get(&req.extension_id)
        .filter(|ext| ext.enabled)
        .ok_or("extension is not enabled")?
        .permissions;
    if !required.is_empty() && !required.iter().any(|perm| granted.has_api(perm)) {
        return Err(format!(
            "{}.{} requires the \"{}\" permission",
            req.namespace, req.method, required[0]
        ));
    }

    Ok(granted)
}

fn check_tab_access(
    req: &ApiRequest,
    granted: &PermissionSet,
    tab: Option<ExtensionTab>,
) -> Result<ExtensionTab, String> {
    // activeTab requires a user invocation. The runtime tracks selection only,
    // so it cannot establish a temporary grant for this extension and origin.
    tab.filter(|tab| !tab.url.is_empty() && granted.has_host(&tab.url))
        .ok_or_else(|| {
            format!(
                "{}.{} requires host permission for the target tab",
                req.namespace, req.method
            )
        })
}

mod namespaces;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::storage::CookieJar;
    use serde_json::json;
    use std::sync::Arc;

    fn runtime_with(mut manifest: Value) -> (ExtensionRuntime, ExtensionId, tempfile::TempDir) {
        let dir = tempfile::tempdir().unwrap();
        let rt = ExtensionRuntime::new(dir.path().join("extensions"));
        let ext_dir = rt.extensions_dir().join("perm-ext");
        std::fs::create_dir(&ext_dir).unwrap();
        manifest["name"] = json!("P");
        manifest["version"] = json!("1.0");
        std::fs::write(ext_dir.join("manifest.json"), manifest.to_string()).unwrap();
        let id = rt.load_from_dir(&ext_dir).unwrap();
        (rt, id, dir)
    }

    #[test]
    fn api_calls_require_the_declared_permission() {
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 3, "optional_permissions": ["history"],
            "host_permissions": ["https://example.com/*"]
        }));
        for (namespace, method, permission) in [
            ("storage.local", "get", "storage"),
            ("history", "search", "history"),
            ("webRequest.onBeforeRequest", "addListener", "webRequest"),
            ("webNavigation.onCompleted", "hasListeners", "webNavigation"),
            ("management", "getAll", "management"),
            ("cookies", "get", "cookies"),
            ("scripting", "executeScript", "scripting"),
            ("userScripts", "register", "userScripts"),
            ("devtools.inspectedWindow", "eval", "scripting"),
        ] {
            assert_eq!(
                rt.call_api(ApiRequest::new(namespace, method, id.clone())),
                Err(format!(
                    "{namespace}.{method} requires the \"{permission}\" permission"
                ))
            );
        }
        for (namespace, method) in [
            ("runtime", "getManifest"),
            ("tabs", "query"),
            ("management", "getSelf"),
        ] {
            rt.call_api(ApiRequest::new(namespace, method, id.clone()))
                .unwrap();
        }
    }

    #[test]
    fn declared_permissions_cover_storage_events_and_aliases() {
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 3,
            "permissions": ["storage", "menus", "declarativeNetRequestWithHostAccess"]
        }));
        for (namespace, method) in [
            ("storage.local", "get"),
            ("contextMenus.onClicked", "addListener"),
            ("declarativeNetRequest", "getDynamicRules"),
        ] {
            rt.call_api(ApiRequest::new(namespace, method, id.clone()))
                .unwrap();
        }
        let get = ApiRequest::new("storage.local", "get", id.clone());
        rt.set_enabled(&id, false).unwrap();
        assert!(rt.call_api(get.clone()).is_err());
        rt.set_enabled(&id, true).unwrap();
        assert!(rt.call_api(get.clone()).is_ok());
        rt.unload(&id);
        assert!(rt.call_api(get).is_err());
    }

    #[test]
    fn cookie_calls_require_host_access_to_the_cookie_domain() {
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 3, "permissions": ["cookies"],
            "host_permissions": ["https://a.example.com/*"]
        }));
        let jar = Arc::new(CookieJar::ephemeral());
        rt.set_cookie_jar(jar.clone());
        let call = |method: &str, details: Value| {
            rt.call_api(ApiRequest::new("cookies", method, id.clone()).with_args(vec![details]))
        };
        for (method, details) in [
            (
                "get",
                json!({"url": "https://bank.test/", "domain": "a.example.com"}),
            ),
            ("get", json!({"domain": "a.example.com/path"})),
            (
                "set",
                json!({"url": "http://a.example.com/", "name": "sid"}),
            ),
            ("remove", json!({"domain": ".bank.test", "name": "sid"})),
            ("getAll", json!({"domain": "a.example.com"})),
            ("getAll", json!({})),
        ] {
            let denied = call(method, details).unwrap_err();
            assert!(denied.contains("host permission"), "{method}: {denied}");
        }

        let details = json!({"url": "https://a.example.com/", "name": "sid", "value": "ok"});
        let cookie = call("set", details.clone()).unwrap();
        assert_eq!(call("get", details.clone()).unwrap(), cookie);
        let mut parent = jar.get("a.example.com", "/", "sid").unwrap();
        parent.domain = ".example.com".into();
        jar.insert(parent).unwrap();
        assert_eq!(call("getAll", details), Ok(json!([cookie])));
        let remove = json!({"domain": "a.example.com", "name": "sid"});
        assert_eq!(call("remove", remove), Ok(json!(true)));
    }

    #[test]
    fn cookie_paths_are_encoded_only_for_permission_checks() {
        let question_mark = "https://example.com/a%3Fb";
        let space = "https://example.com/a%20b";
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 3, "permissions": ["cookies"],
            "host_permissions": [question_mark, space]
        }));
        let jar = Arc::new(CookieJar::ephemeral());
        rt.set_cookie_jar(jar.clone());
        let call = |method: &str, details: Value| {
            rt.call_api(ApiRequest::new("cookies", method, id.clone()).with_args(vec![details]))
        };
        let ungranted = json!({"domain": "example.com", "path": "/a", "name": "sid"});
        assert!(call("get", ungranted).unwrap_err().contains("host permission"));
        for (path, url) in [("/a?b", question_mark), ("/a b", space)] {
            let details = json!({
                "domain": "example.com", "path": path, "name": "sid", "value": "ok"
            });
            let cookie = call("set", details.clone()).unwrap();
            assert_eq!(cookie["path"], path);
            assert_eq!(jar.get("example.com", path, "sid").unwrap().value, "ok");
            assert_eq!(call("get", details.clone()).unwrap(), cookie);
            assert_eq!(call("getAll", json!({"url": url})), Ok(json!([cookie])));
            assert_eq!(call("remove", details), Ok(json!(true)));
            assert!(jar.get("example.com", path, "sid").is_none());
        }
    }

    #[test]
    fn script_injection_requires_host_access_to_the_tab() {
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 2, "permissions": ["scripting", "https://*.example.com/*"]
        }));
        rt.new_tab(1, "https://foo.example.com/");
        rt.new_tab(2, "https://bank.test/");
        let inject = |method: &str, tab: u64| {
            rt.call_api(
                ApiRequest::new("scripting", method, id.clone()).with_args(vec![json!({
                    "target": {"tabId": tab}, "code": "1", "css": "body {}"
                })]),
            )
            .unwrap_err()
        };
        for method in ["executeScript", "insertCSS", "removeCSS"] {
            assert!(inject(method, 2).contains("host permission"));
            assert!(inject(method, 99).contains("host permission"));
        }
        let missing_tab = ApiRequest::new("scripting", "executeScript", id.clone())
            .with_args(vec![json!({"target": {"url": "https://foo.example.com/"}})]);
        assert!(rt
            .call_api(missing_tab)
            .unwrap_err()
            .contains("target.tabId"));
        // An allowed call reaches the driver lookup; no driver is installed here.
        assert!(inject("executeScript", 1).contains("browser driver"));
        assert!(inject("insertCSS", 1).contains("browser driver"));
        rt.commit_document(1, 2, "https://bank.test/");
        assert!(inject("executeScript", 1).contains("host permission"));
        let eval =
            ApiRequest::new("devtools.inspectedWindow", "eval", id).with_args(vec![json!("1")]);
        assert!(rt.call_api(eval).unwrap_err().contains("host permission"));
    }

    #[test]
    fn selecting_a_tab_does_not_grant_active_tab_access() {
        let (rt, id, _dir) = runtime_with(json!({
            "manifest_version": 3, "permissions": ["scripting", "activeTab", "cookies"]
        }));
        rt.new_tab(1, "https://example.com/");
        rt.new_tab(2, "https://example.com/");
        rt.set_active_tab(1);
        let inject = ApiRequest::new("scripting", "executeScript", id.clone())
            .with_args(vec![json!({"target": {"tabId": 1}, "code": "1"})]);
        assert!(rt
            .call_api(inject.clone())
            .unwrap_err()
            .contains("host permission"));
        let cookie = ApiRequest::new("cookies", "get", id)
            .with_args(vec![json!({"url": "https://example.com/"})]);
        assert!(rt.call_api(cookie).unwrap_err().contains("host permission"));
        rt.set_active_tab(2);
        assert!(rt.call_api(inject).unwrap_err().contains("host permission"));
    }
}
