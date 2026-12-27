#!/usr/bin/env python3
"""Mdcon Web & iOS PWA Server v5.0 — Hybrid Zero-Disk Tunnel + SSE + yt-dlp Fallback."""

import base64
import json
import mimetypes
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import adapters

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / 'static'
JOBS_ROOT = Path(os.environ.get('MDCON_JOBS_DIR', str(Path(tempfile.gettempdir()) / 'mdcon_web_jobs')))
JOBS_ROOT.mkdir(parents=True, exist_ok=True)

app = FastAPI(title='Mdcon Web v5')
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
_tunnel_tokens: Dict[str, Dict[str, Any]] = {}
_HEAVY_SEM = threading.Semaphore(2)  # Prevent 512 MB Render OOM under concurrent FFmpeg jobs
_YT_CLIENTS = (None, ['tv'], ['tv_samsung'], ['web_embedded'], ['ios'])
_MEDIA_EXTS = {'.mp4', '.m4a', '.mp3', '.flac', '.opus', '.wav', '.webm', '.mkv', '.jpg', '.jpeg', '.png', '.webp'}
_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _init_env_cookies() -> Optional[str]:
    """Load optional hidden cookies from Render env var (MDCON_COOKIES_B64 or MDCON_COOKIES_TXT)."""
    raw_b64 = (os.environ.get('MDCON_COOKIES_B64') or '').strip()
    raw_txt = (os.environ.get('MDCON_COOKIES_TXT') or '').strip()
    content = ''
    if raw_b64:
        try:
            content = base64.b64decode(raw_b64).decode('utf-8', errors='replace')
        except Exception:
            content = ''
    elif raw_txt:
        content = raw_txt.replace('\\n', '\n')
    if not content.strip():
        return None
    cf = JOBS_ROOT / '.mdcon_cookies.txt'
    try:
        cf.write_text(content, encoding='utf-8')
        try:
            os.chmod(cf, 0o600)
        except Exception:
            pass
        adapters.set_cookie_file(str(cf))
        return str(cf)
    except Exception:
        return None


_ENV_COOKIE_FILE: Optional[str] = _init_env_cookies()


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub('', str(text or '')).strip()


def _cleanup_expired_jobs():
    now = time.time()
    expired_dirs: List[Path] = []
    with _tokens_lock:
        for tok in list(_file_tokens.keys()):
            if now - _file_tokens[tok]['created'] > 180:  # 3 minutes
                expired_dirs.append(Path(_file_tokens[tok]['dir']))
                _file_tokens.pop(tok, None)
        for tok in list(_tunnel_tokens.keys()):
            if now - _tunnel_tokens[tok]['created'] > 300:  # 5 minutes
                _tunnel_tokens.pop(tok, None)
    for d in expired_dirs:
        shutil.rmtree(d, ignore_errors=True)


def _register_tunnel(url: str, filename: str, referer: str = '', content_type: str = '') -> str:
    tok = uuid.uuid4().hex
    with _tokens_lock:
        _tunnel_tokens[tok] = {
            'url': url,
            'name': filename,
            'referer': referer,
            'content_type': content_type,
            'created': time.time(),
        }
    return f'/api/tunnel/{tok}'


def _ensure_ios_compatible_mp4(src: Path, progress_cb=None) -> Path:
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
        if progress_cb:
            progress_cb(94, 'iPhone uyumlu H.264 hazırlanıyor...', '')
        out_mp4 = src.with_name(f'{src.stem}_ios.mp4')
        conv = subprocess.run(
            [
                'ffmpeg', '-y', '-threads', '1', '-i', str(src),
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'ultrafast', '-crf', '23',
                '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart',
                str(out_mp4),
            ],
            capture_output=True, text=True, timeout=90,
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
    if _ENV_COOKIE_FILE and os.path.isfile(_ENV_COOKIE_FILE) and not opts.get('cookiefile'):
        opts = dict(opts)
        opts['cookiefile'] = _ENV_COOKIE_FILE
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


def _try_fast_social_tunnel(clean_url: str, plat: Dict[str, Any], mode: str, custom_filename: str) -> Optional[Dict[str, Any]]:
    """Layer 1: Zero-disk live tunnel & Cobalt-style multi-item picker for social platforms."""
    if mode in ('mp3_320', 'm4a', 'mute_video'):
        return None
    plat_key = plat['key']
    if plat_key not in ('instagram', 'reddit', 'twitter', 'tiktok'):
        return None

    probe_fn = {
        'instagram': getattr(adapters, 'probe_instagram', None),
        'reddit': getattr(adapters, 'probe_reddit', None),
        'twitter': getattr(adapters, 'probe_twitter', None),
        'tiktok': getattr(adapters, 'probe_tiktok_slideshow', None),
    }.get(plat_key)
    if not probe_fn:
        return None

    try:
        res = probe_fn(clean_url)
    except Exception:
        return None
    if not isinstance(res, dict) or not res.get('ok'):
        return None

    items = res.get('items') or []
    direct_items = [it for it in items if isinstance(it, dict) and it.get('download_via') == 'direct' and it.get('url')]
    if not direct_items:
        return None

    raw_title = str(res.get('title') or plat['name'])
    base_stem = adapters.sanitize_filename(
        custom_filename.strip() or adapters.smart_clean_title(raw_title, str(res.get('uploader') or ''), plat_key),
        fallback=f'mdcon_{plat_key}',
        max_len=72,
    )

    if len(direct_items) == 1:
        it = direct_items[0]
        ext = str(it.get('ext') or ('mp4' if it.get('type') == 'video' else 'jpg')).lstrip('.').lower()
        # Keep iPhone H.264 safety net for non-mp4 videos; photos & direct MP4s tunnel instantly!
        if it.get('type') == 'video' and ext != 'mp4':
            return None
        fname = f'{base_stem}.{ext}'
        t_url = _register_tunnel(str(it['url']), fname, referer=str(it.get('referer') or clean_url))
        return {
            'ok': True,
            'tunnel': True,
            'download_url': t_url,
            'filename': fname,
            'title': base_stem,
            'platform': plat_key,
            'platform_name': plat['name'],
            'thumb': str(it.get('thumb') or res.get('thumbnail') or ''),
            'is_audio': False,
        }

    # Multiple items -> Cobalt-style instant Picker (every item is a zero-disk live tunnel!)
    picker = []
    for idx, it in enumerate(direct_items[:20], start=1):
        ext = str(it.get('ext') or ('mp4' if it.get('type') == 'video' else 'jpg')).lstrip('.').lower()
        fname = f'{base_stem}_{idx:02d}.{ext}'
        t_url = _register_tunnel(str(it['url']), fname, referer=str(it.get('referer') or clean_url))
        picker.append({
            'index': idx,
            'type': it.get('type', 'photo'),
            'filename': fname,
            'download_url': t_url,
            'thumb': str(it.get('thumb') or it.get('url') or ''),
        })
    return {
        'ok': True,
        'kind': 'picker',
        'title': base_stem,
        'platform': plat_key,
        'platform_name': plat['name'],
        'thumb': str(res.get('thumbnail') or (picker[0]['thumb'] if picker else '')),
        'items': picker,
    }


def _execute_download_job(req: 'DownloadReq', emit=None) -> Dict[str, Any]:
    _cleanup_expired_jobs()
    clean = adapters.extract_first_url(req.url)
    if not clean:
        return {'ok': False, 'error': 'Geçerli bir bağlantı yapıştırın.'}

    plat = adapters.detect_platform(clean)
    plat_key = plat['key']
    mode = (req.mode or 'video_1080').strip()
    cs = _parse_sec(req.clip_start)
    ce = _parse_sec(req.clip_end)

    if emit:
        emit(8, f"{plat['name']} analiz ediliyor...", '')

    # Layer 1: Zero-Disk Live HTTP Tunnel / Multi-Item Picker (instant, 0 disk, 0 FFmpeg)
    if cs is None and ce is None:
        fast = _try_fast_social_tunnel(clean, plat, mode, req.custom_filename)
        if fast is not None:
            if emit:
                emit(100, 'Canlı tünel hazır ✓', 'Anında aktarım')
            return fast

    # Layer 2: yt-dlp + FFmpeg Fallback (RAM-safe concurrency semaphore)
    if emit:
        emit(14, 'İndirme motoru hazırlanıyor...', '')

    with _HEAVY_SEM:
        job_dir = Path(tempfile.mkdtemp(prefix='job_', dir=str(JOBS_ROOT)))
        captured: List[str] = []

        def hook(d):
            st = d.get('status')
            if st == 'downloading' and emit:
                tot_b = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
                dl_b = d.get('downloaded_bytes') or 0
                pct = int(min(88, 16 + (dl_b / tot_b) * 72)) if tot_b else 35
                spd = _strip_ansi(d.get('_speed_str', ''))
                eta = _strip_ansi(d.get('_eta_str', ''))
                det = ' • '.join(x for x in (spd, f'ETA {eta}' if eta else '') if x)
                emit(pct, f"{plat['name']} indiriliyor...", det)
            elif st == 'finished':
                if d.get('filename'):
                    captured.append(d['filename'])
                if emit:
                    emit(90, 'Birleştiriliyor / işleniyor...', '')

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
                return {'ok': False, 'error': 'Dosya oluşturulamadı.'}

            if mode not in ('mp3_320', 'm4a'):
                final_file = _ensure_ios_compatible_mp4(final_file, progress_cb=emit)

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

            if emit:
                emit(100, 'İndirme başlıyor ✓', '')

            return {
                'ok': True,
                'download_url': f'/api/file/{token}',
                'filename': download_name,
                'title': clean_stem,
                'platform': plat_key,
                'platform_name': plat['name'],
                'thumb': thumb,
                'size_bytes': size_bytes,
                'is_audio': final_file.suffix.lower() in ('.mp3', '.m4a', '.flac', '.opus', '.wav'),
            }
        except Exception as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            return {'ok': False, 'error': adapters.friendly_error(exc)}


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
    return {'ok': True, 'engine': 'v5-hybrid'}


@app.head('/api/health')
def health_head():
    return Response(status_code=200)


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


@app.post('/api/relay_redgifs')
def api_relay_redgifs(req: UrlReq):
    """Resolve RedGifs HD MP4 from EU server and expose a zero-disk live tunnel for mobile/PC fallback."""
    _cleanup_expired_jobs()
    clean = adapters.extract_first_url(req.url) or (req.url or '').strip()
    rg = adapters._probe_redgifs(clean)
    if not rg or not rg.get('url'):
        return JSONResponse({'ok': False, 'error': 'RedGifs videosu alınamadı.'})
    m = re.search(r'redgifs\.com/(?:watch|ifr)/([A-Za-z0-9]+)', clean, re.IGNORECASE)
    slug = (m.group(1) if m else 'clip').lower()
    fname = f'redgifs_{slug}.mp4'
    t_url = _register_tunnel(rg['url'], fname, referer='https://www.redgifs.com/', content_type='video/mp4')
    return JSONResponse({
        'ok': True,
        'download_url': t_url,
        'filename': fname,
        'thumb': rg.get('thumb') or '',
    })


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
    return JSONResponse(_execute_download_job(req))


@app.post('/api/download_stream')
def api_download_stream(req: DownloadReq):
    """Real-time SSE progress stream for downloads + zero-disk tunnel handoff."""
    q: 'queue.Queue[Optional[Dict[str, Any]]]' = queue.Queue()

    def emit(pct: int, stage: str, detail: str = ''):
        q.put({'type': 'progress', 'pct': pct, 'stage': stage, 'detail': detail})

    def worker():
        try:
            result = _execute_download_job(req, emit=emit)
            q.put({'type': 'done', 'result': result})
        except Exception as exc:
            q.put({'type': 'done', 'result': {'ok': False, 'error': adapters.friendly_error(exc)}})
        finally:
            q.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def event_gen() -> Iterator[str]:
        while True:
            try:
                item = q.get(timeout=12.0)
            except queue.Empty:
                yield ': keepalive\n\n'
                continue
            if item is None:
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )


@app.get('/api/tunnel/{token}')
def api_tunnel(token: str):
    """Zero-disk live HTTP tunnel from upstream media CDN straight to client."""
    with _tokens_lock:
        meta = _tunnel_tokens.get(token)
    if not meta:
        raise HTTPException(status_code=404, detail='Bağlantı süresi dolmuş, tekrar deneyin.')

    headers_req = {'User-Agent': adapters.UA_DESKTOP}
    if meta.get('referer'):
        headers_req['Referer'] = meta['referer']

    try:
        upstream = urllib.request.urlopen(urllib.request.Request(meta['url'], headers=headers_req), timeout=20)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f'Akış alınamadı: {exc}')

    ctype = (meta.get('content_type') or upstream.headers.get('Content-Type') or mimetypes.guess_type(meta['name'])[0] or 'application/octet-stream').split(';')[0].strip()
    clen = upstream.headers.get('Content-Length')
    encoded = urllib.parse.quote(meta['name'])
    resp_headers = {
        'Content-Disposition': f"attachment; filename=\"mdcon_media{Path(meta['name']).suffix}\"; filename*=UTF-8''{encoded}",
        'Cache-Control': 'no-store',
    }
    if clen and clen.isdigit():
        resp_headers['Content-Length'] = clen

    def stream_chunks() -> Iterator[bytes]:
        try:
            while True:
                chunk = upstream.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    return StreamingResponse(stream_chunks(), media_type=ctype, headers=resp_headers)


@app.get('/api/file/{token}')
def api_file(token: str):
    with _tokens_lock:
        meta = _file_tokens.get(token)
    if not meta or not Path(meta['path']).is_file():
        raise HTTPException(status_code=404, detail='Dosya süresi dolmuş veya bulunamadı.')
    encoded = urllib.parse.quote(meta['name'])
    headers = {
        'Content-Disposition': f"attachment; filename=\"mdcon_media{Path(meta['name']).suffix}\"; filename*=UTF-8''{encoded}",
        'Cache-Control': 'no-store',
    }
    return FileResponse(meta['path'], headers=headers)
