//! Lumi Spotify engine.
//!
//! Runs a librespot Spotify Connect receiver and exposes:
//!   GET  /health              liveness + session status
//!   GET  /state               current playback state (JSON)
//!   POST /control/{action}    play | pause | toggle | next | previous | volume | seek |
//!                             shuffle | repeat | load | activate
//!   POST /logout              forget cached credentials and stop the session
//!   GET  /token?scopes=...    mint a Spotify Web API access token from the live session
//!   GET  /events              WebSocket: state updates, optional `?levels=1` spectrum frames
//!
//! Authentication happens through Spotify Connect Zeroconf discovery: the user selects
//! the device in an official Spotify app and that app hands over a reusable credential
//! blob. No password is ever requested or stored. Credentials are cached by librespot
//! in `<cache>/credentials.json` so the device reconnects after a restart.

mod levels;
mod state;

use std::{net::SocketAddr, sync::Arc, time::Duration};

use anyhow::Context;
use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Path, Query, State,
    },
    http::StatusCode,
    response::IntoResponse,
    routing::{get, post},
    Json, Router,
};
use futures_util::StreamExt;
use librespot::{
    connect::{ConnectConfig, LoadRequest, LoadRequestOptions, Spirc},
    core::{
        authentication::Credentials, cache::Cache, config::DeviceType, config::SessionConfig,
        session::Session,
    },
    discovery::Discovery,
    playback::{
        audio_backend,
        config::{AudioFormat, PlayerConfig},
        mixer::{self, MixerConfig},
        player::{Player, PlayerEvent},
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha1::{Digest, Sha1};
use tokio::sync::{broadcast, mpsc, Mutex, RwLock};
use tracing::{error, info, warn};

use crate::state::{now_ms, PlaybackState, Repeat, Status};

#[derive(Clone, Debug)]
struct Cfg {
    device_name: String,
    cache_dir: String,
    audio_cache_bytes: u64,
    backend: Option<String>,
    output_device: Option<String>,
    initial_volume: u16,
    bind: SocketAddr,
    zeroconf_port: u16,
}

impl Cfg {
    fn from_env() -> anyhow::Result<Self> {
        let env = |k: &str| std::env::var(k).ok().filter(|v| !v.is_empty());
        Ok(Self {
            device_name: env("SPOTIFY_DEVICE_NAME").unwrap_or_else(|| "Lumi".into()),
            cache_dir: env("SPOTIFY_CACHE_DIR").unwrap_or_else(|| "/data/spotify".into()),
            audio_cache_bytes: env("SPOTIFY_AUDIO_CACHE_MB")
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(512)
                * 1024
                * 1024,
            backend: env("SPOTIFY_BACKEND"),
            output_device: env("SPOTIFY_OUTPUT_DEVICE"),
            initial_volume: env("SPOTIFY_INITIAL_VOLUME")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(50)
                .min(100),
            bind: env("SPOTIFY_ENGINE_BIND")
                .unwrap_or_else(|| "0.0.0.0:8300".into())
                .parse()
                .context("SPOTIFY_ENGINE_BIND")?,
            zeroconf_port: env("SPOTIFY_ZEROCONF_PORT")
                .and_then(|v| v.parse().ok())
                .unwrap_or(5354),
        })
    }

    fn device_id(&self) -> String {
        // Stable per device name so Spotify apps don't show duplicates after restarts.
        hex::encode(Sha1::digest(format!("lumi:{}", self.device_name)))
    }
}

struct Shared {
    cfg: Cfg,
    state: RwLock<PlaybackState>,
    events: broadcast::Sender<String>,
    levels: broadcast::Sender<Arc<Vec<f32>>>,
    spirc: Mutex<Option<Spirc>>,
    session: Mutex<Option<Session>>,
    credentials_tx: mpsc::Sender<Credentials>,
}

type AppState = Arc<Shared>;

impl Shared {
    async fn publish(&self) {
        let snapshot = self.state.read().await.to_json();
        let _ = self.events.send(json!({"type": "state", "state": snapshot}).to_string());
    }

    async fn update<F: FnOnce(&mut PlaybackState)>(&self, f: F) {
        {
            let mut st = self.state.write().await;
            f(&mut st);
        }
        self.publish().await;
    }
}

fn percent_to_volume(p: f64) -> u16 {
    ((p.clamp(0.0, 100.0) / 100.0) * u16::MAX as f64).round() as u16
}

fn volume_to_percent(v: u16) -> u8 {
    ((v as f64 / u16::MAX as f64) * 100.0).round() as u8
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .json()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info,librespot=info".into()),
        )
        .init();

    let cfg = Cfg::from_env()?;
    info!(device = %cfg.device_name, bind = %cfg.bind, "starting lumi spotify engine");

    let (events, _) = broadcast::channel(64);
    let (levels_tx, _) = broadcast::channel(8);
    let (credentials_tx, credentials_rx) = mpsc::channel::<Credentials>(4);

    let shared: AppState = Arc::new(Shared {
        state: RwLock::new(PlaybackState::new(&cfg.device_name, cfg.initial_volume)),
        cfg: cfg.clone(),
        events,
        levels: levels_tx,
        spirc: Mutex::new(None),
        session: Mutex::new(None),
        credentials_tx,
    });

    // Cached credentials from a previous Zeroconf login.
    let cache = make_cache(&cfg)?;
    if let Some(creds) = cache.credentials() {
        info!("found cached Spotify credentials");
        shared.credentials_tx.send(creds).await.ok();
    }

    tokio::spawn(run_discovery(shared.clone()));
    tokio::spawn(supervisor(shared.clone(), credentials_rx));

    let app = Router::new()
        .route("/health", get(health))
        .route("/state", get(get_state))
        .route("/control/{action}", post(control))
        .route("/logout", post(logout))
        .route("/token", get(get_token))
        .route("/events", get(events_ws))
        .with_state(shared.clone());

    let listener = tokio::net::TcpListener::bind(cfg.bind).await?;
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;

    if let Some(spirc) = shared.spirc.lock().await.take() {
        let _ = spirc.shutdown();
    }
    Ok(())
}

fn make_cache(cfg: &Cfg) -> anyhow::Result<Cache> {
    let audio = format!("{}/audio", cfg.cache_dir);
    Cache::new(
        Some(cfg.cache_dir.as_str()),
        Some(cfg.cache_dir.as_str()),
        Some(audio.as_str()),
        Some(cfg.audio_cache_bytes),
    )
    .map_err(|e| anyhow::anyhow!("cache: {e}"))
}

/// Advertise the device on the LAN. Every time a user picks it in a Spotify app we get
/// fresh credentials and (re)start the session with that account.
async fn run_discovery(shared: AppState) {
    let session_config = SessionConfig::default();
    loop {
        let discovery = Discovery::builder(shared.cfg.device_id(), session_config.client_id.clone())
            .name(shared.cfg.device_name.clone())
            .device_type(DeviceType::Speaker)
            .port(shared.cfg.zeroconf_port)
            .launch();
        match discovery {
            Ok(mut discovery) => {
                info!(port = shared.cfg.zeroconf_port, "Spotify Connect discovery advertising");
                while let Some(creds) = discovery.next().await {
                    info!("received credentials via Spotify Connect discovery");
                    if shared.credentials_tx.send(creds).await.is_err() {
                        return;
                    }
                }
                warn!("discovery stream ended; restarting in 5s");
            }
            Err(e) => {
                error!(error = %e, "failed to start Zeroconf discovery (is multicast/host networking available?)");
                shared
                    .update(|s| s.error = Some(format!("Discovery unavailable: {e}")))
                    .await;
            }
        }
        tokio::time::sleep(Duration::from_secs(5)).await;
    }
}

/// Owns the active Spirc. A new credential always replaces the running session.
async fn supervisor(shared: AppState, mut credentials_rx: mpsc::Receiver<Credentials>) {
    let mut current: Option<tokio::task::JoinHandle<()>> = None;
    while let Some(creds) = credentials_rx.recv().await {
        if let Some(spirc) = shared.spirc.lock().await.take() {
            let _ = spirc.shutdown();
        }
        if let Some(handle) = current.take() {
            let _ = tokio::time::timeout(Duration::from_secs(5), handle).await;
        }
        match start_session(shared.clone(), creds).await {
            Ok(handle) => current = Some(handle),
            Err(e) => {
                error!(error = %e, "failed to start Spotify session");
                let msg = e.to_string();
                shared
                    .update(|s| {
                        s.status = Status::Disconnected;
                        s.connected = false;
                        s.error = Some(friendly_error(&msg));
                    })
                    .await;
            }
        }
    }
}

fn friendly_error(msg: &str) -> String {
    let lower = msg.to_lowercase();
    if lower.contains("premium") {
        "Spotify Premium is required for Spotify Connect playback.".into()
    } else if lower.contains("bad credentials") || lower.contains("authentication") {
        "Spotify rejected the stored credentials. Select this device again in the Spotify app."
            .into()
    } else {
        format!("Spotify session error: {msg}")
    }
}

async fn start_session(
    shared: AppState,
    creds: Credentials,
) -> anyhow::Result<tokio::task::JoinHandle<()>> {
    let cfg = &shared.cfg;
    let session_config = SessionConfig {
        device_id: cfg.device_id(),
        ..SessionConfig::default()
    };
    let session = Session::new(session_config, Some(make_cache(cfg)?));

    let mixer_builder = mixer::find(Some("softvol")).context("softvol mixer unavailable")?;
    let mixer = mixer_builder(MixerConfig::default()).map_err(|e| anyhow::anyhow!("{e}"))?;

    let sink_builder = audio_backend::find(cfg.backend.clone())
        .with_context(|| format!("audio backend {:?} not compiled in", cfg.backend))?;
    let output_device = cfg.output_device.clone();
    let levels_tx = shared.levels.clone();
    let audio_format = AudioFormat::default();

    let player = Player::new(
        PlayerConfig::default(),
        session.clone(),
        mixer.get_soft_volume(),
        move || {
            let inner = sink_builder(output_device, audio_format);
            Box::new(levels::LevelSink::new(inner, levels_tx)) as Box<dyn audio_backend::Sink>
        },
    );

    let mut player_events = player.get_player_event_channel();
    let connect_config = ConnectConfig {
        name: cfg.device_name.clone(),
        device_type: DeviceType::Speaker,
        initial_volume: percent_to_volume(cfg.initial_volume as f64),
        ..ConnectConfig::default()
    };

    let (spirc, spirc_task) = Spirc::new(connect_config, session.clone(), creds, player, mixer)
        .await
        .map_err(|e| anyhow::anyhow!("{e}"))?;
    *shared.spirc.lock().await = Some(spirc);
    *shared.session.lock().await = Some(session.clone());

    let user = session.username();
    info!(user = %user, "Spotify session connected");
    shared
        .update(|s| {
            s.connected = true;
            s.user = Some(user.clone());
            s.error = None;
            if s.status == Status::Disconnected {
                s.status = Status::Idle;
            }
        })
        .await;

    // Translate player events into our state model.
    let pump_shared = shared.clone();
    let pump = tokio::spawn(async move {
        while let Some(event) = player_events.recv().await {
            handle_player_event(&pump_shared, event).await;
        }
    });

    let task_shared = shared.clone();
    Ok(tokio::spawn(async move {
        spirc_task.await;
        pump.abort();
        task_shared.session.lock().await.take();
        info!("Spotify session ended");
        task_shared
            .update(|s| {
                s.connected = false;
                s.status = Status::Disconnected;
                s.position_ms = 0;
            })
            .await;
    }))
}

async fn handle_player_event(shared: &AppState, event: PlayerEvent) {
    use PlayerEvent::*;
    match event {
        TrackChanged { audio_item } => {
            let track = state::Track::from_audio_item(&audio_item);
            shared.update(|s| s.track = Some(track)).await;
        }
        Loading { position_ms, .. } => {
            shared
                .update(|s| {
                    s.status = Status::Loading;
                    s.set_position(position_ms);
                })
                .await
        }
        Playing { position_ms, .. } => {
            shared
                .update(|s| {
                    s.status = Status::Playing;
                    s.set_position(position_ms);
                    s.error = None;
                })
                .await
        }
        Paused { position_ms, .. } => {
            shared
                .update(|s| {
                    s.status = Status::Paused;
                    s.set_position(position_ms);
                })
                .await
        }
        Seeked { position_ms, .. }
        | PositionCorrection { position_ms, .. }
        | PositionChanged { position_ms, .. } => {
            shared.update(|s| s.set_position(position_ms)).await
        }
        Stopped { .. } => {
            shared
                .update(|s| {
                    s.status = Status::Idle;
                    s.set_position(0);
                })
                .await
        }
        EndOfTrack { .. } => {}
        Unavailable { track_id, .. } => {
            let id = track_id.to_uri().unwrap_or_default();
            shared
                .update(|s| s.error = Some(format!("Track unavailable: {id}")))
                .await
        }
        VolumeChanged { volume } => {
            shared.update(|s| s.volume = volume_to_percent(volume)).await
        }
        ShuffleChanged { shuffle } => shared.update(|s| s.shuffle = shuffle).await,
        RepeatChanged { context, track } => {
            shared
                .update(|s| {
                    s.repeat = if track {
                        Repeat::Track
                    } else if context {
                        Repeat::Context
                    } else {
                        Repeat::Off
                    }
                })
                .await
        }
        SessionClientChanged { client_name, .. } => {
            shared.update(|s| s.client_name = Some(client_name)).await
        }
        SessionConnected { user_name, .. } => {
            shared
                .update(|s| {
                    s.connected = true;
                    s.user = Some(user_name);
                })
                .await
        }
        SessionDisconnected { .. } => {
            shared
                .update(|s| {
                    s.status = Status::Idle;
                    s.client_name = None;
                })
                .await
        }
        _ => {}
    }
}

// ---------------------------------------------------------------------------
// HTTP handlers

async fn health(State(shared): State<AppState>) -> impl IntoResponse {
    let st = shared.state.read().await;
    Json(json!({"ok": true, "connected": st.connected, "device_name": shared.cfg.device_name}))
}

async fn get_state(State(shared): State<AppState>) -> impl IntoResponse {
    Json(shared.state.read().await.to_json())
}

#[derive(Deserialize, Default)]
struct ControlBody {
    value: Option<Value>,
    uri: Option<String>,
    uris: Option<Vec<String>>,
    shuffle: Option<bool>,
}

type ApiResult = Result<Json<Value>, (StatusCode, Json<Value>)>;

fn api_err(code: StatusCode, msg: impl Into<String>) -> (StatusCode, Json<Value>) {
    (code, Json(json!({"ok": false, "error": msg.into()})))
}

async fn control(
    State(shared): State<AppState>,
    Path(action): Path<String>,
    body: Option<Json<ControlBody>>,
) -> ApiResult {
    let body = body.map(|b| b.0).unwrap_or_default();
    let guard = shared.spirc.lock().await;
    let spirc = guard.as_ref().ok_or_else(|| {
        api_err(
            StatusCode::CONFLICT,
            "Spotify is not connected. Open the Spotify app and select this device.",
        )
    })?;

    let num = |v: &Option<Value>| v.as_ref().and_then(|v| v.as_f64());
    let result = match action.as_str() {
        "play" => spirc.play(),
        "pause" => spirc.pause(),
        "toggle" => spirc.play_pause(),
        "next" => spirc.next(),
        "previous" => spirc.prev(),
        "activate" => spirc.activate(),
        "volume" => {
            let p = num(&body.value)
                .ok_or_else(|| api_err(StatusCode::BAD_REQUEST, "value (0-100) required"))?;
            spirc.set_volume(percent_to_volume(p))
        }
        "seek" => {
            let ms = num(&body.value)
                .ok_or_else(|| api_err(StatusCode::BAD_REQUEST, "value (ms) required"))?;
            spirc.set_position_ms(ms.max(0.0) as u32)
        }
        "shuffle" => {
            let on = body
                .value
                .as_ref()
                .and_then(|v| v.as_bool())
                .ok_or_else(|| api_err(StatusCode::BAD_REQUEST, "value (bool) required"))?;
            spirc.shuffle(on)
        }
        "repeat" => {
            let mode = body.value.as_ref().and_then(|v| v.as_str()).unwrap_or("off");
            match mode {
                "off" => spirc.repeat(false).and_then(|_| spirc.repeat_track(false)),
                "context" => spirc.repeat_track(false).and_then(|_| spirc.repeat(true)),
                "track" => spirc.repeat_track(true),
                _ => return Err(api_err(StatusCode::BAD_REQUEST, "repeat must be off|context|track")),
            }
        }
        "load" => {
            let options = LoadRequestOptions {
                start_playing: true,
                ..LoadRequestOptions::default()
            };
            let request = if let Some(uris) = body.uris.filter(|u| !u.is_empty()) {
                LoadRequest::from_tracks(uris, options)
            } else if let Some(uri) = body.uri {
                if uri.starts_with("spotify:track:") {
                    LoadRequest::from_tracks(vec![uri], options)
                } else {
                    LoadRequest::from_context_uri(uri, options)
                }
            } else {
                return Err(api_err(StatusCode::BAD_REQUEST, "uri or uris required"));
            };
            spirc
                .activate()
                .and_then(|_| spirc.load(request))
                .and_then(|_| match body.shuffle {
                    Some(s) => spirc.shuffle(s),
                    None => Ok(()),
                })
        }
        other => return Err(api_err(StatusCode::NOT_FOUND, format!("unknown action {other}"))),
    };

    result
        .map(|_| Json(json!({"ok": true})))
        .map_err(|e| api_err(StatusCode::BAD_GATEWAY, e.to_string()))
}

async fn logout(State(shared): State<AppState>) -> ApiResult {
    if let Some(spirc) = shared.spirc.lock().await.take() {
        let _ = spirc.shutdown();
    }
    shared.session.lock().await.take();
    let path = std::path::Path::new(&shared.cfg.cache_dir).join("credentials.json");
    if path.exists() {
        std::fs::remove_file(&path)
            .map_err(|e| api_err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
    }
    shared
        .update(|s| {
            s.connected = false;
            s.user = None;
            s.track = None;
            s.status = Status::Disconnected;
        })
        .await;
    Ok(Json(json!({"ok": true})))
}

/// Web API scopes requested by default: catalog search, the user's playlists,
/// library and the current queue. Matches what backend/app/services/spotify_web.py uses.
const DEFAULT_WEB_SCOPES: &str = "user-read-playback-state,user-modify-playback-state,playlist-read-private,user-library-read,user-read-currently-playing";

#[derive(Deserialize)]
struct TokenQuery {
    scopes: Option<String>,
}

/// Mint a Spotify Web API access token from the live librespot session. This reuses
/// the Zeroconf credential the user already granted to this device (no developer app,
/// password or cookie). Returns {access_token, expires_in, scopes}.
async fn get_token(State(shared): State<AppState>, Query(q): Query<TokenQuery>) -> ApiResult {
    let session = {
        let guard = shared.session.lock().await;
        guard.as_ref().cloned().ok_or_else(|| {
            api_err(
                StatusCode::CONFLICT,
                "Spotify is not connected. Open the Spotify app and select this device.",
            )
        })?
    };
    let scopes = q
        .scopes
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_WEB_SCOPES.to_string())
        .replace(' ', ",");
    let token = session
        .token_provider()
        .get_token(&scopes)
        .await
        .map_err(|e| api_err(StatusCode::BAD_GATEWAY, format!("token request failed: {e}")))?;
    Ok(Json(json!({
        "ok": true,
        "access_token": token.access_token,
        "expires_in": token.expires_in.as_secs(),
        "scopes": token.scopes,
    })))
}

#[derive(Deserialize)]
struct EventsQuery {
    #[serde(default)]
    levels: Option<u8>,
}

async fn events_ws(
    ws: WebSocketUpgrade,
    State(shared): State<AppState>,
    Query(q): Query<EventsQuery>,
) -> impl IntoResponse {
    let want_levels = q.levels.unwrap_or(0) == 1;
    ws.on_upgrade(move |socket| stream_events(socket, shared, want_levels))
}

async fn stream_events(mut socket: WebSocket, shared: AppState, want_levels: bool) {
    let mut events = shared.events.subscribe();
    let mut levels = shared.levels.subscribe();
    let initial = json!({"type": "state", "state": shared.state.read().await.to_json()}).to_string();
    if socket.send(Message::Text(initial.into())).await.is_err() {
        return;
    }
    loop {
        tokio::select! {
            ev = events.recv() => match ev {
                Ok(text) => if socket.send(Message::Text(text.into())).await.is_err() { break },
                Err(broadcast::error::RecvError::Lagged(_)) => continue,
                Err(_) => break,
            },
            lv = levels.recv(), if want_levels => match lv {
                Ok(bands) => {
                    let msg = json!({"type": "levels", "bands": *bands, "ts": now_ms()}).to_string();
                    if socket.send(Message::Text(msg.into())).await.is_err() { break }
                }
                Err(broadcast::error::RecvError::Lagged(_)) => continue,
                Err(_) => break,
            },
            incoming = socket.recv() => match incoming {
                Some(Ok(Message::Close(_))) | None | Some(Err(_)) => break,
                _ => {}
            }
        }
    }
}
