"""Verified local prompt packs with atomic activation and explicit rollback."""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import wave

from english_class.visibot_speech import validate_wav
from .visibot_prompts import PROMPTS, prompt_catalog, local_fragments, speech_text


class PromptCache:
    def __init__(self, root): self.root = Path(root)

    @staticmethod
    def validate_bundle(bundle, require_complete=True):
        bundle = Path(bundle)
        try:
            manifest = json.loads((bundle / 'manifest.json').read_text())
            version = manifest['version']; entries = manifest['prompts']
            if not isinstance(version, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', version): raise ValueError('version')
            if not isinstance(entries, list) or len(entries) > 100: raise ValueError('entries')
            seen = set(); catalog=prompt_catalog(); provenance=None
            for row in entries:
                ident = row['id']; text = row['text']; filename = row['file']
                if ident in seen or ident not in catalog or text != catalog[ident] or row['characters'] != len(text):
                    raise ValueError('exact prompt mismatch')
                if not isinstance(filename, str) or filename != ident + '.wav': raise ValueError('filename')
                path = bundle / filename
                if path.is_symlink() or not path.is_file(): raise ValueError('audio missing')
                audio = path.read_bytes(); duration = validate_wav(audio)
                if row['format'] != {'sample_rate':16000, 'channels':1, 'sample_width':2, 'encoding':'PCM'}:
                    raise ValueError('format')
                if abs(row['duration_ms'] - duration * 1000) > 1: raise ValueError('duration')
                if row['sha256'] != hashlib.sha256(audio).hexdigest(): raise ValueError('digest')
                if row['version'] != version or not isinstance(row['source'], str) or not row['source'].strip():
                    raise ValueError('source')
                if type(row['speed']) not in (int, float) or not .75 <= row['speed'] <= 1.5: raise ValueError('speed')
                if row.get('transcript_confirmed') is not True: raise ValueError('transcript not confirmed')
                identity=(row['source'],row['speed'])
                if provenance is None:provenance=identity
                if identity!=provenance:raise ValueError('voice/speed mismatch')
                seen.add(ident)
            if require_complete and seen != set(catalog): raise ValueError('incomplete prompt pack')
            return manifest
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            raise RuntimeError('本地话术包校验失败') from exc

    def activate(self, version):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', str(version)): raise RuntimeError('话术版本无效')
        self.validate_bundle(self.root / 'versions' / version)
        self.root.mkdir(parents=True, exist_ok=True)
        old = self.current_version()
        if old==version:return
        fd, name = tempfile.mkstemp(prefix='.current-', dir=self.root)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump({'version':version, 'previous':old}, stream); stream.flush(); os.fsync(stream.fileno())
            os.replace(name, self.root / 'current.json')
        finally:
            if os.path.exists(name): os.unlink(name)

    def install(self, bundle):
        manifest = self.validate_bundle(bundle); version = manifest['version']
        versions = self.root / 'versions'; versions.mkdir(parents=True, exist_ok=True)
        destination = versions / version
        if destination.exists():
            if self.validate_bundle(destination) != manifest: raise RuntimeError('同名话术版本已存在')
        else:
            stage = Path(tempfile.mkdtemp(prefix='.install-', dir=versions))
            try:
                for filename in ['manifest.json'] + [row['file'] for row in manifest['prompts']]:
                    shutil.copyfile(Path(bundle) / filename, stage / filename)
                self.validate_bundle(stage)
                os.rename(stage, destination)
            finally:
                if stage.exists(): shutil.rmtree(stage)
        self.activate(version)

    def current_version(self):
        try:
            value = json.loads((self.root / 'current.json').read_text())['version']
            return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value) else None
        except (OSError, ValueError, KeyError, TypeError): return None

    def read(self, ident):
        version = self.current_version()
        if not version: raise RuntimeError('本地话术包尚未安装')
        bundle = self.root / 'versions' / version
        manifest = self.validate_bundle(bundle)
        row = next((row for row in manifest['prompts'] if row['id'] == ident), None)
        if row is None: raise RuntimeError('本地话术缺失')
        return (bundle / row['file']).read_bytes()

    def rollback(self):
        try: previous = json.loads((self.root / 'current.json').read_text())['previous']
        except (OSError, ValueError, KeyError, TypeError) as exc: raise RuntimeError('没有可回退话术版本') from exc
        self.activate(previous)

    def compose(self,text):
        if speech_text(text)!=text:raise RuntimeError('组合话术超出限制')
        fragments=local_fragments(text)
        if not fragments:return None
        version=self.current_version()
        if not version:raise RuntimeError('本地话术包尚未安装')
        bundle=self.root/'versions'/version
        manifest=self.validate_bundle(bundle)
        entries={row['id']:row for row in manifest['prompts']}
        # One immutable version and one identity for the whole sentence.
        pcm=[]
        for ident in fragments:
            with wave.open(io.BytesIO((bundle/entries[ident]['file']).read_bytes()),'rb') as stream:
                pcm.append(stream.readframes(stream.getnframes()))
        output=io.BytesIO()
        with wave.open(output,'wb') as stream:
            stream.setparams((1,2,16000,0,'NONE',''));stream.writeframes(b''.join(pcm))
        audio=output.getvalue();validate_wav(audio)
        return audio
