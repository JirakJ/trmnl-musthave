"""BYOS server – protokol v1 pro fork firmware + kompatibilita se stock firmware."""

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

from musthave.devices import DeviceRegistry
from musthave.diff import decode_regions
from musthave.frames import BITMAP_BYTES, ROW_BYTES, FrameStore
from musthave.policy import PolicyConfig
from musthave.server import make_server

WHITE = b"\xff" * BITMAP_BYTES
MAC = "E0:72:A1:00:00:01"


def with_black_row(y: int) -> bytes:
    buf = bytearray(WHITE)
    buf[y * ROW_BYTES:(y + 1) * ROW_BYTES] = b"\x00" * ROW_BYTES
    return bytes(buf)


@pytest.fixture
def env(tmp_path):
    frames = FrameStore(tmp_path / "frames")
    devices = DeviceRegistry(tmp_path / "devices.json")
    fw_dir = tmp_path / "firmware"
    fw_dir.mkdir()
    clock = {"now": datetime(2026, 9, 16, 21, 0)}
    srv = make_server(frames, devices, PolicyConfig(power="battery", align_minutes=0), port=0, firmware_dir=fw_dir, clock=lambda: clock["now"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"base": f"http://127.0.0.1:{srv.server_port}", "frames": frames, "devices": devices, "fw": fw_dir, "clock": clock}
    srv.shutdown()


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, dict(r.headers), r.read()


def display(env, frame_id=None, voltage="3.9", fw="2.0.0"):
    headers = {"ID": MAC, "Access-Token": "musthave-local", "Battery-Voltage": voltage, "FW-Version": fw}
    if frame_id is not None:
        headers["X-Frame-Id"] = frame_id
    return json.loads(get(env["base"] + "/api/display", headers)[2])


def test_display_without_frames_is_none(env):
    d = display(env)
    assert d["status"] == 0 and d["action"] == "none" and d["refresh_rate"] == 60


def test_first_contact_gets_full_with_stock_compatible_fields(env):
    f1 = env["frames"].put(WHITE)
    d = display(env)
    assert d["action"] == "full" and d["frame_id"] == f1
    assert d["full_url"] == f"{env['base']}/frames/{f1}.png"
    assert d["image_url"] == d["full_url"] and d["filename"] == f1  # stock firmware
    assert d["sleep_mode"] == "deep" and d["full_mode"] == "full" and d["refresh_rate"] == 300
    assert d["update_firmware"] is False and d["reset_firmware"] is False


def test_partial_after_full_when_small_change(env):
    f1 = env["frames"].put(WHITE)
    display(env)                         # full f1
    assert display(env, frame_id=f1)["action"] == "none"
    f2 = env["frames"].put(with_black_row(100))
    d = display(env, frame_id=f1)
    assert d["action"] == "partial" and d["frame_id"] == f2
    assert d["regions_url"] == f"{env['base']}/frames/{f2}.regions?from={f1}"
    blob = get(d["regions_url"])[2]
    regions = decode_regions(blob)
    assert len(regions) == 1 and regions[0][0].y == 96 and regions[0][0].h == 8 and regions[0][0].w == 800
    assert env["devices"].get(MAC).partials_since_full == 1


def test_unknown_reported_frame_gets_full(env):
    env["frames"].put(WHITE)
    d = display(env, frame_id="musthave-unknown")
    assert d["action"] == "full"


def test_regions_unknown_from_is_404(env):
    f1 = env["frames"].put(WHITE)
    with pytest.raises(urllib.error.HTTPError) as err:
        get(f"{env['base']}/frames/{f1}.regions?from=musthave-nope")
    assert err.value.code == 404


def test_frame_png_and_legacy_screens_alias(env):
    f1 = env["frames"].put(WHITE)
    status, headers, body = get(f"{env['base']}/frames/{f1}.png")
    assert status == 200 and headers["Content-Type"] == "image/png" and body[:8] == b"\x89PNG\r\n\x1a\n"
    status, _, body2 = get(f"{env['base']}/screens/anything.png")
    assert status == 200 and body2 == body


def test_ota_offered_when_version_differs(env):
    env["frames"].put(WHITE)
    (env["fw"] / "latest.bin").write_bytes(b"\xe9binary")
    (env["fw"] / "firmware_version.txt").write_text("2.0.1\n")
    d = display(env, fw="2.0.0")
    assert d["update_firmware"] is True and d["firmware_url"] == f"{env['base']}/firmware/latest.bin"
    assert get(env["base"] + "/firmware/latest.bin")[2] == b"\xe9binary"
    assert display(env, fw="2.0.1")["update_firmware"] is False


def test_usb_voltage_switches_to_light_sleep(tmp_path):
    frames = FrameStore(tmp_path / "frames")
    frames.put(WHITE)
    srv = make_server(frames, DeviceRegistry(tmp_path / "d.json"), PolicyConfig(align_minutes=0), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        d = json.loads(get(f"http://127.0.0.1:{srv.server_port}/api/display", {"ID": MAC, "Battery-Voltage": "4.2"})[2])
        assert d["sleep_mode"] == "light" and d["refresh_rate"] == 60 and d["full_mode"] == "fast"
    finally:
        srv.shutdown()


def test_setup_and_log_still_work(env):
    d = json.loads(get(env["base"] + "/api/setup", {"ID": MAC})[2])
    assert d["status"] == 200 and d["api_key"] and d["friendly_id"]
    req = urllib.request.Request(env["base"] + "/api/log", data=b'{"log":1}', method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.status == 200


def test_unknown_path_is_404(env):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(env["base"] + "/nope")
    assert err.value.code == 404


def test_ota_wait_mode_polls_fast_and_offers_update(env, tmp_path):
    """OTA režim: server drží zařízení v krátkém pollingu bez kreslení, dokud nepřijde nová verze."""
    env["frames"].put(WHITE)
    (env["fw"] / "ota_wait").write_text("", encoding="utf-8")   # přepínač = soubor deploy/firmware/ota_wait
    d = display(env, fw="2.0.4")
    assert d["ota_wait"] is True and d["action"] == "none" and d["refresh_rate"] == 20
    assert d["update_firmware"] is False                         # verze na serveru ještě není novější
    (env["fw"] / "latest.bin").write_bytes(b"\xe9new")
    (env["fw"] / "firmware_version.txt").write_text("2.0.5\n")
    d = display(env, fw="2.0.4")
    assert d["ota_wait"] is True and d["update_firmware"] is True
    d = display(env, fw="2.0.5")                                 # zařízení už hlásí novou verzi → režim se sám vypne
    assert d["ota_wait"] is False and not (env["fw"] / "ota_wait").exists()


def test_requests_without_access_token_are_not_registered(env):
    env["frames"].put(WHITE)
    get(env["base"] + "/api/display", {"ID": "FA:KE:00:00:00:01", "FW-Version": "9.9.9"})
    assert env["devices"].get("FA:KE:00:00:00:01").fw_version is None


def test_only_requests_with_the_issued_api_key_update_the_registry(env):
    from musthave.server import API_KEY

    env["frames"].put(WHITE)
    get(env["base"] + "/api/display", {"ID": "FA:KE:00:00:00:02", "Access-Token": "wrong", "FW-Version": "9.9.9"})
    assert env["devices"].get("FA:KE:00:00:00:02").fw_version is None
    get(env["base"] + "/api/display", {"ID": "FA:KE:00:00:00:03", "Access-Token": API_KEY, "FW-Version": "9.9.9"})
    assert env["devices"].get("FA:KE:00:00:00:03").fw_version == "9.9.9"
    get(env["base"] + "/api/display", {"Access-Token": API_KEY, "FW-Version": "9.9.9"})  # bez ID → neregistrovat
    assert all(not mac.startswith("127.") for mac in env["devices"]._data)


def test_implausible_voltage_falls_back_to_last_plausible_reading(tmp_path, caplog):
    """Zařízení po OTA hlásí 2.05 V (poloviční ADC); server použije poslední věrohodné napětí a varuje."""
    import logging

    frames = FrameStore(tmp_path / "frames")
    frames.put(WHITE)
    devices = DeviceRegistry(tmp_path / "d.json")
    srv = make_server(frames, devices, PolicyConfig(align_minutes=0), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        hdr = {"ID": MAC, "Access-Token": "musthave-local", "FW-Version": "2.0.6"}
        d = json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "4.75"})[2])
        assert d["sleep_mode"] == "light" and devices.get(MAC).voltage == 4.75
        with caplog.at_level(logging.WARNING, logger="musthave.server"):
            d = json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "2.05"})[2])
            d2 = json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "2.06"})[2])
        assert d["sleep_mode"] == "deep" and d2["sleep_mode"] == "deep"   # nevěrohodné → bezpečný režim baterie
        assert devices.get(MAC).voltage == 4.75                 # implausibilní hodnota se neukládá
        assert caplog.text.count("implausible") == 1 and "2.05" in caplog.text  # varování jen při přechodu
        d = json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "3.9"})[2])
        assert d["sleep_mode"] == "deep" and devices.get(MAC).voltage == 3.9
    finally:
        srv.shutdown()


def test_display_pins_the_served_frame(env):
    """Cílový snímek z odpovědi je připnutý hned, ne až po dalším dotazu zařízení."""
    fid = env["frames"].put(WHITE)
    d = display(env)
    assert d["action"] == "full" and d["frame_id"] == fid
    st = env["devices"].get(MAC)
    assert st.target_frame_id == fid and st.frame_id is None
    assert env["devices"].frame_ids(now=env["clock"]["now"].timestamp()) == {fid}


def test_implausible_voltage_without_history_means_battery(tmp_path):
    frames = FrameStore(tmp_path / "frames")
    frames.put(WHITE)
    srv = make_server(frames, DeviceRegistry(tmp_path / "d.json"), PolicyConfig(align_minutes=0), port=0)  # power auto
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        hdr = {"ID": MAC, "Access-Token": "musthave-local", "FW-Version": "2.0.6"}
        assert json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "2.05"})[2])["sleep_mode"] == "deep"
        assert json.loads(get(f"{base}/api/display", {**hdr, "Battery-Voltage": "4.75"})[2])["sleep_mode"] == "light"  # pozitivní kontrola
    finally:
        srv.shutdown()


def test_ota_wait_does_not_count_phantom_refreshes(env):
    """Čekací dotazy (každých 20 s) nesmí zvyšovat partials_since_full ani posouvat last_full_at."""
    env["frames"].put(WHITE)
    (env["fw"] / "firmware_version.txt").write_text("9.9.9", encoding="utf-8")
    (env["fw"] / "ota_wait").write_text("", encoding="utf-8")
    for _ in range(3):
        d = display(env, fw="2.0.6")
        assert d["ota_wait"] is True and d["action"] == "none" and d["refresh_rate"] == 20
    st = env["devices"].get(MAC)
    assert st.partials_since_full == 0 and st.last_full_at is None and st.target_frame_id is None


def test_device_log_is_kept_whole_one_line_per_entry(env, caplog):
    """The device's stored log is the only record of an outage; it used to be cut at 500 characters."""
    entries = [{"id": i, "message": "HTTP GET failed " + "x" * 400, "wake_reason": "timer", "battery_voltage": 3.33} for i in range(3)]
    body = json.dumps({"logs": entries}).encode()
    req = urllib.request.Request(env["base"] + "/api/log", data=body, method="POST", headers={"Content-Type": "application/json", "ID": MAC})
    with caplog.at_level("WARNING", logger="musthave.server"):
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200
    logged = [rec.getMessage() for rec in caplog.records if "device log" in rec.getMessage()]
    assert len(logged) == 3
    for entry, line in zip(entries, logged):
        assert MAC in line
        assert json.loads(line.split("): ", 1)[1]) == entry


def test_device_log_that_is_not_the_expected_shape_is_logged_whole():
    from musthave.server import device_log_entries

    long = b"not json " + b"y" * 2000
    assert device_log_entries(long) == [long.decode()]
    assert device_log_entries(b'{"log":1}') == ['{"log":1}']
    assert device_log_entries(b'{"logs":[]}') == ['{"logs":[]}']
    assert device_log_entries(b"\xff\xfe") == ["\ufffd\ufffd"]
    nested = b"[" * 100_000
    assert device_log_entries(nested) == [nested.decode()]
