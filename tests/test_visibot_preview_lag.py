"""Slow consumers must skip preview frames, never queue video minutes behind."""
import asyncio
import json
import pytest
from pi.vision_live import pack_preview, unpack_preview


@pytest.mark.asyncio
async def test_slow_web_preview_has_one_inflight_and_one_latest_slot():
    from english_class.vision_relay import LivePreviewRelay
    class Socket:
        def __init__(self):self.frames=[];self.text=[]
        async def send_bytes(self,data):self.frames.append(unpack_preview(data)[0])
        async def send_text(self,data):self.text.append(json.loads(data))
    socket=Socket();relay=LivePreviewRelay(socket,acknowledged=True)
    sender=asyncio.create_task(relay.send())
    try:
        relay.push(pack_preview(b'\xff\xd8jpeg',1,123))
        await asyncio.sleep(.01)
        for seq in range(2,1002):relay.push(pack_preview(b'\xff\xd8jpeg',seq,123))
        relay.push(json.dumps({'type':'status','payload':{'camera_active':True}}))
        await asyncio.sleep(.01)
        assert socket.frames==[1], 'transport write completion is not browser consumption'
        assert socket.text[-1]['type']=='status', 'control/status cannot wait for video ack'
        relay.ack(999)
        await asyncio.sleep(.01)
        assert socket.frames==[1], 'only matching ack releases the credit'
        relay.ack(1)
        await asyncio.sleep(.01)
        assert socket.frames==[1,1001], 'skip intermediate stale images'
        relay.ack(True)
        assert relay.inflight==1001
    finally:
        sender.cancel();await asyncio.gather(sender,return_exceptions=True)


@pytest.mark.asyncio
async def test_relay_discards_stale_pending_image_and_rejects_unbounded_state():
    from english_class.vision_relay import LivePreviewRelay
    class Socket:
        async def send_bytes(self,data):pytest.fail('expired image must not be forwarded')
        async def send_text(self,data):pass
    clock=[0.];relay=LivePreviewRelay(Socket(),acknowledged=True,clock=lambda:clock[0])
    relay.push(pack_preview(b'\xff\xd8jpeg',1,123));clock[0]=2.
    task=asyncio.create_task(relay.send())
    await asyncio.sleep(.01);task.cancel();await asyncio.gather(task,return_exceptions=True)
    assert relay.latest is None
    with pytest.raises(ValueError):relay.push('x'*2_000_001)


@pytest.mark.asyncio
async def test_preview_ack_timeout_closes_only_connection_and_does_not_renew_control():
    from english_class.vision_relay import LivePreviewRelay
    class Socket:
        closed=None
        async def send_bytes(self,data):pass
        async def send_text(self,data):pass
        async def close(self,code):self.closed=code
    clock=[0.];socket=Socket();relay=LivePreviewRelay(socket,acknowledged=True,clock=lambda:clock[0])
    relay.push(pack_preview(b'\xff\xd8jpeg',1,123));sender=asyncio.create_task(relay.send())
    await asyncio.sleep(.01);assert relay.inflight==1
    clock[0]=11.;relay.changed.set();await asyncio.wait_for(sender,1)
    assert socket.closed==4504
