#!/usr/bin/env python3
"""Build real prompt WAVs, validate/install atomically, or activate an old pack.

No command runs by default. The operator must explicitly attest transcripts.
Provider credentials are read from the environment, never the manifest.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from english_class.visibot_speech import VisibotSpeechAdapter, validate_wav
from pi.visibot_prompts import prompt_catalog
from pi.visibot_speech_cache import PromptCache


def build(args):
    if not args.confirm_transcripts: raise RuntimeError('须先确认录音或所选音色的精确话术')
    output = Path(args.output)
    if output.exists(): raise RuntimeError('输出目录已存在，不覆盖现有话术包')
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.visibot-prompts-', dir=output.parent))
    try:
        rows = []
        with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
            for ident, text in prompt_catalog().items():
                if args.recordings:
                    source = Path(args.recordings) / (ident + '.wav')
                    if source.is_symlink(): raise RuntimeError('录音必须为普通文件')
                    audio = VisibotSpeechAdapter._convert(source.read_bytes(), args.speed)
                else:
                    base = os.environ.get('VISIBOT_SPEECH_URL', '').rstrip('/')
                    token = os.environ.get('VISIBOT_SPEECH_TOKEN', '')
                    if not base or len(token) < 16: raise RuntimeError('设备语音网关未配置')
                    response = client.post(base + '/speech/tts', json={'text':text}, headers={
                        'Authorization':'Bearer ' + token,
                        'X-Vision-Device':os.environ.get('VISION_DEVICE_ID', 'camera')})
                    response.raise_for_status(); audio = response.content
                duration = validate_wav(audio)
                (stage / (ident + '.wav')).write_bytes(audio)
                rows.append({'id':ident, 'text':text, 'characters':len(text), 'file':ident + '.wav',
                    'source':args.source, 'speed':args.speed,
                    'format':{'sample_rate':16000,'channels':1,'sample_width':2,'encoding':'PCM'},
                    'duration_ms':round(duration * 1000), 'version':args.version,
                    'sha256':hashlib.sha256(audio).hexdigest(), 'transcript_confirmed':True})
        (stage / 'manifest.json').write_text(json.dumps({'version':args.version,'prompts':rows}, ensure_ascii=False, indent=2) + '\n')
        PromptCache.validate_bundle(stage)
        os.rename(stage, output)
    finally:
        if stage.exists(): shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('catalog')
    generate = commands.add_parser('build')
    generate.add_argument('--output', required=True); generate.add_argument('--version', required=True)
    generate.add_argument('--source', required=True, help='Confirmed voice/model/speaker or recording provenance')
    generate.add_argument('--speed', type=float, required=True, help='Actual selected gateway speed; applied locally for recordings')
    generate.add_argument('--recordings', help='Directory containing each exact <prompt-id>.wav')
    generate.add_argument('--confirm-transcripts', action='store_true')
    install = commands.add_parser('install'); install.add_argument('--bundle', required=True); install.add_argument('--cache', required=True)
    rollback = commands.add_parser('rollback'); rollback.add_argument('--cache', required=True)
    check = commands.add_parser('verify'); check.add_argument('--bundle', required=True)
    args = parser.parse_args()
    if args.command == 'catalog': print(json.dumps(prompt_catalog(), ensure_ascii=False, indent=2))
    elif args.command == 'build': build(args)
    elif args.command == 'install': PromptCache(args.cache).install(args.bundle)
    elif args.command == 'rollback': PromptCache(args.cache).rollback()
    else: PromptCache.validate_bundle(args.bundle)


if __name__ == '__main__': main()
