//! Storage subsystems: profile metadata, cookies, IndexedDB, and browser session state.
//!
//! Persistent state lives under [`crate::core::BrowserDataDirs::profile_dir`] in
//! `storage.sled` and `indexeddb.sled` unless incognito mode is enabled (in-memory only).

mod cookie;
mod error;
mod indexeddb;
mod profile;
mod session;

pub use cookie::{Cookie, CookieJar, CookieJarSnapshot, SameSite};
pub use error::StorageError;
pub use indexeddb::{
    DatabaseMetadata, IndexMetadata, IndexedDb, KeyRange, ObjectStoreMetadata, INDEXEDDB_FILE,
};
pub use profile::{ProfileMeta, ProfileStore};
pub use session::{BrowserSessionSnapshot, SessionStore, SessionTab};

use log::info;
use std::path::{Path, PathBuf};

const DB_FILE: &str = "storage.sled";

/// Storage manager for profiles, cookies, IndexedDB, and session snapshots.
pub struct StorageManager {
    db_path: PathBuf,
    ephemeral: bool,
    pub profile: ProfileStore,
    pub cookies: CookieJar,
    /// The first operation opens the separate database and reports any open error.
    pub indexeddb: IndexedDb,
    pub session: SessionStore,
}

impl StorageManager {
    pub async fn new(profile_dir: &Path) -> Result<Self, String> {
        Self::open(profile_dir, false).map_err(|e| e.to_string())
    }

    pub fn open(profile_dir: &Path, incognito: bool) -> Result<Self, StorageError> {
        std::fs::create_dir_all(profile_dir)?;

        if incognito {
            info!("Initializing ephemeral storage (incognito)");
            return Ok(Self {
                db_path: profile_dir.join(DB_FILE),
                ephemeral: true,
                profile: ProfileStore::ephemeral("incognito"),
                cookies: CookieJar::ephemeral(),
                indexeddb: IndexedDb::ephemeral(),
                session: SessionStore::ephemeral("incognito"),
            });
        }

        let db_path = profile_dir.join(DB_FILE);
        info!("Initializing storage at {:?}", db_path);
        let db = sled::open(&db_path)?;

        let cookie_tree = db.open_tree(cookie::COOKIE_TREE)?;
        let session_tree = db.open_tree(session::SESSION_TREE)?;
        let meta_tree = db.open_tree(profile::META_TREE)?;

        let profile_id = profile_dir
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("default")
            .to_string();

        Ok(Self {
            db_path,
            ephemeral: false,
            profile: ProfileStore::open(meta_tree, profile_id.clone())?,
            cookies: CookieJar::open(cookie_tree)?,
            indexeddb: IndexedDb::for_profile(profile_dir)?,
            session: SessionStore::open(session_tree, profile_id)?,
        })
    }

    pub fn db_path(&self) -> &Path {
        &self.db_path
    }

    pub fn is_ephemeral(&self) -> bool {
        self.ephemeral
    }

    pub async fn flush(&self) {
        info!("Flushing storage at {:?}", self.db_path);
    }
}

// A sled writer can retain the file lock briefly after the last tree drops.
#[cfg(test)]
fn reopen<T>(open: impl Fn() -> Result<T, StorageError>) -> Result<T, StorageError> {
    use std::time::{Duration, Instant};

    let deadline = Instant::now() + Duration::from_secs(1);
    loop {
        let result = open();
        let Err(StorageError::Db(sled::Error::Io(error))) = &result else {
            return result;
        };
        // sled 0.34 wraps the OS error as Other, retaining its kind only in the message.
        let message = error.to_string();
        if !message.starts_with("could not acquire lock on ")
            || !message.contains("kind: WouldBlock,")
            || Instant::now() >= deadline
        {
            return result;
        }
        std::thread::sleep(Duration::from_millis(1));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn persistent_storage_round_trip() {
        let dir = tempfile::tempdir().expect("tempdir");
        {
            let storage = StorageManager::open(dir.path(), false).expect("open");
            storage
                .cookies
                .insert(Cookie {
                    name: "token".into(),
                    value: "xyz".into(),
                    domain: "rv8.local".into(),
                    path: "/".into(),
                    expires_at: None,
                    max_age_secs: None,
                    secure: false,
                    http_only: true,
                    same_site: None,
                })
                .expect("cookie");
            storage
                .session
                .upsert_tab(SessionTab {
                    tab_id: 7,
                    url: "https://rv8.local".into(),
                    title: "RV8".into(),
                })
                .expect("tab");
        }

        let storage = reopen(|| StorageManager::open(dir.path(), false)).expect("reopen");
        assert_eq!(storage.cookies.all().len(), 1);
        assert_eq!(storage.session.snapshot().tabs.len(), 1);
    }

    #[test]
    fn indexeddb_opens_on_first_use_and_retries_after_a_failed_open() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join(INDEXEDDB_FILE);
        {
            let storage = StorageManager::open(dir.path(), false).unwrap();
            let handle = storage.indexeddb.clone();
            assert!(!path.exists());

            std::fs::write(&path, b"not a directory").unwrap();
            assert!(matches!(handle.get_metadata("app"), Err(StorageError::Db(_))));
            std::fs::remove_file(&path).unwrap();

            handle.set_metadata("app", DatabaseMetadata::new("app", 2)).unwrap();
            assert_eq!(storage.indexeddb.get_metadata("app").unwrap().version, 2);
        }
        let reopened = reopen(|| IndexedDb::open(dir.path(), false)).unwrap();
        assert_eq!(reopened.get_metadata("app").unwrap().version, 2);
    }

    #[tokio::test]
    async fn incognito_does_not_persist() {
        let dir = tempfile::tempdir().expect("tempdir");
        let storage = StorageManager::open(dir.path(), true).expect("open");
        storage
            .cookies
            .insert(Cookie {
                name: "ephemeral".into(),
                value: "1".into(),
                domain: "rv8.local".into(),
                path: "/".into(),
                expires_at: None,
                max_age_secs: None,
                secure: false,
                http_only: false,
                same_site: None,
            })
            .expect("cookie");
        storage
            .indexeddb
            .set_metadata("app", DatabaseMetadata::new("app", 1))
            .expect("metadata");
        assert!(storage.is_ephemeral());
        assert_eq!(storage.cookies.all().len(), 1);
        assert_eq!(storage.indexeddb.get_metadata("app").expect("meta").name, "app");

        let persisted = StorageManager::open(dir.path(), false).expect("reopen");
        assert!(persisted.cookies.all().is_empty());
        assert!(matches!(
            persisted.indexeddb.get_metadata("app"),
            Err(StorageError::NotFound(_))
        ));
    }
}
