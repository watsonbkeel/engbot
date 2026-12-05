import importlib.util
from pathlib import Path


def installer():
    source=Path(__file__).resolve().parents[1]/'scripts/install_visibot_incremental.py'
    spec=importlib.util.spec_from_file_location('visibot_installer_test',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_env_increment_preserves_owner_private_permissions_and_existing_credentials(tmp_path,monkeypatch):
    module=installer()
    path=tmp_path/'device.env';path.write_text('VISION_WEB_TOKEN=test-only-unchanged-credential\nBRAIN_URL=https://original.example/students/s001\nVISION_UNIFIED_CONTROL=0\n')
    original=path.stat();owners=[]
    monkeypatch.setattr(module.os,'chown',lambda p,u,g:owners.append((p,u,g)))
    module.update_env(path,{'VISION_UNIFIED_CONTROL':'1'})
    assert module.read_env(path)['VISION_WEB_TOKEN']=='test-only-unchanged-credential'
    assert module.read_env(path)['BRAIN_URL']=='https://original.example/students/s001'
    assert module.read_env(path)['VISION_UNIFIED_CONTROL']=='1'
    assert owners==[(path,original.st_uid,original.st_gid)]
    assert path.stat().st_mode&0o777==0o600
