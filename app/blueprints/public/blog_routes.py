from __future__ import annotations

import base64
import binascii
import hmac
import re
from functools import wraps
from pathlib import Path

from flask import current_app, request
from flask_smorest import Blueprint

from app.extensions import db, limiter
from app.models.blog_post import BlogPost
from app.schemas.admin import BlogIngestSchema
from app.services.audit_service import log_audit_action
from app.services.media_service import delete_image, save_image
from app.utils.response import envelope
from app.utils.urls import public_api_base

blp = Blueprint('public-blog', __name__, description='Public blog posts')


def _cover_image_url(p: BlogPost) -> str | None:
    if p.cover_image_file_id:
        return f"{public_api_base()}/media/blog/{p.cover_image_file_id}"
    return p.cover_image_url or None


def _serialize(p: BlogPost) -> dict:
    return {
        'id': p.id,
        'title': p.title,
        'slug': p.slug,
        'excerpt': p.excerpt,
        'body': p.body,
        'author_name': p.author_name,
        'tags': p.tags or [],
        'cover_image_url': _cover_image_url(p),
        'published_at': p.published_at.isoformat() if p.published_at else None,
        'updated_at': p.updated_at.isoformat(),
    }


@blp.route('/blog', methods=['GET'])
def list_blog_posts():
    posts = (
        BlogPost.query.filter_by(status='published')
        .order_by(BlogPost.published_at.desc())
        .all()
    )
    return envelope(data=[_serialize(p) for p in posts], status=200)


@blp.route('/blog/<string:slug>', methods=['GET'])
def get_blog_post(slug: str):
    post = BlogPost.query.filter_by(slug=slug, status='published').first()
    if not post:
        return envelope(error={'code': 'not_found', 'message': 'Blog post not found', 'details': None}, status=404)
    return envelope(data=_serialize(post), status=200)


# ── Ingest (automation) ───────────────────────────────────────────────────────
# Lets a trusted integration (n8n, a content agent, ...) submit a post without
# an admin's Microsoft session. Callers authenticate with the BLOG_INGEST_API_KEY
# shared secret in X-API-Key. The post is ALWAYS stored as a draft: nothing an
# automated caller sends can go live until an admin reviews and publishes it
# through the admin UI (PATCH /admin/blog/:id).

def _ingest_key_required(fn):
    """Checked before body validation, so callers without the key get a bare
    401 and learn nothing about the schema. Same answer whether the key is
    wrong or the feature is disabled (BLOG_INGEST_API_KEY empty)."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        expected = current_app.config.get('BLOG_INGEST_API_KEY') or ''
        supplied = request.headers.get('X-API-Key', '')
        if not expected or not hmac.compare_digest(supplied, expected):
            return envelope(error={'code': 'unauthorized', 'message': 'Invalid API key', 'details': None}, status=401)
        return fn(*args, **kwargs)
    return wrapper


_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_DATA_URL_RE = re.compile(r'^data:image/(jpeg|jpg|png|webp|gif);base64,', re.I)
_MAGIC = ((b'\xff\xd8\xff', '.jpg'), (b'\x89PNG\r\n\x1a\n', '.png'), (b'GIF8', '.gif'))


def _sniff_ext(data: bytes) -> str | None:
    for magic, ext in _MAGIC:
        if data.startswith(magic):
            return ext
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return None


def _store_cover(post: BlogPost, data: bytes) -> str | None:
    """Validate + encrypt-store image bytes as the post's cover. Returns an
    error code, or None on success."""
    if len(data) > _MAX_IMAGE_BYTES:
        return 'file_too_large'
    ext = _sniff_ext(data)
    if not ext:
        return 'invalid_type'
    try:
        file_name = save_image(data, ext)
    except ValueError:
        return 'invalid_image'
    if post.cover_image_file_id:
        delete_image(post.cover_image_file_id)
    post.cover_image_file_id = file_name
    post.cover_image_url = None
    return None


_IMAGE_ERRORS = {
    'file_too_large': (413, 'Image must be under 8 MB.'),
    'invalid_type':   (422, 'Image must be JPG, PNG, WebP, or GIF.'),
    'invalid_image':  (422, 'The file is not a valid image (or is too large to process).'),
    'bad_base64':     (422, 'cover_image_base64 is not valid base64.'),
}


def _image_error(code: str):
    status, message = _IMAGE_ERRORS[code]
    return envelope(error={'code': code, 'message': message, 'details': None}, status=status)


def _decode_base64_image(value: str) -> bytes | None:
    value = _DATA_URL_RE.sub('', value.strip(), count=1)
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


@blp.route('/blog/ingest', methods=['POST'])
@limiter.limit('30/hour')
@_ingest_key_required
@blp.arguments(BlogIngestSchema)
def ingest_blog_post(payload):
    image_bytes = None
    if payload.get('cover_image_base64'):
        image_bytes = _decode_base64_image(payload['cover_image_base64'])
        if image_bytes is None:
            return _image_error('bad_base64')

    from app.blueprints.admin.routes import _slugify, _unique_slug

    post = BlogPost(
        title=payload['title'],
        slug=_unique_slug(_slugify(payload.get('slug') or payload['title'])),
        excerpt=payload.get('excerpt'),
        body=payload['body'],
        author_name=payload.get('author_name'),
        tags=payload.get('tags') or [],
        cover_image_url=payload.get('cover_image_url'),
        status='draft',
        published_at=None,
    )
    if image_bytes is not None:
        err = _store_cover(post, image_bytes)
        if err:
            return _image_error(err)
    db.session.add(post)
    db.session.commit()
    log_audit_action(actor_user_id='blog-ingest-api', action='ingest_create_blog_post', entity='blog_post', entity_id=post.id, ip=request.remote_addr)
    return envelope(data={'id': post.id, 'slug': post.slug, 'status': post.status, 'cover_image_url': _cover_image_url(post)}, status=201)


@blp.route('/blog/ingest/<string:post_id>/image', methods=['POST'])
@limiter.limit('30/hour')
@_ingest_key_required
def ingest_blog_cover_image(post_id: str):
    """multipart/form-data with field `image`. Only draft posts can be
    changed this way, so automation can't alter a post an admin has published."""
    post = db.session.get(BlogPost, post_id)
    if not post or post.status != 'draft':
        return envelope(error={'code': 'not_found', 'message': 'Draft blog post not found', 'details': None}, status=404)
    upload = request.files.get('image')
    if not upload or not upload.filename:
        return envelope(error={'code': 'no_file', 'message': 'No image file provided (multipart field "image").', 'details': None}, status=400)
    if Path(upload.filename).suffix.lower() not in _IMAGE_EXTS:
        return _image_error('invalid_type')
    err = _store_cover(post, upload.read(_MAX_IMAGE_BYTES + 1))
    if err:
        return _image_error(err)
    db.session.commit()
    log_audit_action(actor_user_id='blog-ingest-api', action='ingest_upload_blog_cover_image', entity='blog_post', entity_id=post.id, ip=request.remote_addr)
    return envelope(data={'id': post.id, 'slug': post.slug, 'status': post.status, 'cover_image_url': _cover_image_url(post)}, status=200)
