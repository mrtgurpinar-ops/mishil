# -*- coding: utf-8 -*-
"""
Mışıl Baby — Gapless Studio Audio (Faz 1 + Faz 2) & Manual Stop Fade-Out Regression Tests
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOUNDS_DIR = PROJECT_ROOT / "mobile" / "web-preview" / "sounds"
APP_HTML = PROJECT_ROOT / "public" / "app.html"
IOS_MODULE = PROJECT_ROOT / "mobile" / "modules" / "mishil-lockscreen" / "ios" / "MishilLockScreenModule.swift"
ANDROID_SERVICE = (
    PROJECT_ROOT
    / "mobile"
    / "modules"
    / "mishil-lockscreen"
    / "android"
    / "src"
    / "main"
    / "java"
    / "expo"
    / "modules"
    / "mishillockscreen"
    / "MishilMediaPlaybackService.kt"
)
WEBVIEW_TSX = PROJECT_ROOT / "mobile" / "components" / "MishilUnifiedWebView.tsx"


def test_sounds_static_headers_accept_ranges_and_immutable_cache():
    client = TestClient(app)

    res_m4a = client.get("/sounds/brahms_lullaby.m4a?v=45823")
    assert res_m4a.status_code == 200
    assert res_m4a.headers.get("accept-ranges") == "bytes"
    assert "max-age=604800" in (res_m4a.headers.get("cache-control") or "")
    assert "immutable" in (res_m4a.headers.get("cache-control") or "")
    assert "audio/mp4" in (res_m4a.headers.get("content-type") or "")

    res_mp3 = client.get("/sounds/brahms_lullaby.mp3?v=45823")
    assert res_mp3.status_code == 200
    assert res_mp3.headers.get("accept-ranges") == "bytes"
    assert "audio/mpeg" in (res_mp3.headers.get("content-type") or "")

    # Byte range request support for hardware players + GZip bypass check (Accept-Encoding: gzip must NOT compress audio/206)
    res_range = client.get(
        "/sounds/brahms_lullaby.m4a?v=45823",
        headers={"Range": "bytes=0-1023", "Accept-Encoding": "gzip"},
    )
    assert res_range.status_code == 206
    assert len(res_range.content) == 1024
    assert not res_range.headers.get("content-encoding")

    res_full_gzip = client.get("/sounds/brahms_lullaby.m4a?v=45823", headers={"Accept-Encoding": "gzip"})
    assert res_full_gzip.status_code == 200
    assert not res_full_gzip.headers.get("content-encoding")

    # RFC 7233: multi-range ignored -> full 200 OK; zero suffix -> 416
    res_multi = client.get("/sounds/brahms_lullaby.m4a?v=45823", headers={"Range": "bytes=0-15, 32-47"})
    assert res_multi.status_code == 200
    res_zero_suffix = client.get("/sounds/brahms_lullaby.m4a?v=45823", headers={"Range": "bytes=-0"})
    assert res_zero_suffix.status_code == 416


def test_all_30_tracks_exist_in_dual_format_m4a_and_mp3():
    m4a_files = sorted(p.stem for p in SOUNDS_DIR.glob("*.m4a"))
    mp3_files = sorted(p.stem for p in SOUNDS_DIR.glob("*.mp3"))
    assert len(m4a_files) == 30
    assert len(mp3_files) == 30
    assert m4a_files == mp3_files
    for stem in m4a_files:
        assert (SOUNDS_DIR / f"{stem}.m4a").stat().st_size > 100_000
        assert (SOUNDS_DIR / f"{stem}.mp3").stat().st_size > 100_000


def test_app_html_manual_stop_fadeout_and_js_syntax_valid():
    html = APP_HTML.read_text(encoding="utf-8")
    assert "SOUND_ASSET_VER = '45823'" in html
    assert "MANUAL_STOP_FADE_MS = 2200" in html
    assert "function cancelManualStopFade(" in html
    assert "function stopNativeAudioWithOptionalFade(" in html
    assert "isFadeStep: true" in html
    assert "Süre biterken (son 30 sn) ve durdururken sesi yavaşça azaltır" in html
    assert "Gently lowers volume when stopping & in final 30s" in html
    assert "Senkt die Lautstärke beim Stoppen & in den letzten 30 Sek." in html

    # Verify inline <script> blocks pass node --check with 0 syntax errors
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
    inline_scripts = [s for s in scripts if s.strip()]
    assert len(inline_scripts) >= 1
    combined = "\n;\n".join(inline_scripts)
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(combined)
        tmp_path = tf.name
    try:
        res = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True)
        assert res.returncode == 0, f"app.html JS syntax error:\n{res.stderr}"
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_phase2_native_modules_have_local_disk_cache_gapless_and_fade_step_bridge():
    ios_src = IOS_MODULE.read_text(encoding="utf-8")
    assert "mishil_audio_cache" in ios_src
    assert "URLSession.shared.downloadTask" in ios_src
    assert "AVPlayerLooper" in ios_src
    assert "playGeneration" in ios_src

    android_src = ANDROID_SERVICE.read_text(encoding="utf-8")
    assert "mishil_audio_cache" in android_src
    assert "setNextMediaPlayer" in android_src
    assert "prepareNextGaplessPlayer" in android_src
    assert "playGeneration" in android_src
    assert "activeDownloadsByGen" in android_src
    assert "cancelDownloadsBefore" in android_src

    # Verify scheduleTimerWithRemainingMs delegates native timer fade solely to nativeAudioPlayer (no dual-engine conflict)
    html = APP_HTML.read_text(encoding="utf-8")
    m_sched = re.search(r"function scheduleTimerWithRemainingMs\([\s\S]*?if \(isNativeAudio\(\)\) \{([\s\S]*?)\n    \}", html)
    assert m_sched is not None
    assert "timerFadeInterval" not in m_sched.group(1)
    assert "AUDIO_TIMER" in m_sched.group(1)

    webview_src = WEBVIEW_TSX.read_text(encoding="utf-8")
    assert "nativeAudio.setVolume(Number(msg.value), Boolean(msg.isFadeStep))" in webview_src
