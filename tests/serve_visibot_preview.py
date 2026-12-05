"""Local browser acceptance ONLY: refuses every hardware call, never deploy.

Run from the repository: python tests/serve_visibot_preview.py
The printed credential is synthetic and only valid for this temporary process.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pi.vision import Vision
from pi.vision_api import create_app


def main():
    import uvicorn
    with tempfile.TemporaryDirectory(prefix='visibot-browser-') as root:
        os.environ.update(VISION_UNIFIED_CONTROL='1', VISION_DEVICE_ID='preview-camera',
                          VISION_TASK_DB=str(Path(root) / 'tasks.sqlite3'),
                          VISION_HOME_FILE=str(Path(root) / 'no-home.json'))
        def forbidden(*args, **kwargs):
            raise RuntimeError('浏览器预览禁止操作硬件')
        vision = Vision(runner=forbidden)
        print('Local test credential: visibot-browser-test-only', flush=True)
        uvicorn.run(create_app(vision, 'visibot-browser-test-only'), host='127.0.0.1', port=18765, access_log=False)


if __name__ == '__main__':
    main()
