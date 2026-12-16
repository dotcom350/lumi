//! Audio sink wrapper that measures the real decoded output and publishes a
//! log-spaced spectrum (used by the optional visualizer). The wrapped sink
//! receives every packet unchanged.

use std::{sync::Arc, time::Instant};

use librespot::playback::{
    audio_backend::{Sink, SinkResult},
    convert::Converter,
    decoder::AudioPacket,
    SAMPLE_RATE,
};
use rustfft::{num_complex::Complex, Fft, FftPlanner};
use tokio::sync::broadcast;

const FFT_SIZE: usize = 2048;
const BANDS: usize = 24;
const MIN_HZ: f32 = 40.0;
const MAX_HZ: f32 = 16_000.0;
const FRAME_INTERVAL_MS: u128 = 33;

pub struct LevelSink {
    inner: Box<dyn Sink>,
    tx: broadcast::Sender<Arc<Vec<f32>>>,
    fft: Arc<dyn Fft<f32>>,
    window: Vec<f32>,
    mono: Vec<f32>,
    last_emit: Instant,
    smoothed: Vec<f32>,
}

impl LevelSink {
    pub fn new(inner: Box<dyn Sink>, tx: broadcast::Sender<Arc<Vec<f32>>>) -> Self {
        let fft = FftPlanner::new().plan_fft_forward(FFT_SIZE);
        let window = (0..FFT_SIZE)
            .map(|i| 0.5 - 0.5 * (2.0 * std::f32::consts::PI * i as f32 / FFT_SIZE as f32).cos())
            .collect();
        Self {
            inner,
            tx,
            fft,
            window,
            mono: Vec::with_capacity(FFT_SIZE * 2),
            last_emit: Instant::now(),
            smoothed: vec![0.0; BANDS],
        }
    }

    fn analyse(&mut self) {
        let mut buf: Vec<Complex<f32>> = self.mono[self.mono.len() - FFT_SIZE..]
            .iter()
            .zip(&self.window)
            .map(|(s, w)| Complex { re: s * w, im: 0.0 })
            .collect();
        self.fft.process(&mut buf);
        let bin_hz = SAMPLE_RATE as f32 / FFT_SIZE as f32;
        let ratio = (MAX_HZ / MIN_HZ).powf(1.0 / BANDS as f32);
        let mut bands = Vec::with_capacity(BANDS);
        for b in 0..BANDS {
            let lo = MIN_HZ * ratio.powi(b as i32);
            let hi = lo * ratio;
            let (lo_bin, hi_bin) = ((lo / bin_hz) as usize, ((hi / bin_hz) as usize).max((lo / bin_hz) as usize + 1));
            let hi_bin = hi_bin.min(FFT_SIZE / 2);
            let mut peak = 0f32;
            for c in &buf[lo_bin.min(hi_bin - 1)..hi_bin] {
                peak = peak.max(c.norm() / (FFT_SIZE as f32 / 4.0));
            }
            // dB scale mapped to 0..1 over a 60 dB window.
            let db = 20.0 * peak.max(1e-6).log10();
            let v = ((db + 60.0) / 60.0).clamp(0.0, 1.0);
            let s = &mut self.smoothed[b];
            *s = if v > *s { v } else { *s * 0.82 + v * 0.18 };
            bands.push((*s * 1000.0).round() / 1000.0);
        }
        let _ = self.tx.send(Arc::new(bands));
    }
}

impl Sink for LevelSink {
    fn start(&mut self) -> SinkResult<()> {
        self.inner.start()
    }

    fn stop(&mut self) -> SinkResult<()> {
        // Publish silence so visualizers settle when playback stops.
        if self.tx.receiver_count() > 0 {
            let _ = self.tx.send(Arc::new(vec![0.0; BANDS]));
        }
        self.mono.clear();
        self.inner.stop()
    }

    fn write(&mut self, packet: AudioPacket, converter: &mut Converter) -> SinkResult<()> {
        if self.tx.receiver_count() > 0 {
            if let AudioPacket::Samples(samples) = &packet {
                for frame in samples.chunks_exact(2) {
                    self.mono.push(((frame[0] + frame[1]) * 0.5) as f32);
                }
                if self.mono.len() > FFT_SIZE * 2 {
                    let excess = self.mono.len() - FFT_SIZE;
                    self.mono.drain(..excess);
                }
                if self.mono.len() >= FFT_SIZE
                    && self.last_emit.elapsed().as_millis() >= FRAME_INTERVAL_MS
                {
                    self.last_emit = Instant::now();
                    self.analyse();
                }
            }
        }
        self.inner.write(packet, converter)
    }
}
