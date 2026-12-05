"""Bounded process-local counters; no transcripts, credentials or image data."""
from collections import Counter, deque
import json
import logging
import math
import os
from threading import Lock
import time
import uuid


class Metrics:
    def __init__(self,component,*,sample_limit=128):
        self.component=component;self.run_id=uuid.uuid4().hex
        self.started=time.monotonic();self.last_report=self.started
        self.limit=sample_limit;self.counts=Counter();self.totals=Counter();self.samples={};self.lock=Lock()

    def add(self,name,count=1):
        with self.lock:self.counts[name]+=count

    def observe(self,name,value):
        with self.lock:
            self.totals[name]+=1
            self.samples.setdefault(name,deque(maxlen=self.limit)).append(round(float(value),3))

    def snapshot(self):
        with self.lock:
            values={}
            for key,items in self.samples.items():
                ordered=sorted(items);n=len(ordered)
                values[key]={'total':self.totals[key],'window_count':n,
                    'p50':ordered[(n-1)//2],'p95':ordered[min(n-1,math.ceil(.95*n)-1)],'max':ordered[-1]}
            return {'component':self.component,'run_id':self.run_id,'pid':os.getpid(),
                    'uptime_s':round(time.monotonic()-self.started,3),'counts':dict(self.counts),'samples':values}

    def due_snapshot(self,*,force=False):
        with self.lock:
            now=time.monotonic()
            if not force and now-self.last_report<60:return
            self.last_report=now
        return self.snapshot()

    def report(self,*,force=False):
        value=self.due_snapshot(force=force)
        if value is not None:
            logging.getLogger('visibot-metrics').info('metrics %s',json.dumps(value,separators=(',',':')))


def configure_logging():
    """Visual API has no root INFO handler; configure only aggregate metrics."""
    logger=logging.getLogger('visibot-metrics')
    if not logger.handlers:
        handler=logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate=False
