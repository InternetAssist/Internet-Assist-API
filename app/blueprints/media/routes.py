from __future__ import annotations

import re

from flask import Blueprint, Response, abort, request

from app.services.media_service import load_image, load_image_webp

blp = Blueprint('media', __name__)

# Stored image names are a random token plus an image extension. Anything
# else -- '/', '..', backslashes, drive letters, UNC paths -- is refused, so
# the name can never leave the media folder on any OS.
_IMAGE_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}\.(?:jpe?g|png|webp|gif)', re.IGNORECASE)


def _image_response(file_name: str):
    if not _IMAGE_NAME.fullmatch(file_name):
        abort(400)
    # Browsers that accept WebP get a much smaller copy of PNG/JPEG images.
    if 'image/webp' in request.headers.get('Accept', ''):
        webp = load_image_webp(file_name)
        if webp:
            return Response(webp, status=200, headers={
                'Content-Type': 'image/webp',
                'Cache-Control': 'public, max-age=86400',
                'Content-Length': str(len(webp)),
                'Vary': 'Accept',
            })
    result = load_image(file_name)
    if result is None:
        abort(404)
    data, content_type = result
    return Response(data, status=200, headers={
        'Content-Type': content_type,
        'Cache-Control': 'public, max-age=86400',
        'Content-Length': str(len(data)),
        'Vary': 'Accept',
    })


@blp.route('/media/projects/<path:file_name>')
def serve_project_image(file_name: str):
    """Decrypt and stream a project image. Public - no auth required."""
    return _image_response(file_name)


@blp.route('/media/blog/<path:file_name>')
def serve_blog_image(file_name: str):
    """Decrypt and stream a blog cover image. Public - no auth required."""
    return _image_response(file_name)
