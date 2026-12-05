"""Contract tests for the isolated Melo gateway; never load a production model."""
import http.client
import json
import threading
import time
import unittest
from unittest.mock import Mock

from english_class.melo_tts_service import MeloServer, Handler, SynthWorker, valid_bind


class StubEngine:
    def __init__(self):
        self.calls = []
        self.gate = None

    def synthesize(self, text, speed):
        self.calls.append((text, speed))
        if self.gate:
            self.gate.wait(2)
        return b'RIFF-test-wave'


class MeloGatewayTest(unittest.TestCase):
    def setUp(self):
        self.engine = StubEngine()
        self.english = Mock(return_value=b'RIFF-piper-wave')
        self.server = MeloServer(('127.0.0.1', 0), Handler, self.engine,
                                 'a-test-only-token', max_connections=2,
                                 queue_wait=0.08, english_synth=self.english)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, body, token='a-test-only-token', path='/audio/speech'):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        conn.request('POST', path, body=json.dumps(body).encode(), headers={
            'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        result = response.status, response.getheader('Content-Type'), response.read()
        conn.close()
        return result

    def test_http_contract_passes_text_and_speed_for_zh_and_english(self):
        for text in ('摄像头向左转三十度。', '你好 hello。'):
            status, content_type, body = self.request({
                'model': 'piper', 'voice': 'alloy', 'input': text,
                'response_format': 'mp3', 'speed': 0.85})
            self.assertEqual((status, content_type, body), (200, 'audio/wav', b'RIFF-test-wave'))
            self.assertEqual(self.engine.calls[-1], (text, 0.85))
        status, content_type, body = self.request({'input': 'Hello, how are you?', 'speed': 0.85})
        self.assertEqual((status, content_type, body), (200, 'audio/wav', b'RIFF-piper-wave'))
        self.english.assert_called_once_with('Hello, how are you?', 0.85)

    def test_english_failure_is_not_redirected_to_melo(self):
        self.english.side_effect = RuntimeError('upstream failed')
        self.assertEqual(self.request({'input': 'Hello.'})[0], 503)
        self.assertEqual(self.engine.calls, [])

    def test_non_ascii_bearer_is_rejected(self):
        self.assertEqual(self.request({'input': '你好'}, token='caf\u00e9')[0], 401)

    def test_response_closes_connection_to_release_capacity(self):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        conn.request('POST', '/audio/speech', body=b'{"input":"hi"}', headers={
            'Authorization': 'Bearer a-test-only-token', 'Content-Type': 'application/json'})
        response = conn.getresponse()
        self.assertEqual(response.getheader('Connection'), 'close')
        response.read()
        self.assertEqual(self.request({'input': '你好'})[0], 200)
        conn.close()

    def test_bind_is_only_loopback_or_tailscale(self):
        for bind in ('127.0.0.1', '100.74.3.56'):
            self.assertTrue(valid_bind(bind))
        for bind in ('', '0.0.0.0', '192.168.1.5', '8.8.8.8', '::', 'example.com'):
            self.assertFalse(valid_bind(bind))

    def test_health_reflects_worker(self):
        self.engine.ready = lambda: False
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        conn.request('GET', '/health')
        response = conn.getresponse()
        self.assertEqual(response.status, 503)
        response.read()
        conn.close()

    def test_hung_worker_is_killed_before_returning_error(self):
        worker = SynthWorker.__new__(SynthWorker)
        worker.process = Mock()
        worker.process.is_alive.side_effect = [True, True, False]
        process = worker.process
        worker.connection = Mock()
        worker.connection.poll.return_value = False
        worker.timeout = 0.01
        with self.assertRaises(RuntimeError):
            worker.synthesize('测试', 1.0)
        process.terminate.assert_called_once()
        process.join.assert_called()
        self.assertIsNone(worker.process)

    def test_auth_and_invalid_inputs_do_not_call_synthesizer(self):
        self.assertEqual(self.request({'input': '你好'}, token='wrong')[0], 401)
        for body in ({}, {'input': ''}, {'input': 'a' * 601}, {'input': 9},
                     {'input': 'hello', 'speed': 0}, {'input': 'hello', 'speed': True},
                     {'input': 'hello', 'speed': 'nan'}):
            self.assertEqual(self.request(body)[0], 400, body)
        self.assertEqual(self.engine.calls, [])

    def test_busy_rejection_never_runs_a_second_synthesis(self):
        self.engine.gate = threading.Event()
        thread = threading.Thread(target=self.request, args=({'input': '第一个'},))
        thread.start()
        deadline = time.monotonic() + 1
        while not self.engine.calls and time.monotonic() < deadline:
            time.sleep(0.005)
        try:
            self.assertEqual(self.request({'input': '第二个'})[0], 503)
            self.assertEqual(len(self.engine.calls), 1)
        finally:
            self.engine.gate.set()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
