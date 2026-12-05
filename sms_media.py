"""Private, bounded Twilio image retrieval for the approved owner's MMS."""
import base64
import io
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urljoin

import requests
from PIL import Image, ImageOps

MAX_BYTES = 5 * 1024 * 1024
MESSAGE_SID_PATTERN = r'(?:SM|MM)[0-9a-fA-F]{32}'
Image.MAX_IMAGE_PIXELS = 20_000_000


def download_image(url, account, token, sid, cache_dir):
    if not re.fullmatch(MESSAGE_SID_PATTERN, sid):
        raise ValueError('Invalid Twilio message SID')
    parsed = urlsplit(url)
    expected = f'/2010-04-01/Accounts/{account}/Messages/{sid}/Media/'
    if (parsed.scheme != 'https' or parsed.hostname != 'api.twilio.com' or parsed.port not in (None, 443)
            or parsed.username or not parsed.path.startswith(expected)
            or not re.fullmatch(r'ME[0-9a-fA-F]{32}', parsed.path[len(expected):])):
        raise ValueError('Invalid Twilio media URL')
    for attempt in range(4):
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        if parsed.scheme != 'https' or parsed.username or parsed.port not in (None, 443) or not (
                host == 'api.twilio.com' or host.endswith('.twiliocdn.com') or host.endswith('.amazonaws.com')):
            raise ValueError('Invalid media redirect')
        auth = (account, token) if host == 'api.twilio.com' else None
        with requests.get(url, auth=auth, timeout=(5, 25), stream=True, allow_redirects=False) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                url = urljoin(url, response.headers['Location'])
                continue
            response.raise_for_status()
            if int(response.headers.get('Content-Length', '0')) > MAX_BYTES:
                raise ValueError('Image too large')
            payload = bytearray()
            for chunk in response.iter_content(65536):
                payload.extend(chunk)
                if len(payload) > MAX_BYTES:
                    raise ValueError('Image too large')
            break
    else:
        raise ValueError('Too many media redirects')
    # Decode before using, resize for bounded local inference, and remove metadata.
    with Image.open(io.BytesIO(payload)) as image:
        # iPhone HDR/depth photos can be JPEG-compatible MPO containers. Use
        # the primary visible frame, then flatten to ordinary metadata-free JPEG.
        if image.format not in {'JPEG', 'MPO', 'PNG', 'WEBP'}:
            raise ValueError('Unsupported image type')
        image.seek(0)
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError('Image dimensions too large')
        image = ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((1280, 1280))
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=85)
    root = Path(cache_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / (sid + '.jpg')
    fd = os.open(str(path), os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(output.getvalue())
    return str(path)


def image_data_uri(path, cache_dir):
    path, root = Path(path).resolve(), Path(cache_dir).resolve()
    if path.parent != root or not re.fullmatch(MESSAGE_SID_PATTERN + r'\.jpg', path.name):
        raise ValueError('Invalid private image path')
    payload = path.read_bytes()
    if len(payload) > MAX_BYTES:
        raise ValueError('Cached image too large')
    return 'data:image/jpeg;base64,' + base64.b64encode(payload).decode()


def remove_image(path, cache_dir):
    if path:
        path, root = Path(path).resolve(), Path(cache_dir).resolve()
        if path.parent == root and re.fullmatch(MESSAGE_SID_PATTERN + r'\.jpg', path.name):
            path.unlink(missing_ok=True)
