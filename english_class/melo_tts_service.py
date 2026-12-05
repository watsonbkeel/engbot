"""Private, bounded Melo Chinese gateway with explicit Piper English routing.

The existing public service requests /audio/speech and decodes the response by
content, even though it asks for mp3. This private gateway returns PCM WAV.
No utterances or credentials are logged or cached on disk.
"""
from __future__ import annotations

import array
import hmac
import io
import ipaddress
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import re
import signal
import socket
import sys
import threading
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_CJK = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff]')
_MAX_BODY = 16384
_MAX_TEXT = 600
_MAX_AUDIO = 20 * 1024 * 1024


def _worker(connection, model_dir, threads):
    try:
        import sherpa_onnx
        model = Path(model_dir)
        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(model / 'model.onnx'), lexicon=str(model / 'lexicon.txt'),
            tokens=str(model / 'tokens.txt'), dict_dir=str(model / 'dict'))
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(vits=vits, num_threads=threads, provider='cpu'),
            rule_fsts=','.join(str(model / n) for n in ('phone.fst', 'date.fst', 'number.fst', 'new_heteronym.fst')),
            max_num_sentences=1)
        if not cfg.validate():
            raise RuntimeError('invalid configuration')
        engine = sherpa_onnx.OfflineTts(cfg)
        connection.send(('ready', None))
        while True:
            text, speed = connection.recv()
            audio = engine.generate(text, sid=0, speed=speed)
            if not len(audio.samples) or not 8000 <= audio.sample_rate <= 96000:
                raise RuntimeError('empty or invalid audio')
            pcm = array.array('h', (max(-32768, min(32767, int(s * 32767))) for s in audio.samples))
            if sys.byteorder != 'little':
                pcm.byteswap()
            result = io.BytesIO()
            with wave.open(result, 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(audio.sample_rate)
                wav.writeframes(pcm.tobytes())
            data = result.getvalue()
            if len(data) > _MAX_AUDIO:
                raise RuntimeError('audio too large')
            connection.send(('ok', data))
    except (EOFError, BrokenPipeError):
        return
    except BaseException:
        # Error messages can contain utterances or library internals.
        try:
            connection.send(('error', None))
        except (OSError, EOFError):
            pass
    finally:
        connection.close()


class SynthWorker:
    """Single persistent model process; kill a hung child before releasing slot."""
    def __init__(self, model_dir, threads=4, timeout=22, startup_timeout=30):
        self.model_dir = model_dir
        self.threads = threads
        self.timeout = timeout
        self.startup_timeout = startup_timeout
        self.process = self.connection = None
        self._start()

    def _start(self, timeout=None):
        ctx = mp.get_context('spawn')
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=_worker, args=(child, self.model_dir, self.threads), daemon=True)
        proc.start()
        child.close()
        self.connection, self.process = parent, proc
        try:
            if not parent.poll(self.startup_timeout if timeout is None else timeout) or parent.recv()[0] != 'ready':
                raise RuntimeError('model unavailable')
        except (EOFError, OSError):
            self.close()
            raise RuntimeError('model unavailable') from None
        except Exception:
            self.close()
            raise

    def synthesize(self, text, speed):
        try:
            if self.process is None or not self.process.is_alive():
                self.close()
                # Keep queue + restart + synthesis within the public 40s deadline.
                self._start(timeout=6)
            self.connection.send((text, speed))
            if not self.connection.poll(self.timeout):
                raise TimeoutError('model timeout')
            status, data = self.connection.recv()
            if status != 'ok':
                raise RuntimeError('model failed')
            return data
        except (EOFError, OSError, RuntimeError, TimeoutError):
            self.close()
            raise RuntimeError('model unavailable') from None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=2)
                if self.process.is_alive():
                    self.process.kill()
            self.process.join(timeout=2)
            self.process = None

    def ready(self):
        process = self.process
        return process is not None and process.is_alive()


class PiperEnglish:
    """Fixed routing, not failure fallback; do not accept a URL from requests."""
    def __init__(self, url):
        self.url = url.rstrip('/') + '/audio/speech'

    def __call__(self, text, speed):
        body = json.dumps({'input': text, 'voice': 'en', 'speed': speed}).encode('utf-8')
        request = urllib.request.Request(self.url, data=body, headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=25) as response:
                data = response.read(_MAX_AUDIO + 1)
            if len(data) > _MAX_AUDIO or not data.startswith(b'RIFF'):
                raise RuntimeError('invalid upstream audio')
            return data
        except (OSError, urllib.error.URLError, ValueError):
            raise RuntimeError('English TTS unavailable') from None


class MeloServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, engine, token, *, english_synth,
                 max_connections=4, queue_wait=5):
        super().__init__(address, handler)
        self.engine, self.token, self.english_synth = engine, token, english_synth
        self.queue_wait = queue_wait
        self.model_lock = threading.Lock()
        self.connections = threading.BoundedSemaphore(max_connections)

    def get_request(self):
        request, addr = super().get_request()
        request.settimeout(8)
        return request, addr

    def handle_error(self, request, client_address):
        pass  # Do not print tracebacks which could contain request data.

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass  # No request URL, text, tokens, or peer identity in logs.

    def _send(self, status, body=b'', content_type='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass

    def do_GET(self):
        if self.path == '/health':
            if getattr(self.server.engine, 'ready', lambda: True)():
                self._send(200, b'{"status":"ok"}')
            else:
                self._send(503, b'{"status":"unavailable"}')
        else:
            self._send(404)

    def do_POST(self):
        if self.path not in ('/audio/speech', '/v1/audio/speech'):
            self._send(404)
            return
        supplied = self.headers.get('Authorization', '')
        if not hmac.compare_digest(supplied.encode('utf-8'), ('Bearer ' + self.server.token).encode('utf-8')):
            self.close_connection = True
            self._send(401)
            return
        try:
            length = int(self.headers.get('Content-Length', ''))
            if not 0 < length <= _MAX_BODY or self.headers.get('Transfer-Encoding'):
                raise ValueError('bad length')
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError('bad payload')
            text = payload.get('input')
            speed = payload.get('speed', 1.0)
            if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT:
                raise ValueError('bad input')
            if isinstance(speed, bool) or not isinstance(speed, (float, int)) or not math.isfinite(speed) or not 0.5 <= speed <= 1.5:
                raise ValueError('bad speed')
        except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError, socket.timeout):
            self.close_connection = True
            self._send(400)
            return
        try:
            if _CJK.search(text):
                if not self.server.model_lock.acquire(timeout=self.server.queue_wait):
                    self._send(503)
                    return
                try:
                    result = self.server.engine.synthesize(text, speed)
                finally:
                    self.server.model_lock.release()
            else:
                result = self.server.english_synth(text, speed)
        except Exception:
            self._send(503)
            return
        self._send(200, result, 'audio/wav')


def main():
    token = os.environ.get('MELO_TTS_TOKEN', '')
    bind = os.environ.get('MELO_TTS_BIND', '')
    if not token or not valid_bind(bind):
        raise SystemExit('MELO_TTS_TOKEN and a restricted MELO_TTS_BIND are required')
    worker = SynthWorker(os.environ['MELO_TTS_MODEL_DIR'], threads=int(os.environ.get('MELO_TTS_THREADS', '4')))
    server = MeloServer((bind, int(os.environ.get('MELO_TTS_PORT', '8101'))), Handler,
                        worker, token, english_synth=PiperEnglish(os.environ['PIPER_TTS_BASE_URL']))
    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        worker.close()


def valid_bind(value):
    """Only bind loopback or a Tailscale IPv4; no public/LAN listeners."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return isinstance(ip, ipaddress.IPv4Address) and (ip.is_loopback or ip in ipaddress.ip_network('100.64.0.0/10'))


if __name__ == '__main__':
    main()
