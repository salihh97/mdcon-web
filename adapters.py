#!/usr/bin/env python3
"""Mdcon Adapters v1.0 - Universal Platform Router, Media Probe & Multi-Source Search."""

import html
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

import yt_dlp


UA_DESKTOP = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)

PLATFORM_META: Dict[str, Dict[str, Any]] = {
    'youtube': {
        'key': 'youtube',
        'name': 'YouTube',
        'adapter': 'YouTubeAdapter',
        'subfolder': 'YouTube',
        'default_mode': 'video_1080',
    },
    'ytmusic': {
        'key': 'ytmusic',
        'name': 'YT Music',
        'adapter': 'YTMusicAdapter',
        'subfolder': 'YTMusic',
        'default_mode': 'mp3_320',
    },
    'instagram': {
        'key': 'instagram',
        'name': 'Instagram',
        'adapter': 'InstagramAdapter',
        'subfolder': 'Instagram',
        'default_mode': 'best_video',
    },
    'reddit': {
        'key': 'reddit',
        'name': 'Reddit',
        'adapter': 'RedditAdapter',
        'subfolder': 'Reddit',
        'default_mode': 'original',
    },
    'soundcloud': {
        'key': 'soundcloud',
        'name': 'SoundCloud',
        'adapter': 'SoundCloudAdapter',
        'subfolder': 'SoundCloud',
        'default_mode': 'mp3_320',
    },
    'twitter': {
        'key': 'twitter',
        'name': 'X / Twitter',
        'adapter': 'UniversalAdapter',
        'subfolder': 'X',
        'default_mode': 'best_video',
    },
    'tiktok': {
        'key': 'tiktok',
        'name': 'TikTok',
        'adapter': 'UniversalAdapter',
        'subfolder': 'TikTok',
        'default_mode': 'best_video',
    },
    'facebook': {
        'key': 'facebook',
        'name': 'Facebook',
        'adapter': 'FacebookAdapter',
        'subfolder': 'Facebook',
        'default_mode': 'best_video',
    },
    'pinterest': {
        'key': 'pinterest',
        'name': 'Pinterest',
        'adapter': 'UniversalAdapter',
        'subfolder': 'Pinterest',
        'default_mode': 'original',
    },
    'universal': {
        'key': 'universal',
        'name': 'Evrensel',
        'adapter': 'UniversalAdapter',
        'subfolder': 'Diger',
        'default_mode': 'best_video',
    },
}

IG_URL_RE = re.compile(
    r'https?://(?:www\.|m\.)?(?:instagram\.com|instagr\.am)/(?:(?:[\w.-]+/)?(?:reel|reels|p|tv))/([A-Za-z0-9_-]{5,})',
    re.IGNORECASE,
)


def sanitize_filename(name: str, fallback: str = 'mdcon_media', max_len: int = 80) -> str:
    if not name:
        return fallback
    name = unicodedata.normalize('NFKC', str(name))
    name = re.sub(r'[<>:"/\\|?*｜\x00-\x1f\r\n]', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip('. -_')
    if len(name) > max_len:
        cut = name[:max_len]
        if ' ' in cut:
            cut = cut.rsplit(' ', 1)[0]
        name = cut.rstrip('. -_')
    return name or fallback


def smart_clean_title(title: str, uploader: str = '', platform_key: str = '') -> str:
    """Produce a clean, human-readable filename stem without views, hashtags, or ID clutter."""
    t = str(title or '').strip()
    # Strip Facebook/Reels view & reaction prefixes like '36K views · 485 reactions | '
    t = re.sub(
        r'^\s*[\d.,]+\s*[KMBkmb]?\s*(?:views?|görüntüleme|izlenme)(?:\s*[·•|,-]\s*[\d.,]+\s*[KMBkmb]?\s*(?:reactions?|likes?|beğeni|yorum|comments?))*\s*[|｜·•:-]+\s*',
        '',
        t,
        flags=re.IGNORECASE,
    )
    # Strip Instagram 'Video by username' prefix
    m_vb = re.match(r'^Video\s+by\s+(@?[\w.-]+)$', t, flags=re.IGNORECASE)
    if m_vb:
        t = f"{m_vb.group(1).lstrip('@')} - Reel"
    # Strip trailing hashtag floods (#tag1 #tag2 ...)
    t = re.sub(r'(?:\s+#[^\s#]+){2,}\s*$', '', t)
    t = re.sub(r'#([^\s#]+)', r'\1', t)
    # Strip decorative emojis
    t = re.sub(r'[\U00010000-\U0010ffff]', '', t)
    t = sanitize_filename(t, fallback='')
    if not t:
        up = sanitize_filename(str(uploader or '').lstrip('@'), fallback='')
        t = f"{up} - {platform_key or 'medya'}" if up else f"{platform_key or 'mdcon'}_medya"
    return sanitize_filename(t, fallback='mdcon_medya', max_len=75)


def format_duration(seconds: Any) -> str:
    try:
        sec = int(float(seconds))
    except (TypeError, ValueError):
        return ''
    if sec <= 0:
        return ''
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f'{h}:{m:02d}:{s:02d}'
    return f'{m}:{s:02d}'


def extract_first_url(text: str) -> str:
    raw = str(text or '').strip()
    m = re.search(r'https?://[^\s<>"]+', raw)
    return m.group(0).rstrip('.,);]') if m else raw


def detect_platform(url: str) -> Dict[str, Any]:
    clean = extract_first_url(url)
    low = clean.lower()
    if not low:
        return dict(PLATFORM_META['universal'])
    if 'music.youtube.com' in low:
        return dict(PLATFORM_META['ytmusic'])
    if 'youtube.com' in low or 'youtu.be/' in low:
        return dict(PLATFORM_META['youtube'])
    if 'instagram.com' in low or 'instagr.am' in low:
        return dict(PLATFORM_META['instagram'])
    if 'reddit.com' in low or 'redd.it/' in low:
        return dict(PLATFORM_META['reddit'])
    if 'soundcloud.com' in low:
        return dict(PLATFORM_META['soundcloud'])
    if 'x.com/' in low or 'twitter.com/' in low or 't.co/' in low:
        return dict(PLATFORM_META['twitter'])
    if 'tiktok.com' in low:
        return dict(PLATFORM_META['tiktok'])
    if 'facebook.com' in low or 'fb.watch' in low or 'fb.com/' in low:
        return dict(PLATFORM_META['facebook'])
    if 'pinterest.' in low or 'pin.it/' in low:
        return dict(PLATFORM_META['pinterest'])
    return dict(PLATFORM_META['universal'])


def resolve_redirect(url: str, timeout: int = 8) -> str:
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA_DESKTOP})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.geturl() or url
    except Exception:
        return url


def _decode_json_after_key(text: str, key_pattern: str) -> Optional[Any]:
    decoder = json.JSONDecoder()
    for m in re.finditer(key_pattern, text):
        idx = m.end()
        while idx < len(text) and text[idx] in ' \t\r\n':
            idx += 1
        if idx >= len(text):
            continue
        try:
            if text[idx] == '"':
                inner_str, _ = decoder.raw_decode(text, idx)
                if isinstance(inner_str, str):
                    return json.loads(inner_str)
            elif text[idx] == '{':
                obj, _ = decoder.raw_decode(text, idx)
                return obj
        except Exception:
            continue
    return None


def _http_get_text(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> str:
    hdrs = {'User-Agent': UA_DESKTOP, 'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8', errors='replace')


UA_REDDIT = 'android:com.salih.mdcon:v4.0 (by /u/mdcon_app)'


def _reddit_audio_candidates(fallback_url: str) -> List[str]:
    """Derive direct v.redd.it DASH audio track URLs from fallback_url."""
    if not fallback_url or 'v.redd.it/' not in fallback_url:
        return []
    base = fallback_url.split('?')[0].rsplit('/', 1)[0]
    return [
        f'{base}/DASH_AUDIO_128.mp4',
        f'{base}/DASH_AUDIO_64.mp4',
        f'{base}/DASH_audio.mp4',
        f'{base}/audio',
    ]


def _extract_meta(body: str, key: str) -> str:
    m = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(key)}["\'][^>]+content=["\']([^"\']+)["\']', body, re.IGNORECASE)
    if not m:
        m = re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(key)}["\']', body, re.IGNORECASE)
    return html.unescape(m.group(1)).strip() if m else ''


UA_EMBED_BOT = 'Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)'


def _probe_reddit_via_proxy(path: str, resolved: str) -> Optional[Dict[str, Any]]:
    """Fallback via rxddit.com / vxreddit.com OpenGraph tags (using Discordbot UA so they serve embed HTML instead of redirecting to reddit.com)."""
    for host in ('https://www.rxddit.com', 'https://vxreddit.com'):
        try:
            body = _http_get_text(
                f'{host}{path}/',
                headers={'User-Agent': UA_EMBED_BOT, 'Accept': 'text/html'},
                timeout=12,
            )
        except Exception:
            continue

        title = _extract_meta(body, 'og:title') or _extract_meta(body, 'twitter:title') or 'Reddit Gönderisi'
        vid_url = (
            _extract_meta(body, 'og:video:secure_url')
            or _extract_meta(body, 'og:video:url')
            or _extract_meta(body, 'og:video')
            or _extract_meta(body, 'twitter:player:stream')
        )
        img_url = _extract_meta(body, 'og:image') or _extract_meta(body, 'twitter:image')
        sub_m = re.search(r'/(r/[A-Za-z0-9_]+)', path)
        subreddit = sub_m.group(1) if sub_m else 'reddit'

        # Collect gallery images if multiple i.redd.it URLs appear
        gallery_urls: List[str] = []
        for raw_u in re.findall(r'https://(?:i\.redd\.it|preview\.redd\.it)/[^\s"\'<>\\]+', body):
            u = html.unescape(raw_u)
            if u not in gallery_urls and not any(skip in u.lower() for skip in ('avatar', 'icon', 'badge')):
                gallery_urls.append(u)

        if vid_url:
            via = 'reddit_video' if 'v.redd.it/' in vid_url else 'direct'
            return {
                'ok': True,
                'platform': 'reddit',
                'platform_name': 'Reddit',
                'title': title,
                'uploader': subreddit,
                'duration': '',
                'thumbnail': img_url or (gallery_urls[0] if gallery_urls else ''),
                'stream_url': vid_url,
                'url': resolved,
                'is_multi': False,
                'items': [{
                    'id': 'rd_vid_1',
                    'index': 1,
                    'type': 'video',
                    'title': title,
                    'meta': 'MP4',
                    'thumb': img_url or '',
                    'url': vid_url,
                    'ext': 'mp4',
                    'download_via': via,
                    'referer': resolved,
                }],
                'summary': f'{subreddit} • Video (MP4)',
            }

        chosen_imgs = [img_url] if img_url and not img_url.endswith('.ico') else gallery_urls[:12]
        if chosen_imgs:
            items = []
            for idx, u in enumerate(chosen_imgs, start=1):
                ext_m = re.search(r'\.(jpg|jpeg|png|webp|gif)', u, re.IGNORECASE)
                ext = ext_m.group(1).lower() if ext_m else 'jpg'
                items.append({
                    'id': f'rd_{idx}',
                    'index': idx,
                    'type': 'photo',
                    'title': f'{idx:02d} • Foto',
                    'meta': ext.upper(),
                    'thumb': u,
                    'url': u,
                    'ext': ext,
                    'download_via': 'direct',
                    'referer': resolved,
                })
            return {
                'ok': True,
                'platform': 'reddit',
                'platform_name': 'Reddit',
                'title': title,
                'uploader': subreddit,
                'duration': '',
                'thumbnail': items[0]['thumb'],
                'stream_url': '',
                'url': resolved,
                'is_multi': len(items) > 1,
                'items': items,
                'summary': f'{subreddit} • {len(items)} öğeli {"galeri" if len(items) > 1 else "görsel"}',
            }
    return None


def probe_reddit(url: str) -> Optional[Dict[str, Any]]:
    """Inspect a Reddit post/gallery/video using JSON endpoint with rxddit/vxreddit 403-bypass fallback."""
    resolved = url
    if '/s/' in url or 'redd.it/' in url.lower():
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA_REDDIT})
            with urllib.request.urlopen(req, timeout=10) as resp:
                resolved = resp.geturl() or url
        except Exception:
            resolved = resolve_redirect(url)

    parsed = urllib.parse.urlparse(resolved)
    path = parsed.path.rstrip('/')
    if not path:
        return None

    data = None
    for host in ('https://www.reddit.com', 'https://old.reddit.com'):
        json_url = f'{host}{path}.json?raw_json=1'
        try:
            raw = _http_get_text(json_url, headers={'User-Agent': UA_REDDIT, 'Accept': 'application/json'})
            data = json.loads(raw)
            break
        except Exception:
            continue
    if data is None:
        return _probe_reddit_via_proxy(path, resolved)

    post = None
    if isinstance(data, list) and data:
        children = data[0].get('data', {}).get('children', [])
        if children:
            post = children[0].get('data')
    elif isinstance(data, dict):
        children = data.get('data', {}).get('children', [])
        if children:
            post = children[0].get('data')

    if not isinstance(post, dict):
        return None

    # Follow crosspost if present
    cross = post.get('crosspost_parent_list')
    source_post = cross[0] if isinstance(cross, list) and cross else post

    title = (post.get('title') or source_post.get('title') or 'Reddit Gönderisi').strip()
    subreddit = post.get('subreddit_name_prefixed') or f"r/{post.get('subreddit', 'reddit')}"
    author = post.get('author') or 'reddit'
    items: List[Dict[str, Any]] = []

    # 1. Multi-item Gallery
    if source_post.get('is_gallery') and isinstance(source_post.get('media_metadata'), dict):
        meta_map = source_post.get('media_metadata') or {}
        g_items = (source_post.get('gallery_data') or {}).get('items') or []
        ordered_ids = [g.get('media_id') for g in g_items if g.get('media_id')] or list(meta_map.keys())
        for idx, mid in enumerate(ordered_ids, start=1):
            m = meta_map.get(mid)
            if not isinstance(m, dict) or m.get('status') == 'failed':
                continue
            s = m.get('s') or {}
            media_url = s.get('u') or s.get('mp4') or s.get('gif') or ''
            if not media_url:
                continue
            media_url = html.unescape(media_url)
            is_vid = bool(s.get('mp4')) and not s.get('u')
            ext = 'mp4' if is_vid else ('gif' if s.get('gif') and not s.get('u') else 'jpg')
            if 'png' in str(m.get('m', '')).lower():
                ext = 'png'
            elif 'webp' in str(m.get('m', '')).lower():
                ext = 'webp'
            p_list = m.get('p') or []
            thumb = html.unescape(p_list[-1].get('u', '')) if p_list else media_url
            w = s.get('x') or ''
            h = s.get('y') or ''
            dim = f'{w}×{h}' if w and h else ext.upper()
            items.append({
                'id': f'rd_{idx}',
                'index': idx,
                'type': 'video' if is_vid else 'photo',
                'title': f'{idx:02d} • {"Video" if is_vid else "Foto"}',
                'meta': dim,
                'thumb': thumb,
                'url': media_url,
                'ext': ext,
                'download_via': 'direct',
                'referer': resolved,
            })

    # 2. Reddit Video (direct v.redd.it video + audio mux, zero cookies needed!)
    sec_media = source_post.get('secure_media') or source_post.get('media') or {}
    rvid = sec_media.get('reddit_video') if isinstance(sec_media, dict) else None
    if not items and isinstance(rvid, dict):
        dur = format_duration(rvid.get('duration'))
        fallback_stream = html.unescape(rvid.get('fallback_url') or '')
        thumb = ''
        prev_imgs = (source_post.get('preview') or {}).get('images') or []
        if prev_imgs:
            thumb = html.unescape((prev_imgs[0].get('source') or {}).get('url', ''))
        v_items = []
        if fallback_stream:
            v_items.append({
                'id': 'rd_vid_1',
                'index': 1,
                'type': 'video',
                'title': title,
                'meta': dur or 'MP4',
                'thumb': thumb,
                'url': fallback_stream,
                'ext': 'mp4',
                'download_via': 'reddit_video',
                'referer': resolved,
            })
        return {
            'ok': True,
            'platform': 'reddit',
            'platform_name': 'Reddit',
            'title': title,
            'uploader': f'{subreddit} • u/{author}',
            'duration': dur,
            'thumbnail': thumb,
            'stream_url': fallback_stream,
            'url': resolved,
            'is_multi': False,
            'items': v_items,
            'summary': f'{subreddit} • Sesli Video ({dur or "MP4"})',
        }

    # 3. Single direct image (or Reddit preview image)
    post_url = html.unescape(str(source_post.get('url_overridden_by_dest') or source_post.get('url') or ''))
    if not items and re.search(r'\.(jpg|jpeg|png|webp|gif)(\?|$)', post_url, re.IGNORECASE):
        ext_m = re.search(r'\.(jpg|jpeg|png|webp|gif)', post_url, re.IGNORECASE)
        ext = ext_m.group(1).lower() if ext_m else 'jpg'
        items.append({
            'id': 'rd_1',
            'index': 1,
            'type': 'photo',
            'title': '01 • Orijinal Foto',
            'meta': ext.upper(),
            'thumb': post_url,
            'url': post_url,
            'ext': ext,
            'download_via': 'direct',
            'referer': resolved,
        })
    elif not items:
        prev_imgs = (source_post.get('preview') or {}).get('images') or []
        if prev_imgs:
            src_u = html.unescape((prev_imgs[0].get('source') or {}).get('url', ''))
            if src_u:
                items.append({
                    'id': 'rd_1',
                    'index': 1,
                    'type': 'photo',
                    'title': '01 • Orijinal Foto',
                    'meta': 'JPG',
                    'thumb': src_u,
                    'url': src_u,
                    'ext': 'jpg',
                    'download_via': 'direct',
                    'referer': resolved,
                })

    if items:
        return {
            'ok': True,
            'platform': 'reddit',
            'platform_name': 'Reddit',
            'title': title,
            'uploader': f'{subreddit} • u/{author}',
            'duration': '',
            'thumbnail': items[0]['thumb'],
            'stream_url': items[0]['url'] if items[0]['type'] == 'video' else '',
            'url': resolved,
            'is_multi': len(items) > 1,
            'items': items,
            'summary': f'{subreddit} • {len(items)} öğeli {"galeri" if len(items) > 1 else "görsel"}',
        }

    return None


def probe_instagram(url: str) -> Optional[Dict[str, Any]]:
    """Inspect an Instagram Reel/Post/Carousel via embed JSON extractor."""
    m = IG_URL_RE.search(str(url or '').strip())
    if not m:
        return None
    code = m.group(1)
    embed_url = f'https://www.instagram.com/p/{code}/embed/captioned/'
    try:
        body = _http_get_text(embed_url)
    except Exception:
        body = ''

    media = None
    data = _decode_json_after_key(body, r'"gql_data"\s*:')
    if isinstance(data, dict):
        media = data.get('shortcode_media')
    if not isinstance(media, dict):
        media = _decode_json_after_key(body, r'"shortcode_media"\s*:')

    items: List[Dict[str, Any]] = []
    owner = 'instagram'
    caption = ''

    if isinstance(media, dict):
        owner = (media.get('owner') or {}).get('username') or 'instagram'
        edges = ((media.get('edge_media_to_caption') or {}).get('edges') or [])
        if edges:
            caption = str(((edges[0] or {}).get('node') or {}).get('text') or '').strip()

        sidecar = ((media.get('edge_sidecar_to_children') or {}).get('edges') or [])
        nodes = [e.get('node') for e in sidecar if isinstance(e, dict) and isinstance(e.get('node'), dict)]
        if not nodes:
            nodes = [media]

        for idx, node in enumerate(nodes, start=1):
            is_vid = bool(node.get('is_video')) and bool(node.get('video_url'))
            media_url = html.unescape(node.get('video_url') if is_vid else (node.get('display_url') or ''))
            thumb = html.unescape(node.get('display_url') or media_url)
            if not media_url:
                continue
            dims = node.get('dimensions') or {}
            w, h = dims.get('width'), dims.get('height')
            dim_str = f'{w}×{h}' if w and h else ('MP4' if is_vid else 'JPG')
            items.append({
                'id': f'ig_{idx}',
                'index': idx,
                'type': 'video' if is_vid else 'photo',
                'title': f'{idx:02d} • {"Video" if is_vid else "Foto"}',
                'meta': dim_str,
                'thumb': thumb,
                'url': media_url,
                'ext': 'mp4' if is_vid else 'jpg',
                'download_via': 'direct',
                'referer': f'https://www.instagram.com/p/{code}/',
            })

    # HTML fallback when Instagram omits gql_data on photo-only posts (attribute-order agnostic)
    if not items and body:
        pic_url = ''
        for tag in re.findall(r'<img\b[^>]+>', body, re.IGNORECASE):
            if 'EmbeddedMediaImage' in tag or 'cdninstagram' in tag or 'fbcdn' in tag:
                if 'profile_pic' in tag.lower() or 's150x150' in tag.lower():
                    continue
                sm = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, re.IGNORECASE)
                if sm:
                    pic_url = html.unescape(sm.group(1))
                    break
        if pic_url:
            u_m = re.search(r'class="UsernameText"[^>]*>([^<]+)<', body)
            if u_m:
                owner = u_m.group(1).strip()
            items.append({
                'id': 'ig_1', 'index': 1, 'type': 'photo', 'title': '01 • Foto', 'meta': 'JPG',
                'thumb': pic_url, 'url': pic_url, 'ext': 'jpg', 'download_via': 'direct',
                'referer': f'https://www.instagram.com/p/{code}/',
            })

    # Embed proxy fallback (eeinstagram / kkinstagram / ddinstagram) with Discordbot UA
    if not items:
        for host in ('https://www.eeinstagram.com', 'https://www.kkinstagram.com', 'https://www.ddinstagram.com'):
            try:
                p_body = _http_get_text(f'{host}/p/{code}/', headers={'User-Agent': UA_EMBED_BOT, 'Accept': 'text/html'}, timeout=10)
                og_title = _extract_meta(p_body, 'og:title') or _extract_meta(p_body, 'twitter:title')
                og_vid = _extract_meta(p_body, 'og:video:secure_url') or _extract_meta(p_body, 'og:video')
                og_img = _extract_meta(p_body, 'og:image') or _extract_meta(p_body, 'twitter:image')
                if og_vid and og_vid.startswith('/'):
                    og_vid = urllib.parse.urljoin(host, og_vid)
                if og_img and og_img.startswith('/'):
                    og_img = urllib.parse.urljoin(host, og_img)
                if og_title and not caption:
                    caption = og_title
                if og_vid:
                    items.append({
                        'id': 'ig_1', 'index': 1, 'type': 'video', 'title': '01 • Video', 'meta': 'MP4',
                        'thumb': og_img or og_vid, 'url': og_vid, 'ext': 'mp4', 'download_via': 'direct',
                        'referer': f'https://www.instagram.com/p/{code}/',
                    })
                    break
                if og_img and not og_img.endswith('.ico'):
                    items.append({
                        'id': 'ig_1', 'index': 1, 'type': 'photo', 'title': '01 • Foto', 'meta': 'JPG',
                        'thumb': og_img, 'url': og_img, 'ext': 'jpg', 'download_via': 'direct',
                        'referer': f'https://www.instagram.com/p/{code}/',
                    })
                    break
            except Exception:
                continue

    # Direct Instagram /media/?size=l image fallback (returns full-res JPEG directly)
    if not items:
        media_img = f'https://www.instagram.com/p/{code}/media/?size=l'
        try:
            req_m = urllib.request.Request(media_img, headers={'User-Agent': UA_DESKTOP})
            with urllib.request.urlopen(req_m, timeout=10) as resp_m:
                ctype = (resp_m.headers.get('Content-Type') or '').lower()
                final_u = resp_m.geturl() or media_img
                if 'image/' in ctype:
                    items.append({
                        'id': 'ig_1', 'index': 1, 'type': 'photo', 'title': '01 • Foto', 'meta': 'JPG',
                        'thumb': final_u, 'url': final_u, 'ext': 'jpg', 'download_via': 'direct',
                        'referer': f'https://www.instagram.com/p/{code}/',
                    })
        except Exception:
            pass

    if not items:
        return None

    # For /reel/ or /tv/ URLs, never return only a cover photo — let yt-dlp extract the actual HD video!
    is_reel_url = bool(re.search(r'/(?:reel|reels|tv)/', str(url or ''), re.IGNORECASE))
    if is_reel_url and not any(it.get('type') == 'video' for it in items):
        return None

    clean_cap = '' if any(g in caption.lower() for g in ('fix instagram', 'eeinstagram', 'ddinstagram', 'kkinstagram')) else caption
    title_line = clean_cap.splitlines()[0][:80] if clean_cap else f'Instagram @{owner}'
    first_vid = next((it['url'] for it in items if it['type'] == 'video'), '')
    return {
        'ok': True,
        'platform': 'instagram',
        'platform_name': 'Instagram',
        'title': title_line,
        'uploader': f'@{owner}',
        'duration': '',
        'thumbnail': items[0]['thumb'],
        'stream_url': first_vid,
        'url': f'https://www.instagram.com/p/{code}/',
        'is_multi': len(items) > 1,
        'items': items,
        'summary': f'@{owner} • {len(items)} öğeli {"karusel" if len(items) > 1 else ("video" if items[0]["type"] == "video" else "fotoğraf")}',
    }


def probe_ytdlp(
    url: str,
    platform_key: str,
    cookies_browser: str = '',
    ffmpeg_location: Optional[str] = None,
) -> Dict[str, Any]:
    """Generic fast probe using yt-dlp (supports YouTube, YT Music, SoundCloud, X, TikTok, 1000+ sites)."""
    meta = PLATFORM_META.get(platform_key, PLATFORM_META['universal'])
    opts: Dict[str, Any] = {
        'quiet': True,
        'no_warnings': True,
        'no_color': True,
        'extract_flat': 'in_playlist',
        'skip_download': True,
        'socket_timeout': 15,
    }
    if cookies_browser:
        opts['cookiesfrombrowser'] = (cookies_browser,)
    if ffmpeg_location:
        opts['ffmpeg_location'] = ffmpeg_location

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not isinstance(info, dict):
        raise ValueError('Medya bilgisi alınamadı.')

    entries = info.get('entries')
    if isinstance(entries, list) and len(entries) > 1:
        items: List[Dict[str, Any]] = []
        for idx, entry in enumerate(entries[:100], start=1):
            if not isinstance(entry, dict):
                continue
            e_url = entry.get('webpage_url') or entry.get('url') or ''
            if e_url and not str(e_url).startswith('http') and platform_key in ('youtube', 'ytmusic'):
                base = 'https://music.youtube.com/watch?v=' if platform_key == 'ytmusic' else 'https://www.youtube.com/watch?v='
                e_url = base + str(e_url)
            if not e_url:
                continue
            thumb = entry.get('thumbnail') or ''
            if not thumb and isinstance(entry.get('thumbnails'), list) and entry['thumbnails']:
                thumb = entry['thumbnails'][-1].get('url', '')
            dur = format_duration(entry.get('duration'))
            is_audio_only = platform_key in ('ytmusic', 'soundcloud')
            items.append({
                'id': f'pl_{idx}',
                'index': idx,
                'type': 'audio' if is_audio_only else 'video',
                'title': str(entry.get('title') or f'Öğe {idx}'),
                'meta': dur or (entry.get('uploader') or meta['name']),
                'thumb': thumb,
                'url': e_url,
                'ext': 'mp3' if is_audio_only else 'mp4',
                'download_via': 'ytdlp',
            })
        if items:
            return {
                'ok': True,
                'platform': meta['key'],
                'platform_name': meta['name'],
                'title': str(info.get('title') or f"{meta['name']} Listesi"),
                'uploader': str(info.get('uploader') or info.get('channel') or meta['name']),
                'duration': '',
                'thumbnail': items[0]['thumb'] or str(info.get('thumbnail') or ''),
                'stream_url': '',
                'url': url,
                'is_multi': True,
                'items': items,
                'summary': f"{meta['name']} • {len(items)} öğeli liste",
            }

    # Single item
    target = entries[0] if isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict) else info
    title = str(target.get('title') or 'Medya')
    raw_up = str(target.get('uploader') or target.get('channel') or target.get('artist') or target.get('uploader_id') or '').strip()
    uploader = raw_up if re.search(r'[A-Za-z0-9ÇĞİÖŞÜçğıöşü]', raw_up) else ''
    dur = format_duration(target.get('duration'))
    thumb = str(target.get('thumbnail') or '')
    if not thumb and isinstance(target.get('thumbnails'), list) and target['thumbnails']:
        thumb = str(target['thumbnails'][-1].get('url') or '')

    stream_url = ''
    fmts = target.get('formats') or []
    # Prefer H.264 (avc1) progressive MP4 with audio so WebView2 <video> plays smoothly
    for prefer_h264 in (True, False):
        if stream_url:
            break
        for f in reversed(fmts):
            if not isinstance(f, dict):
                continue
            u = str(f.get('url') or '')
            if not u.startswith('http') or '.m3u8' in u or 'manifest' in u:
                continue
            if f.get('ext') == 'mp4' and f.get('vcodec') not in (None, 'none') and f.get('acodec') not in (None, 'none'):
                if prefer_h264 and 'avc' not in str(f.get('vcodec') or '').lower():
                    continue
                stream_url = u
                break
    # Audio-only stream fallback (YT Music / SoundCloud preview)
    if not stream_url:
        for f in reversed(fmts):
            if not isinstance(f, dict):
                continue
            u = str(f.get('url') or '')
            if not u.startswith('http') or '.m3u8' in u or 'manifest' in u:
                continue
            if f.get('acodec') not in (None, 'none') and f.get('ext') in ('m4a', 'mp3', 'webm', 'ogg', 'opus'):
                stream_url = u
                break
    if not stream_url:
        cand_u = str(target.get('url') or '')
        if cand_u.startswith('http') and '.m3u8' not in cand_u and 'manifest' not in cand_u:
            stream_url = cand_u

    summary_parts = [x for x in (uploader, dur or meta['name']) if x]
    return {
        'ok': True,
        'platform': meta['key'],
        'platform_name': meta['name'],
        'title': title,
        'uploader': uploader or meta['name'],
        'duration': dur,
        'thumbnail': thumb,
        'stream_url': stream_url,
        'url': url,
        'is_multi': False,
        'items': [],
        'summary': ' • '.join(summary_parts),
    }


ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')


def strip_ansi(text: Any) -> str:
    return ANSI_RE.sub('', str(text or '')).strip()


def friendly_error(err: Any) -> str:
    raw = strip_ansi(err)
    low = raw.lower()
    if 'unsupported url' in low:
        return 'Bu sayfada indirilebilir video veya görsel bulunamadı.'
    if 'connectionreseterror' in low or 'connection aborted' in low or 'timed out' in low:
        return 'Site bağlantıyı reddetti veya zaman aşımına uğradı.'
    if 'private' in low or 'login required' in low or 'cookies' in low:
        return 'Bu içerik gizli hesap, yaş sınırı veya giriş gerektiriyor.'
    return raw


_SKIP_IMG_RE = re.compile(
    r'(?:logo|icon|favicon|avatar|sprite|emoji|badge|banner|ads?|pixel|tracker|blank|loader|spinner|thumb_small|1x1|\.svg(?:\?|$)|\.ico(?:\?|$))',
    re.IGNORECASE,
)


def probe_webpage_images(url: str, max_items: int = 80) -> Optional[Dict[str, Any]]:
    """Fallback scraper for manga chapters, galleries, and blogs when yt-dlp finds no video."""
    try:
        body = _http_get_text(url, headers={'Referer': url}, timeout=12)
    except Exception:
        return None

    t_match = re.search(r'<title[^>]*>(.*?)</title>', body, re.IGNORECASE | re.DOTALL)
    page_title = html.unescape(re.sub(r'\s+', ' ', t_match.group(1)).strip()) if t_match else 'Web Görselleri'

    candidates: List[str] = []
    # Scan img tags (data-src / data-lazy-src / data-original / src)
    for tag in re.findall(r'<img\b[^>]+>', body, re.IGNORECASE):
        for attr in ('data-src', 'data-lazy-src', 'data-original', 'data-url', 'src'):
            m = re.search(rf'\b{attr}\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
            if m:
                raw_u = html.unescape(m.group(1).strip())
                if raw_u and not raw_u.startswith('data:'):
                    candidates.append(urllib.parse.urljoin(url, raw_u))
                    break

    # Also check og:image
    for m in re.finditer(r'property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', body, re.IGNORECASE):
        raw_u = html.unescape(m.group(1).strip())
        if raw_u and not raw_u.startswith('data:'):
            candidates.append(urllib.parse.urljoin(url, raw_u))

    seen = set()
    items: List[Dict[str, Any]] = []
    for u in candidates:
        if not u.startswith(('http://', 'https://')):
            continue
        if u in seen or _SKIP_IMG_RE.search(u):
            continue
        if not re.search(r'\.(jpg|jpeg|png|webp|gif)(\?|$|&)', u, re.IGNORECASE):
            continue
        seen.add(u)
        ext_m = re.search(r'\.(jpg|jpeg|png|webp|gif)', u, re.IGNORECASE)
        ext = ext_m.group(1).lower() if ext_m else 'jpg'
        idx = len(items) + 1
        items.append({
            'id': f'web_{idx}',
            'index': idx,
            'type': 'photo',
            'title': f'{idx:02d} • Sayfa Görseli',
            'meta': ext.upper(),
            'thumb': u,
            'url': u,
            'ext': ext,
            'referer': url,
            'download_via': 'direct',
        })
        if len(items) >= max_items:
            break

    if not items:
        return None

    host = urllib.parse.urlparse(url).netloc.replace('www.', '')
    return {
        'ok': True,
        'platform': 'universal',
        'platform_name': 'Evrensel',
        'title': page_title,
        'uploader': host,
        'duration': '',
        'thumbnail': items[0]['thumb'],
        'stream_url': '',
        'url': url,
        'is_multi': len(items) > 1,
        'items': items,
        'summary': f'{host} • {len(items)} sayfa görseli bulundu',
    }


def probe_twitter(url: str) -> Optional[Dict[str, Any]]:
    """Inspect X / Twitter photos, carousels, videos and GIFs via FxTwitter public API (no login needed)."""
    m = re.search(r'https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/status/(\d+)', url, re.IGNORECASE)
    if not m:
        return None
    user, tid = m.group(1), m.group(2)
    try:
        raw = _http_get_text(
            f'https://api.fxtwitter.com/{user}/status/{tid}',
            headers={'User-Agent': UA_DESKTOP, 'Accept': 'application/json'},
            timeout=10,
        )
        data = json.loads(raw)
    except Exception:
        return None

    tw = data.get('tweet') if isinstance(data, dict) else None
    if not isinstance(tw, dict):
        return None

    media = tw.get('media') or {}
    photos = media.get('photos') or []
    videos = media.get('videos') or []
    items: List[Dict[str, Any]] = []

    for idx, p in enumerate(photos, start=1):
        u = str(p.get('url') or '').strip()
        if not u:
            continue
        ext = 'png' if '.png' in u.lower() else 'jpg'
        items.append({
            'id': f'x_p_{idx}', 'index': idx, 'type': 'photo',
            'title': f'{idx:02d} • X Foto', 'meta': ext.upper(),
            'thumb': u, 'url': u, 'ext': ext, 'download_via': 'direct', 'referer': url,
        })

    for idx, v in enumerate(videos, start=len(items) + 1):
        u = str(v.get('url') or '').strip()
        if not u:
            continue
        vtype = str(v.get('type') or 'video').lower()
        items.append({
            'id': f'x_v_{idx}', 'index': idx, 'type': 'video',
            'title': f'{idx:02d} • X {"GIF" if vtype == "gif" else "Video"}',
            'meta': 'GIF/MP4' if vtype == 'gif' else 'MP4',
            'thumb': str(v.get('thumbnail_url') or ''),
            'url': u, 'ext': 'mp4', 'download_via': 'direct', 'referer': url,
        })

    if not items:
        return None

    author = (tw.get('author') or {}).get('screen_name') or user
    text = str(tw.get('text') or '').strip().splitlines()[0][:80] if tw.get('text') else f'X @{author}'
    first_vid = next((it['url'] for it in items if it['type'] == 'video'), '')
    return {
        'ok': True,
        'platform': 'twitter',
        'platform_name': 'X / Twitter',
        'title': text,
        'uploader': f'@{author}',
        'duration': '',
        'thumbnail': items[0]['thumb'] or items[0]['url'],
        'stream_url': first_vid,
        'url': url,
        'is_multi': len(items) > 1,
        'items': items,
        'summary': f'@{author} • {len(items)} öğe',
    }


def probe_tiktok_slideshow(url: str) -> Optional[Dict[str, Any]]:
    """Inspect TikTok photo slideshows (and no-watermark fallback) via public TikWM JSON."""
    try:
        q = urllib.parse.urlencode({'url': url})
        raw = _http_get_text(
            f'https://www.tikwm.com/api/?{q}',
            headers={'User-Agent': UA_DESKTOP, 'Accept': 'application/json'},
            timeout=10,
        )
        data = json.loads(raw)
    except Exception:
        return None

    d = data.get('data') if isinstance(data, dict) else None
    if not isinstance(d, dict):
        return None

    images = d.get('images') or []
    if not images:
        return None

    author = (d.get('author') or {}).get('unique_id') or 'tiktok'
    title = str(d.get('title') or f'TikTok @{author}').strip()[:80]
    items: List[Dict[str, Any]] = []
    for idx, img_u in enumerate(images, start=1):
        u = str(img_u or '').strip()
        if not u:
            continue
        items.append({
            'id': f'tt_{idx}', 'index': idx, 'type': 'photo',
            'title': f'{idx:02d} • Slayt Foto', 'meta': 'JPG',
            'thumb': u, 'url': u, 'ext': 'jpg', 'download_via': 'direct', 'referer': url,
        })
    if not items:
        return None

    return {
        'ok': True,
        'platform': 'tiktok',
        'platform_name': 'TikTok',
        'title': title,
        'uploader': f'@{author}',
        'duration': '',
        'thumbnail': items[0]['thumb'],
        'stream_url': '',
        'url': url,
        'is_multi': len(items) > 1,
        'items': items,
        'summary': f'@{author} • {len(items)} fotoğraflı slayt',
    }


def probe_media(
    url: str,
    cookies_browser: str = '',
    ffmpeg_location: Optional[str] = None,
) -> Dict[str, Any]:
    """Master probe dispatcher."""
    clean_url = extract_first_url(url)
    plat = detect_platform(clean_url)
    key = plat['key']

    if key == 'reddit':
        res = probe_reddit(clean_url)
        if res:
            return res

    if key == 'instagram':
        res = probe_instagram(clean_url)
        if res:
            return res

    if key == 'twitter':
        res = probe_twitter(clean_url)
        if res:
            return res

    try:
        return probe_ytdlp(clean_url, key, cookies_browser=cookies_browser, ffmpeg_location=ffmpeg_location)
    except Exception as exc:
        if key == 'tiktok':
            tt_res = probe_tiktok_slideshow(clean_url)
            if tt_res:
                return tt_res
        # Fallback: scan webpage for high-res images (manga chapters, blogs, galleries)
        img_res = probe_webpage_images(clean_url)
        if img_res:
            return img_res
        return {
            'ok': False,
            'platform': key,
            'platform_name': plat['name'],
            'error': friendly_error(exc),
            'url': clean_url,
            'is_multi': False,
            'items': [],
        }


def _search_ytmusic_api(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Query YouTube Music WEB_REMIX API for clean song results."""
    endpoint = 'https://music.youtube.com/youtubei/v1/search?prettyPrint=false'
    payload = {
        'context': {
            'client': {
                'clientName': 'WEB_REMIX',
                'clientVersion': '1.20241201.01.00',
                'hl': 'tr',
                'gl': 'TR',
            }
        },
        'query': query,
        'params': 'EgWKAQIIAWoKEAMQBBAJEAoQBQ%3D%3D',  # Songs filter
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'User-Agent': UA_DESKTOP,
            'Content-Type': 'application/json',
            'Origin': 'https://music.youtube.com',
            'Referer': 'https://music.youtube.com/',
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode('utf-8', errors='replace'))

    results: List[Dict[str, Any]] = []

    def walk(node: Any):
        if len(results) >= limit:
            return
        if isinstance(node, dict):
            if 'musicResponsiveListItemRenderer' in node:
                item = node['musicResponsiveListItemRenderer']
                vid_id = None
                ov = item.get('overlay', {}).get('musicItemThumbnailOverlayRenderer', {}).get('content', {})
                vid_id = (
                    ov.get('musicPlayButtonRenderer', {})
                    .get('playNavigationEndpoint', {})
                    .get('watchEndpoint', {})
                    .get('videoId')
                )
                if not vid_id:
                    vid_id = item.get('playlistItemData', {}).get('videoId')
                if vid_id:
                    cols = item.get('flexColumns') or []
                    title_runs = (
                        cols[0].get('musicResponsiveListItemFlexColumnRenderer', {}).get('text', {}).get('runs', [])
                        if len(cols) > 0 else []
                    )
                    sub_runs = (
                        cols[1].get('musicResponsiveListItemFlexColumnRenderer', {}).get('text', {}).get('runs', [])
                        if len(cols) > 1 else []
                    )
                    title = ''.join(r.get('text', '') for r in title_runs).strip()
                    sub_text = ''.join(r.get('text', '') for r in sub_runs).strip()
                    thumbs = (
                        item.get('thumbnail', {})
                        .get('musicThumbnailRenderer', {})
                        .get('thumbnail', {})
                        .get('thumbnails', [])
                    )
                    thumb = thumbs[-1].get('url', '') if thumbs else ''
                    if title:
                        results.append({
                            'id': vid_id,
                            'source': 'ytmusic',
                            'title': title,
                            'meta': sub_text or 'YT Music',
                            'duration': '',
                            'thumb': thumb,
                            'url': f'https://music.youtube.com/watch?v={vid_id}',
                        })
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return results


def search_media(source: str, query: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Multi-source search for YouTube, YT Music, and SoundCloud."""
    q = str(query or '').strip()
    if not q:
        return []
    src = str(source or 'youtube').lower()

    if src == 'ytmusic':
        try:
            res = _search_ytmusic_api(q, limit=limit)
            if res:
                return res
        except Exception:
            pass
        # Fallback via ytsearch
        prefix = f'ytsearch{limit}:{q} official audio'
    elif src == 'soundcloud':
        prefix = f'scsearch{limit}:{q}'
    else:
        src = 'youtube'
        prefix = f'ytsearch{limit}:{q}'

    opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'skip_download': True,
        'socket_timeout': 12,
    }
    items: List[Dict[str, Any]] = []
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(prefix, download=False)
        for entry in (info.get('entries') or [])[:limit]:
            if not isinstance(entry, dict):
                continue
            eid = entry.get('id') or ''
            url = entry.get('webpage_url') or entry.get('url') or ''
            if src == 'youtube' and eid and not str(url).startswith('http'):
                url = f'https://www.youtube.com/watch?v={eid}'
            elif src == 'ytmusic' and eid:
                url = f'https://music.youtube.com/watch?v={eid}'
            if not url:
                continue
            thumb = entry.get('thumbnail') or ''
            if not thumb and isinstance(entry.get('thumbnails'), list) and entry['thumbnails']:
                thumb = entry['thumbnails'][-1].get('url', '')
            if not thumb and src in ('youtube', 'ytmusic') and eid:
                thumb = f'https://i.ytimg.com/vi/{eid}/hqdefault.jpg'
            dur = format_duration(entry.get('duration'))
            uploader = entry.get('uploader') or entry.get('channel') or src.upper()
            meta_parts = [str(uploader)]
            if dur:
                meta_parts.append(dur)
            items.append({
                'id': str(eid or len(items)),
                'source': src,
                'title': str(entry.get('title') or 'Medya'),
                'meta': ' • '.join(meta_parts),
                'duration': dur,
                'thumb': thumb,
                'url': url,
            })
    return items
