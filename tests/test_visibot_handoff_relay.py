import json
import pytest
from tests.test_visibot_public import relay,PARENT

BODY={'request_id':'handoff-public-001','old_task_id':'a'*32,'expected_generation':2,
      'new_goal':{'request_id':'handoff-goal-001','description':'找润肤露','target_kind':'other','quantity':'all','framing_version':2,'execution_mode':'scan_then_align'}}
URL='/api/vision/devices/camera-a/task-handoffs'

def test_handoff_relay_scopes_identity_and_forwards_once(relay):
    client,seen=relay
    assert client.post(URL+'?student_id=s001',json=BODY).status_code==401
    assert client.post(URL+'?student_id=s001',json=BODY,headers={'Authorization':'Bearer Brain_A_very_long_token'}).status_code==403
    assert client.post(URL+'?student_id=s002',json=BODY,headers=PARENT).status_code==403
    assert not seen
    h={**PARENT,'X-Vision-Client':'wx-test-handoff'}
    assert client.post(URL+'?student_id=s001',json=BODY,headers=h).status_code==200
    assert len(seen)==1 and seen[0].url.path=='/api/task-handoffs'
    assert seen[0].headers['X-Vision-Client']=='wx-test-handoff'
    forwarded=json.loads(seen[0].content)
    assert forwarded['new_goal']['request_id']=='handoff-goal-001'
    assert forwarded['expected_generation']==2
    assert client.get(URL+'/handoff-public-001?student_id=s001',headers=h).status_code==200
    assert seen[-1].url.path=='/api/task-handoffs/handoff-public-001'

@pytest.mark.parametrize('patch',[{'expected_generation':True},{'expected_generation':0},{'new_goal':{**BODY['new_goal'],'request_id':BODY['request_id']}},{'surprise':True}])
def test_invalid_handoff_never_reaches_owner(relay,patch):
    client,seen=relay
    assert client.post(URL+'?student_id=s001',json={**BODY,**patch},headers=PARENT).status_code==422
    assert not seen
