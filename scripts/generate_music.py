from __future__ import annotations

import math
import struct
import subprocess
import wave
from pathlib import Path


def _synthesize_bed(out_wav: Path, freqs: list[float], pulse_hz: float, duration: float = 60.0) -> None:
    sample_rate = 44100
    n_samples = int(sample_rate * duration)
    tmp_wav = out_wav.with_name(out_wav.stem + "_raw.wav")
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    with wave.open(str(tmp_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        frames = bytearray()
        chord_len = 7.5
        for i in range(n_samples):
            t = i / sample_rate
            chord_idx = int(t / chord_len) % len(freqs)
            root = freqs[chord_idx]
            # Smooth chord + fifth + octave pad + soft pulse
            pad = (
                0.45 * math.sin(2.0 * math.pi * root * t)
                + 0.25 * math.sin(2.0 * math.pi * (root * 1.5) * t)
                + 0.15 * math.sin(2.0 * math.pi * (root * 2.0) * t + 0.4)
            )
            env = 0.72 + 0.28 * math.sin(2.0 * math.pi * pulse_hz * t)
            # Gentle fade-in/out at loop boundaries (0.5s)
            loop_env = 1.0
            if t < 0.5:
                loop_env = t / 0.5
            elif t > duration - 0.5:
                loop_env = (duration - t) / 0.5

            val = pad * env * loop_env * 0.28
            s_l = max(-32767, min(32767, int(val * 32767)))
            s_r = max(-32767, min(32767, int((val * 0.96) * 32767)))
            frames.extend(struct.pack("<hh", s_l, s_r))
        wf.writeframes(bytes(frames))

    # Low-pass filter via FFmpeg for warm dark background bed
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(tmp_wav),
            "-af",
            "lowpass=f=680,highpass=f=45,loudnorm=I=-20:TP=-3:LRA=8",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    tmp_wav.unlink(missing_ok=True)
    print(f"Music generated: {out_wav}")


if __name__ == "__main__":
    music_dir = Path(__file__).resolve().parent.parent / "assets" / "music"
    _synthesize_bed(music_dir / "platinum_pulse.wav", [110.0, 98.0, 87.31, 98.0], pulse_hz=2.0)
    _synthesize_bed(music_dir / "obsidian_news.wav", [130.81, 116.54, 98.0, 116.54], pulse_hz=1.6)
