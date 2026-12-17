from __future__ import annotations

import hmac
from functools import wraps

from flask import current_app, request
from flask_smorest import Blueprint

from app.extensions import db, limiter
from app.models.blog_post import BlogPost
from app.schemas.admin import BlogIngestSchema
from app.services.audit_service import log_audit_action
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


@blp.route('/blog/ingest', methods=['POST'])
@limiter.limit('30/hour')
@_ingest_key_required
@blp.arguments(BlogIngestSchema)
def ingest_blog_post(payload):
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
    db.session.add(post)
    db.session.commit()
    log_audit_action(actor_user_id='blog-ingest-api', action='ingest_create_blog_post', entity='blog_post', entity_id=post.id, ip=request.remote_addr)
    return envelope(data={'id': post.id, 'slug': post.slug, 'status': post.status}, status=201)
