"""A completed photograph remains useful evidence for later scan deduplication."""
from tests.test_visibot_paired_scan import rig
from tests.test_visibot_paired_field import engine_for, paired_target, row, install_photo


def test_later_pair_reuses_the_completed_photo_after_background_changes(rig):
    engine = engine_for(rig)
    target = paired_target(engine)
    install_photo(rig, [dict(box=[.45,.42,.1,.16], confidence='high')])
    engine.verify_target(target)
    target['status'] = 'completed'
    engine.owner.save_targets(engine.ident, engine.targets, engine.generation)
    samples=[]
    for sequence in (400,401):
        detection=row([.45,.42,.1,.16],[-48,10],sequence,background='blue')
        samples.append(dict(sample_id='next-'+str(sequence),pose=detection['pose'],
                            sequence=sequence,captured_at=detection['captured_at'],
                            thumbnail='test-only.jpg',status='done',detections=[detection]))
    engine.state['samples']=samples
    engine.state['group_targets']=None
    engine.build_targets()
    assert len(engine.targets)==1, 'the same freshly photographed region must not become a second target'
    assert engine.state['group_targets']==[]
