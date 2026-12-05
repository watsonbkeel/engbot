"""Local vision commands; hardware runs with distro Python, not the audio venv.

No hardware imports at module import time: a camera/serial failure must never
prevent wake-word recognition or English lessons from starting.
"""
from __future__ import annotations
import argparse
import base64
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

LOG = logging.getLogger("english-edge.vision")


def chinese_number(value):
    if value.isdigit():
        return int(value)
    digits = dict(zip("零一二三四五六七八九", range(10)))
    value = value.replace("两", "二").replace("〇", "零")
    total = current = 0
    for char in value:
        if char in digits:
            current = digits[char]
        elif char in ("十", "百"):
            total += (current or 1) * (10 if char == "十" else 100)
            current = 0
        else:
            raise ValueError("无法识别角度")
    return total + current


def parse_vision_command(text):
    text = re.sub(r"\s+", "", text)
    # Observed Vosk transcription of the spoken direction "向左".
    text = text.replace("向佐", "向左")
    camera = any(k in text for k in ("摄像头", "镜头", "云台"))
    capture = any(k in text for k in ("拍照", "照相", "拍一张", "拍张", "拍个照片", "拍照片"))
    photo = any(k in text for k in ("照片", "图片", "画面"))
    analyze = any(k in text for k in ("有什么", "看到什么", "分析", "识别", "告诉我", "看看"))
    number = r"[0-9零〇一二两三四五六七八九十百]+"
    move_pattern = re.compile(r"(?:向|往)?([左右上下])(?:转动|转|移动|移)?(" + number + r")(?:度)?")
    # A partially understood plan must never run only its valid prefix.
    # Reject signed/fractional/approximate angles before collecting any actions.
    direction_prefix = r"(?:向|往)?[左右上下](?:转动|转|移动|移)?"
    if re.search(direction_prefix + r"[-负约大概]", text):
        return None
    moves = []
    understood = []
    for match in move_pattern.finditer(text):
        suffix = text[match.end():]
        if re.match(r"多|余|左右|上下|[.．点]|到|至|[-~～]", suffix):
            return None
        prefix = text[match.start():match.start(2)]
        # 缺少单位时必须明确说方向或转动，且后面不能接普通数量名词。
        if not match.group().endswith("度"):
            if not re.search(r"向|往|转|移", prefix):
                continue
            if suffix and not re.match(r"[，,。；;、！!？?]|然后|再|接着|并|之后|向|往|拍|照相|回中|归位|复位|回正|告诉我|分析|识别|看看", suffix):
                return None
        value = match.group(2).replace("两", "二").replace("〇", "零")
        chinese_integer = r"(?:[一二三四五六七八九]|十[一二三四五六七八九]?|[二三四五六七八九]十[一二三四五六七八九]?|一十[一二三四五六七八九]?|[一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?|零)"
        if not value.isdigit() and not re.fullmatch(chinese_integer, value):
            return None
        angle = chinese_number(value)
        understood.append((match.start(), match.end()))
        moves.append((match.start(), {"action": "move", "direction":
            {"左": "left", "右": "right", "上": "up", "下": "down"}[match.group(1)],
            "angle": angle}))
    # 任一步方向指令没听懂，都拒绝整个计划，不能只执行听懂的前半句。
    for intent in re.finditer(r"(?:向|往)[左右上下]|[左右上下](?:转动|转|移动|移)", text):
        if not any(start <= intent.start() < end for start, end in understood):
            return None
    center = any(k in text for k in ("回中", "归位", "复位", "回正"))
    if not (camera or capture or (photo and analyze) or moves or center):
        return None

    events = list(moves)
    if center and camera:
        for match in re.finditer(r"回中|归位|复位|回正", text):
            events.append((match.start(), {"action": "move", "direction": "center", "angle": 0}))
    for match in re.finditer(r"拍照|照相|拍一张|拍张|拍个照片|拍照片", text):
        events.append((match.start(), {"action": "capture"}))
    if analyze and (capture or camera or photo):
        # Analysis follows the spoken analysis phrase, after preceding actions.
        positions = [text.find(k) for k in ("有什么", "看到什么", "分析", "识别", "告诉我", "看看") if k in text]
        events.append((min(positions) if positions else len(text), {"action": "analyze"}))
    events.sort(key=lambda item: item[0])
    steps = [event for _, event in events]
    if not steps:
        return None
    actions = [step["action"] for step in steps]
    first_move = next((step for step in steps if step["action"] == "move"), None)
    # Keep the historical shape for commands containing one move (including
    # the established move/capture/analyze compound form).
    if first_move and sum(step["action"] == "move" for step in steps) == 1:
        return {"direction": first_move["direction"], "angle": first_move["angle"], "actions": actions}
    result = {"direction": first_move["direction"] if first_move else None,
              "angle": first_move["angle"] if first_move else 0, "actions": actions}
    result["steps"] = steps
    return result


class Vision:
    def __init__(self, runner=None):
        self.runner = runner or subprocess.run
        self.x = self.y = 0
        self.latest = None
        self.lights_on = None
        self.web_calibrated = False
        self.last_error = None
        self.home_file = Path(os.environ.get("VISION_HOME_FILE", str(
            Path(os.environ.get("STATE_DIRECTORY", "/var/lib/english-class-edge")) / "vision-home.json")))

    @property
    def default_center(self):
        try:
            data = json.loads(self.home_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise RuntimeError("默认中位读取失败，请检查配置文件") from None
        if (not isinstance(data, dict) or set(data) != {"x", "y"}
                or type(data["x"]) is not int or type(data["y"]) is not int
                or not -180 <= data["x"] <= 180 or not -30 <= data["y"] <= 90):
            raise RuntimeError("默认中位配置无效，请检查安全范围")
        return data

    def save_default_center(self):
        if (type(self.x) is not int or type(self.y) is not int
                or not -180 <= self.x <= 180 or not -30 <= self.y <= 90):
            raise RuntimeError("当前位置超出云台安全范围")
        temporary = None
        try:
            # 同目录原子替换；落盘失败时保留旧中位，不发出硬件指令。
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.home_file.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"x": self.x, "y": self.y}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.home_file)
        except OSError:
            raise RuntimeError("默认中位保存失败，请检查状态目录权限") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _hardware(self, action, **kwargs):
        payload = json.dumps({"action": action, **kwargs})
        result = self.runner(
            [os.environ.get("VISION_PYTHON", "/usr/bin/python3"), str(Path(__file__).resolve()),
             "--hardware", payload], capture_output=True, text=True, timeout=25, check=False)
        if result.returncode:
            # Never forward arbitrary library output (possibly private data) to speech.
            LOG.error("视觉硬件失败 action=%s code=%s stderr=%s", action,
                      result.returncode, result.stderr[-500:])
            message = {"move": "云台控制失败", "lights": "照明灯控制失败",
                       "capture": "摄像头拍照失败"}.get(action, "视觉硬件控制失败")
            raise RuntimeError(message)

    def set_lights(self, on):
        self._hardware("lights", on=bool(on))
        self.lights_on = bool(on)
        LOG.info("视觉照明灯已%s", "打开" if on else "关闭")

    def capture(self):
        directory = Path(os.environ.get("VISION_IMAGE_DIR", "/home/chs/vision_images"))
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("capture_" + time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8] + ".jpg")
        self._hardware("capture", path=str(path))
        if not path.is_file() or path.stat().st_size < 100:
            raise RuntimeError("摄像头没有生成有效照片")
        self.latest = path
        LOG.info("视觉拍照完成 file=%s bytes=%d", path.name, path.stat().st_size)
        return path

    def analyze(self, path):
        # A repair session is not permission for an unbudgeted paid API test.
        if os.environ.get("VISION_ANALYSIS_ENABLED", "0") != "1":
            return "图像分析尚未启用，确认模型调用费用后即可测试。"
        import httpx
        key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not key:
            raise RuntimeError("图像分析密钥未配置")
        base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
        endpoint = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        started = time.monotonic()
        with httpx.Client(timeout=httpx.Timeout(65, connect=10), trust_env=False) as client:
            response = client.post(endpoint, headers={"Authorization": "Bearer " + key}, json={
                "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"),
                "thinking": {"type": "disabled"},
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "用简体中文说出图中主要物体和场景，最多两句、60字。不确定就说看不清，不要猜测。"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded, "detail": "low"}}
                ]}], "max_tokens": 180})
        if response.status_code >= 400:
            LOG.error("视觉分析失败 status=%d", response.status_code)
            raise RuntimeError("图像分析服务暂时不可用")
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("图像分析没有返回内容")
        LOG.info("视觉分析完成 elapsed=%.3fs", time.monotonic() - started)
        return content.strip()

    def execute(self, command, before_step=None):
        started = time.monotonic()
        results = []
        self.last_error = None
        try:
            steps = command.get("steps")
            if steps is None:
                steps = [{"action": action, "direction": command.get("direction"),
                          "angle": command.get("angle", 0)} for action in command["actions"]]
            # 同一计划只读取一次中位，避免其他进程保存时计划和执行不一致。
            needs_home = any(step.get("direction") == "center" for step in steps)
            home = self.default_center if needs_home else None
            if needs_home and home is None:
                raise RuntimeError("默认中位尚未设置或文件已丢失，已拒绝回中；请恢复已确认的中位配置")
            # Validate the complete movement plan before touching hardware.
            planned_x, planned_y = self.x, self.y
            for step in steps:
                if step["action"] != "move":
                    continue
                direction, angle = step.get("direction"), step.get("angle", 0)
                if direction == "center":
                    planned_x, planned_y = home["x"], home["y"]
                elif direction in ("left", "right"):
                    planned_x += angle * (-1 if direction == "left" else 1)
                else:
                    planned_y += angle * (1 if direction == "up" else -1)
                if not -180 <= planned_x <= 180 or not -30 <= planned_y <= 90:
                    raise RuntimeError("这个角度超出云台安全范围，请先让摄像头回中")
            for step in steps:
                if before_step is not None:
                    before_step()
                action = step["action"]
                if action == "move":
                    direction, angle = step.get("direction"), step.get("angle", 0)
                    if direction == "center":
                        x, y = home["x"], home["y"]
                    elif direction in ("left", "right"):
                        x, y = self.x + angle * (-1 if direction == "left" else 1), self.y
                    else:
                        x, y = self.x, self.y + angle * (1 if direction == "up" else -1)
                    try:
                        self._hardware("move", x=x, y=y)
                    except Exception:
                        # A timed-out UART child may have moved before failing.
                        self.web_calibrated = False
                        raise
                    self.x, self.y = x, y
                    LOG.info("视觉转动指令已写入 x=%s y=%s", x, y)
                    results.append("已发送云台回中指令" if direction == "center" else "已发送摄像头转动指令")
                elif action == "capture":
                    self.capture()
                    results.append("照片已保存")
                elif action == "lights":
                    self.set_lights(step["on"])
                    results.append("照明灯已打开" if step["on"] else "照明灯已关闭")
                elif action == "analyze":
                    if self.latest is None:
                        self.capture()
                        results.append("照片已保存")
                    results.append(self.analyze(self.latest))
        except Exception as exc:
            LOG.error("视觉任务失败 type=%s", type(exc).__name__)
            self.last_error = str(exc) if isinstance(exc, RuntimeError) else "视觉处理失败，请检查设备日志"
            results.append(self.last_error)
        finally:
            LOG.info("视觉任务结束 actions=%s elapsed=%.3fs", command["actions"], time.monotonic() - started)
        return "；".join(part.rstrip("。；") for part in results) + "。"


def hardware_main(payload):
    """Run only in a child with OS camera/UART libraries; one owner at a time."""
    import fcntl
    state = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/english-class-edge"))
    with (state / "vision-hardware.lock").open("a") as lock:
        # The lamp watchdog writer holds UART only briefly. Wait for that write,
        # but never queue indefinitely behind an unexpected hardware owner.
        deadline = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('视觉硬件忙，未发送本次指令') from None
                time.sleep(0.01)
        if payload["action"] == "move":
            import sys
            sys.path.insert(0, os.environ.get("VISION_BASE_DIR", "/opt/english-class/hardware/ugv_rpi"))
            from base_ctrl import BaseController
            base = BaseController(os.environ.get("VISION_SERIAL", "/dev/serial0"), 115200)
            try:
                base.ser.exclusive = True
                # Vendor worker has no task_done/error propagation. Write synchronously
                # through its public gimbal_ctrl serializer instead of losing queued data.
                base.send_command = lambda data: base.ser.write((json.dumps(data) + "\n").encode("utf-8"))
                base.gimbal_ctrl(payload["x"], payload["y"], 50, 0)
                base.ser.flush()
                time.sleep(0.8)
            finally:
                base.gimbal_dev_close()
        elif payload["action"] == "lights":
            # These vendor boards share the gimbal protocol but have different
            # LED protocols. Select explicitly; never probe by sending both.
            profile=state / 'vision-light-profile.json'
            try:
                protocol=json.loads(profile.read_text())['protocol'] if profile.exists() else 'ugv'
                if protocol not in ('ugv','pan_tilt','pan_tilt_v09','pan_tilt_a1a2_positive'):raise ValueError()
            except (OSError,ValueError,KeyError,TypeError):
                raise RuntimeError('灯光协议配置无效，未发送指令') from None
            value=255 if payload.get('on') else 0
            if protocol == 'pan_tilt_a1a2_positive':
                if __package__:
                    from . import vision_lights
                else:
                    import vision_lights
                # Only this explicitly verified standalone PT profile enables
                # signed A1/A2 output. New requests fence older keepalive owners.
                vision_lights.request(bool(payload.get('on')))
                try:
                    vision_lights.write_pwm(value)
                except Exception:
                    vision_lights.request(False)
                    raise
                return
            # Official PT v0.9 maps T132/IO5 to A1/A2 internally. Its UART
            # handler does not implement the legacy pt_rpi T41 command.
            command=({'T':41,'SA':value,'SB':0} if protocol=='pan_tilt'
                     else {'T':132,'IO4':0,'IO5':value})
            import sys
            sys.path.insert(0, os.environ.get("VISION_BASE_DIR", "/opt/english-class/hardware/ugv_rpi"))
            from base_ctrl import BaseController
            base = BaseController(os.environ.get("VISION_SERIAL", "/dev/serial0"), 115200)
            try:
                base.ser.exclusive = True
                # Firmware consumes newline-delimited JSON, not literal backslash-n.
                base.send_command = lambda data: base.ser.write((json.dumps(data) + "\n").encode("utf-8"))
                # Head light only; unrelated auxiliary/base channel stays off.
                base.send_command(command)
                base.ser.flush()
                time.sleep(0.2)
            finally:
                base.gimbal_dev_close()
        elif payload["action"] == "capture":
            from picamera2 import Picamera2
            camera = Picamera2()
            try:
                camera.configure(camera.create_still_configuration(main={"size": (1920, 1080)}))
                camera.start()
                time.sleep(1.0)
                camera.capture_file(payload["path"])
            finally:
                camera.close()
        else:
            raise ValueError("unsupported hardware action")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hardware", required=True)
    hardware_main(json.loads(parser.parse_args().hardware))
