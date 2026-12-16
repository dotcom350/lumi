//! Playback state model shared with the HTTP / WebSocket API.

use std::time::{SystemTime, UNIX_EPOCH};

use librespot::metadata::audio::{AudioItem, UniqueFields};
use serde::Serialize;
use serde_json::Value;

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Disconnected,
    Idle,
    Loading,
    Playing,
    Paused,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Repeat {
    Off,
    Context,
    Track,
}

#[derive(Debug, Clone, Serialize)]
pub struct Track {
    pub uri: String,
    pub name: String,
    pub artists: Vec<String>,
    pub album: String,
    pub duration_ms: u32,
    pub artwork: Option<String>,
    pub kind: &'static str,
}

impl Track {
    pub fn from_audio_item(item: &AudioItem) -> Self {
        let artwork = item
            .covers
            .iter()
            .max_by_key(|c| c.width)
            .map(|c| c.url.clone());
        let (artists, album, kind) = match &item.unique_fields {
            UniqueFields::Track { artists, album, .. } => (
                artists.iter().map(|a| a.name.clone()).collect(),
                album.clone(),
                "track",
            ),
            UniqueFields::Episode { show_name, .. } => (vec![show_name.clone()], show_name.clone(), "episode"),
            UniqueFields::Local { artists, album, .. } => (
                artists.clone().map(|a| vec![a]).unwrap_or_default(),
                album.clone().unwrap_or_default(),
                "local",
            ),
        };
        Self {
            uri: item.uri.clone(),
            name: item.name.clone(),
            artists,
            album,
            duration_ms: item.duration_ms,
            artwork,
            kind,
        }
    }
}

/// Position is reported as (position_ms at position_ts). Clients extrapolate while
/// `status == playing`; every real player event re-anchors it.
#[derive(Debug, Clone, Serialize)]
pub struct PlaybackState {
    pub device_name: String,
    pub status: Status,
    pub connected: bool,
    pub user: Option<String>,
    pub client_name: Option<String>,
    pub track: Option<Track>,
    pub position_ms: u32,
    pub position_ts: u64,
    pub volume: u8,
    pub shuffle: bool,
    pub repeat: Repeat,
    pub error: Option<String>,
}

impl PlaybackState {
    pub fn new(device_name: &str, volume: u16) -> Self {
        Self {
            device_name: device_name.to_string(),
            status: Status::Disconnected,
            connected: false,
            user: None,
            client_name: None,
            track: None,
            position_ms: 0,
            position_ts: now_ms(),
            volume: volume.min(100) as u8,
            shuffle: false,
            repeat: Repeat::Off,
            error: None,
        }
    }

    pub fn set_position(&mut self, ms: u32) {
        self.position_ms = ms;
        self.position_ts = now_ms();
    }

    pub fn to_json(&self) -> Value {
        serde_json::to_value(self).unwrap_or(Value::Null)
    }
}
