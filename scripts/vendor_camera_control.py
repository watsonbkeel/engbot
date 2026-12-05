"""Pi-only maintenance: inspect, or explicitly disable legacy camera web apps.

Default is read-only. --disable comments only the two legacy app.py reboot
entries and terminates only matching Python processes; Jupyter is untouched.
--capture-test performs one authenticated camera capture, no analysis or move.
--light-test sends off then on and leaves the head light on for visual confirmation.
--profile-camera measures one additional local capture, retaining normal exposure and resolution.
"""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import time
import urllib.request

APPS = ("/home/chs/ugv_rpi/app.py", "/home/chs/pt_rpi/app.py")


def legacy_entry(line):
    text = line.strip()
    return text.startswith("@reboot ") and any(
        name in text.split() for name in (
            "~/ugv_rpi/app.py", "~/pt_rpi/app.py", *APPS))


def matching_processes():
    matches = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / "cmdline").read_bytes().split(b"\0")
            if any(path.encode() in args for path in APPS):
                matches.append(int(entry.name))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disable", action="store_true")
    parser.add_argument("--capture-test", action="store_true")
    parser.add_argument("--light-test", action="store_true", help="Send head-light off then on; leave on for visual confirmation")
    parser.add_argument("--profile-camera", action="store_true", help="One local capture with stage timings using distro Python")
    args = parser.parse_args()
    if args.profile_camera:
        import fcntl
        from datetime import datetime
        with Path("/var/lib/english-class-edge/vision-hardware.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            marks = [time.perf_counter()]
            from picamera2 import Picamera2
            marks.append(time.perf_counter())
            camera = Picamera2()
            try:
                camera.configure(camera.create_still_configuration(main={"size": (1920, 1080)}))
                marks.append(time.perf_counter())
                camera.start()
                marks.append(time.perf_counter())
                time.sleep(1.0)
                marks.append(time.perf_counter())
                photo = Path("/home/chs/vision_images") / ("profile_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".jpg")
                camera.capture_file(str(photo))
                marks.append(time.perf_counter())
            finally:
                camera.close()
            marks.append(time.perf_counter())
        phases = ("imports", "configure", "start", "settle", "jpeg", "close")
        print("camera_profile_seconds=", json.dumps({name: round(marks[i + 1] - marks[i], 3)
              for i, name in enumerate(phases)}))
        print("camera_total_seconds=", round(marks[-1] - marks[0], 3), "photo_bytes=", photo.stat().st_size)
        return
    current = subprocess.check_output(["crontab", "-l"], text=True)
    entries = [line for line in current.splitlines() if legacy_entry(line)]
    print("enabled_legacy_reboot_entries=", len(entries))
    print("legacy_pids=", matching_processes())
    if args.disable:
        stamp = subprocess.check_output(["date", "+%Y%m%d-%H%M%S"], text=True).strip()
        backup = Path("/opt/english-class/.backups") / ("disable-vendor-camera-" + stamp)
        backup.mkdir(mode=0o700)
        original = backup / "crontab.before"
        original.write_text(current)
        original.chmod(0o600)
        assert original.read_text() == current
        print("verified_backup=", original)
        updated = "\n".join(
            "# Disabled for Visibot camera ownership: " + line if legacy_entry(line) else line
            for line in current.splitlines()) + "\n"
        subprocess.run(["crontab", "-"], input=updated, text=True, check=True)
        assert subprocess.check_output(["crontab", "-l"], text=True) == updated
        for pid in matching_processes():
            try:
                fd = os.pidfd_open(pid)
                try:
                    os.kill(pid, signal.SIGTERM)
                    poll = select.poll()
                    poll.register(fd, select.POLLIN)
                    if not poll.poll(8000):
                        raise RuntimeError(f"Legacy PID {pid} did not stop; no forced kill attempted")
                finally:
                    os.close(fd)
                print("stopped_pid=", pid)
            except ProcessLookupError:
                pass
        assert not matching_processes()
        print("legacy_autostart_disabled=True; jupyter_unchanged=True")
    subprocess.run(["fuser", "-v", "/dev/video0", "/dev/media0", "/dev/serial0"], check=False)
    env = dict(line.split("=", 1) for line in Path("/opt/english-class/.env").read_text().splitlines()
               if line and not line.startswith("#") and "=" in line)
    token = env["VISION_WEB_TOKEN"].strip()
    base = "http://100.73.202.93:8765"

    def request(path, method="GET", data=None):
        req = urllib.request.Request(base + path, method=method, data=data,
                                     headers={"Authorization": "Bearer " + token,
                                              "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=40)

    print("status=", request("/api/status").read().decode())
    if args.light_test:
        for on in (False, True):
            started = time.perf_counter()
            with request("/api/lights", "POST", json.dumps({"on": on}).encode()) as response:
                print("light_command=", response.read().decode(), "seconds=", round(time.perf_counter() - started, 3))
        print("head_light_left_on=True; physical_effect_requires_visual_confirmation=True")
    if args.capture_test:
        started = time.perf_counter()
        response = request("/api/capture", "POST")
        capture = json.loads(response.read())
        print("capture=", capture, "capture_api_seconds=", round(time.perf_counter() - started, 3))
        started = time.perf_counter()
        image = request("/api/photos/" + capture["name"])
        content = image.read()
        print("local_photo_download_seconds=", round(time.perf_counter() - started, 3))
        assert image.status == 200 and content.startswith(b"\xff\xd8") and content.endswith(b"\xff\xd9")
        print("photo_http=", image.status, "photo_bytes=", len(content), "jpeg_complete=True")
        unauthorized = urllib.request.Request(base + "/api/photos/" + capture["name"])
        try:
            urllib.request.urlopen(unauthorized, timeout=8)
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
            print("unauthorized_photo_http=", exc.code)
        else:
            raise RuntimeError("Photo unexpectedly accessible without authentication")


if __name__ == "__main__":
    main()
