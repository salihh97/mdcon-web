#!/usr/bin/env python3
"""Mdcon Web & iOS PWA Server (FastAPI + yt-dlp + FFmpeg)."""

import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import adapters

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / 'static'
JOBS_ROOT = Path(os.environ.get('MDCON_JOBS_DIR', str(Path(tempfile.gettempdir()) / 'mdcon_web_jobs')))
JOBS_ROOT.mkdir(parents=True, exist_ok=True)

app = FastAPI(title='Mdcon Web')
app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_methods=['*'],
    allow_headers=['*'],
)

if STATIC_DIR.exists():
    app.mount('/static', StaticFiles(directory=str(STATIC_DIR)), name='static')

_tokens_lock = threading.Lock()
_file_tokens: Dict[str, Dict[str, Any]] = {}
_YT_CLIENTS = (None, ['android_vr'], ['tv'], ['ios'], ['web_embedded'])
_MEDIA_EXTS = {'.mp4', '.m4a', '.mp3', '.flac', '.opus', '.wav', '.webm', '.mkv', '.jpg', '.jpeg', '.png', '.webp'}


def _cleanup_expired_jobs():
    now = time.time()
    expired_dirs: List[Path] = []
    with _tokens_lock:
        for tok in list(_file_tokens.keys()):
            if now - _file_tokens[tok]['created'] > 180:  # 3 minutes
                expired_dirs.append(Path(_file_tokens[tok]['dir']))
                _file_tokens.pop(tok, None)
    for d in expired_dirs:
        shutil.rmtree(d, ignore_errors=True)


def _ensure_ios_compatible_mp4(src: Path) -> Path:
    """Guarantee H.264 (yuv420p) + AAC + faststart MP4 so iPhone Files/Photos never play audio-only."""
    if src.suffix.lower() not in ('.mp4', '.mkv', '.webm', '.mov'):
        return src
    try:
        probe = subprocess.run(
            [
                'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=codec_name,pix_fmt',
                '-of', 'csv=p=0', str(src),
            ],
            capture_output=True, text=True, timeout=10,
        )
        info = (probe.stdout or '').strip().lower()
        parts = [p.strip() for p in info.split(',') if p.strip()]
        vcodec = parts[0] if parts else ''
        pix_fmt = parts[1] if len(parts) > 1 else ''
        if src.suffix.lower() == '.mp4' and vcodec == 'h264' and pix_fmt == 'yuv420p':
            return src
        out_mp4 = src.with_name(f'{src.stem}_ios.mp4')
        conv = subprocess.run(
            [
                'ffmpeg', '-y', '-i', str(src),
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast', '-crf', '23',
                '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart',
                str(out_mp4),
            ],
            capture_output=True, text=True, timeout=180,
        )
        if conv.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 1024:
            try:
                src.unlink(missing_ok=True)
            except Exception:
                pass
            return out_mp4
    except Exception:
        pass
    return src


def _is_yt(url: str) -> bool:
    low = (url or '').lower()
    return 'youtube.com' in low or 'youtu.be' in low


def _parse_sec(val: str) -> Optional[int]:
    s = (val or '').strip()
    if not s:
        return None
    parts = [p.strip() for p in s.split(':')]
    try:
        if len(parts) == 3:
            return max(0, int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
        if len(parts) == 2:
            return max(0, int(parts[0]) * 60 + int(parts[1]))
        return max(0, int(float(parts[0])))
    except Exception:
        return None


def _ytdlp_safe(opts: Dict[str, Any], url: str, download: bool = True) -> Any:
    if not _is_yt(url):
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=download)
    last_err = None
    for cl in _YT_CLIENTS:
        run_opts = dict(opts)
        run_opts.pop('http_headers', None)
        if cl is not None:
            run_opts['extractor_args'] = {'youtube': {'player_client': cl}}
        else:
            run_opts.pop('extractor_args', None)
        try:
            with yt_dlp.YoutubeDL(run_opts) as ydl:
                return ydl.extract_info(url, download=download)
        except Exception as exc:
            last_err = exc
            low = str(exc).lower()
            if any(k in low for k in ('403', 'forbidden', 'not available', 'sign in', 'unable to download')):
                continue
            raise
    if last_err is not None:
        raise last_err
    raise RuntimeError('Akış alınamadı.')


class UrlReq(BaseModel):
    url: str


class SearchReq(BaseModel):
    source: str = 'youtube'
    query: str


class DownloadReq(BaseModel):
    url: str
    mode: str = 'video_1080'
    custom_filename: str = ''
    clip_start: str = ''
    clip_end: str = ''


@app.get('/')
def index():
    return FileResponse(str(STATIC_DIR / 'index.html'))


@app.get('/manifest.json')
def manifest():
    return FileResponse(str(STATIC_DIR / 'manifest.json'), media_type='application/manifest+json')


@app.get('/sw.js')
def sw():
    return FileResponse(str(STATIC_DIR / 'sw.js'), media_type='application/javascript')


@app.get('/api/health')
def health():
    return {'ok': True}


@app.post('/api/probe')
def api_probe(req: UrlReq):
    clean = adapters.extract_first_url(req.url)
    if not clean:
        return JSONResponse({'ok': False, 'error': 'Geçerli bir bağlantı yapıştırın.'})
    try:
        res = adapters.probe_media(clean)
        if res.get('ok'):
            plat_key = res.get('platform', 'universal')
            res['suggested_filename'] = adapters.smart_clean_title(
                res.get('title', ''), res.get('uploader', ''), plat_key
            )
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': adapters.friendly_error(exc)})


@app.post('/api/search')
def api_search(req: SearchReq):
    q = (req.query or '').strip()
    if not q:
        return JSONResponse({'ok': False, 'items': [], 'error': 'Arama kelimesi yazın.'})
    try:
        items = adapters.search_media(req.source, q, limit=10)
        return JSONResponse({'ok': True, 'source': req.source, 'items': items})
    except Exception as exc:
        return JSONResponse({'ok': False, 'items': [], 'error': adapters.friendly_error(exc)})


@app.post('/api/preview')
def api_preview(req: UrlReq):
    clean = adapters.extract_first_url(req.url)
    if not clean:
        return JSONResponse({'ok': False, 'error': 'Geçerli bağlantı yok.'})
    try:
        opts = {
            'format': 'bestaudio[ext=m4a]/bestaudio[ext=mp4]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
            'no_warnings': True,
            'socket_timeout': 15,
        }
        info = _ytdlp_safe(opts, clean, download=False)
        if not isinstance(info, dict):
            return JSONResponse({'ok': False, 'error': 'Önizleme akışı bulunamadı.'})
        stream_url = str(info.get('url') or '').strip()
        if not stream_url:
            for f in reversed(info.get('formats') or []):
                if isinstance(f, dict) and f.get('url') and str(f.get('acodec') or 'none') != 'none':
                    stream_url = str(f['url'])
                    break
        if not stream_url:
            return JSONResponse({'ok': False, 'error': 'Önizleme akışı alınamadı.'})
        return JSONResponse({
            'ok': True,
            'stream_url': stream_url,
            'title': str(info.get('title') or 'Önizleme'),
            'thumb': str(info.get('thumbnail') or ''),
        })
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': adapters.friendly_error(exc)})


@app.post('/api/download')
def api_download(req: DownloadReq):
    _cleanup_expired_jobs()
    clean = adapters.extract_first_url(req.url)
    if not clean:
        return JSONResponse({'ok': False, 'error': 'Geçerli bir bağlantı yapıştırın.'})

    plat = adapters.detect_platform(clean)
    plat_key = plat['key']
    mode = (req.mode or 'video_1080').strip()
    job_dir = Path(tempfile.mkdtemp(prefix='job_', dir=str(JOBS_ROOT)))
    captured: List[str] = []

    def hook(d):
        if d.get('status') == 'finished' and d.get('filename'):
            captured.append(d['filename'])

    opts: Dict[str, Any] = {
        'outtmpl': str(job_dir / '%(title).80B.%(ext)s'),
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'no_color': True,
        'retries': 5,
        'fragment_retries': 5,
        'concurrent_fragment_downloads': 4,
        'progress_hooks': [hook],
    }

    postprocessors: List[Dict[str, Any]] = []
    if mode in ('mp3_320', 'm4a'):
        codec = 'mp3' if mode == 'mp3_320' else 'm4a'
        opts['format'] = 'bestaudio/best'
        opts['writethumbnail'] = True
        pp: Dict[str, Any] = {'key': 'FFmpegExtractAudio', 'preferredcodec': codec}
        if codec == 'mp3':
            pp['preferredquality'] = '320'
        postprocessors.append(pp)
        postprocessors.append({'key': 'FFmpegMetadata'})
        postprocessors.append({'key': 'EmbedThumbnail'})
    elif mode == 'mute_video':
        opts['format'] = 'bestvideo[height<=1080][vcodec^=avc1]/bestvideo[height<=1080][ext=mp4]/bestvideo[height<=1080]/best[ext=mp4]/best'
        opts['postprocessor_args'] = {'ffmpeg': ['-an']}
    elif mode == 'video_720':
        opts['format'] = 'bestvideo[height<=720][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best'
        opts['merge_output_format'] = 'mp4'
    else:
        opts['format'] = 'bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[ext=mp4]/best'
        opts['merge_output_format'] = 'mp4'

    if postprocessors:
        opts['postprocessors'] = postprocessors

    cs = _parse_sec(req.clip_start)
    ce = _parse_sec(req.clip_end)
    if cs is not None or ce is not None:
        s_sec = cs or 0
        e_sec = ce if ce is not None else 10**7
        if e_sec > s_sec:
            opts['download_ranges'] = yt_dlp.utils.download_range_func(None, [(s_sec, e_sec)])
            opts['force_keyframes_at_cuts'] = True

    try:
        info = _ytdlp_safe(opts, clean, download=True)
        final_file: Optional[Path] = None
        if isinstance(info, dict):
            req_dls = info.get('requested_downloads')
            if isinstance(req_dls, list) and req_dls and req_dls[0].get('filepath'):
                cand = Path(req_dls[0]['filepath'])
                if cand.is_file():
                    final_file = cand
        if final_file is None:
            for c in reversed(captured):
                p = Path(c)
                if p.is_file():
                    final_file = p
                    break
                for ext in ('.mp3', '.m4a', '.mp4', '.webm', '.mkv'):
                    twin = p.with_suffix(ext)
                    if twin.is_file():
                        final_file = twin
                        break
                if final_file is not None:
                    break
        if final_file is None:
            cands = [p for p in job_dir.iterdir() if p.is_file() and p.suffix.lower() in _MEDIA_EXTS]
            if cands:
                final_file = sorted(cands, key=lambda x: x.stat().st_size, reverse=True)[0]

        if final_file is None or not final_file.is_file():
            shutil.rmtree(job_dir, ignore_errors=True)
            return JSONResponse({'ok': False, 'error': 'Dosya oluşturulamadı.'})

        if mode not in ('mp3_320', 'm4a'):
            final_file = _ensure_ios_compatible_mp4(final_file)

        raw_title = (info.get('title') if isinstance(info, dict) else '') or final_file.stem
        raw_up = (info.get('uploader') or info.get('channel') or '') if isinstance(info, dict) else ''
        thumb = str((info.get('thumbnail') if isinstance(info, dict) else '') or '')
        clean_stem = adapters.sanitize_filename(
            req.custom_filename.strip() or adapters.smart_clean_title(raw_title, raw_up, plat_key),
            fallback='mdcon_medya',
            max_len=80,
        )
        download_name = f'{clean_stem}{final_file.suffix.lower()}'
        size_bytes = final_file.stat().st_size

        token = uuid.uuid4().hex
        with _tokens_lock:
            _file_tokens[token] = {
                'path': str(final_file),
                'dir': str(job_dir),
                'name': download_name,
                'created': time.time(),
            }

        return JSONResponse({
            'ok': True,
            'download_url': f'/api/file/{token}',
            'filename': download_name,
            'title': clean_stem,
            'platform': plat_key,
            'platform_name': plat['name'],
            'thumb': thumb,
            'size_bytes': size_bytes,
            'is_audio': final_file.suffix.lower() in ('.mp3', '.m4a', '.flac', '.opus', '.wav'),
        })
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        return JSONResponse({'ok': False, 'error': adapters.friendly_error(exc)})


@app.get('/api/file/{token}')
def api_file(token: str):
    with _tokens_lock:
        meta = _file_tokens.get(token)
    if not meta or not Path(meta['path']).is_file():
        raise HTTPException(status_code=404, detail='Dosya süresi dolmuş veya bulunamadı.')
    encoded = urllib.parse.quote(meta['name'])
    headers = {
        'Content-Disposition': f"attachment; filename=\"mdcon_media{Path(meta['name']).suffix}\"; filename*=UTF-8''{encoded}"
    }
    return FileResponse(path=meta['path'], headers=headers, media_type='application/octet-stream')
