"""Process-owned speech connections; credentials stay on each request."""
from contextlib import contextmanager
from threading import RLock

import httpx


class SpeechHTTP:
    def __init__(self, transport=None):
        self.transport=transport
        self._lock=RLock();self._client=None;self._active=0;self._closed=False

    @contextmanager
    def connection(self):
        with self._lock:
            if self._closed:raise RuntimeError('视觉语音连接已关闭')
            if self._client is None:
                options={'transport':self.transport} if self.transport is not None else {}
                self._client=httpx.Client(timeout=httpx.Timeout(25,connect=5),trust_env=False,
                    follow_redirects=False,**options,
                    limits=httpx.Limits(max_connections=4,max_keepalive_connections=4,keepalive_expiry=120))
            client=self._client;self._active+=1
        try:yield client
        finally:
            closing=None
            with self._lock:
                self._active-=1
                if self._closed and self._active==0:closing=self._client;self._client=None
            if closing is not None:closing.close()

    def post(self,*args,**kwargs):
        with self.connection() as client:return client.post(*args,**kwargs)

    def close(self):
        closing=None
        with self._lock:
            self._closed=True
            if self._active==0:closing=self._client;self._client=None
        # A slow request retains its own connection until it exits. Closing the
        # owner prevents new work without serializing stop behind an upload.
        if closing is not None:closing.close()
