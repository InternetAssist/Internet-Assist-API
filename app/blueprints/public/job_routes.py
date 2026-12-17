from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from datetime import datetime, timedelta, timezone

from flask import current_app, request
from sqlalchemy import or_

log = logging.getLogger(__name__)
from flask_smorest import Blueprint
from werkzeug.utils import secure_filename

_ALLOWED_CV_EXTENSIONS = {'.pdf', '.doc', '.docx'}
# File signatures: the bytes must really be the type the extension claims
# (the CV is attached to an internal email and opened by staff).
_CV_SIGNATURES = {
    '.pdf':  (b'%PDF-',),
    '.doc':  (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    '.docx': (b'PK\x03\x04',),
}

from app.extensions import db, limiter
from app.models.job_application import JobApplication
from app.schemas.public import JobApplicationFormSchema
from app.services.audit_service import log_audit_action
from app.services.email_service import send_ticket_with_attachments, send_confirmation
from app.services.media_service import save_document, load_document
from app.services.recaptcha_service import BOT, VERIFIED, recaptcha_verdict
from app.services.spam_signals_service import has_excessive_links, is_tor_exit_node
from app.utils.response import envelope, error_envelope

blp = Blueprint('public-jobs', __name__, description='Job applications')


@blp.route('/job-applications', methods=['POST'])
@blp.arguments(JobApplicationFormSchema, location='form')
@limiter.limit('5/minute')
def create_job(payload):
    origin = request.headers.get('Origin') or request.headers.get('Referer')
    verdict = recaptcha_verdict(payload.get('recaptcha_token'), request.remote_addr, origin)
    is_spam = (
        payload.get('website')
        or verdict == BOT
        or is_tor_exit_node(request.remote_addr)
        or has_excessive_links(payload.get('cover_letter'), payload.get('full_name'), payload.get('position'), payload.get('phone'))
    )
    if is_spam:
        return envelope(data={'id': uuid4().hex, 'status': 'new'}, status=201)

    # Bound the CVs stored per day: each one is kept on disk until an admin
    # deletes it, so unlimited submissions could fill the server's disk.
    # Verified and unverified submissions have separate caps, so scripted
    # token-less requests can't use up the places real applicants need.
    verified = verdict == VERIFIED
    since = datetime.now(timezone.utc) - timedelta(days=1)
    recent = JobApplication.query.filter(JobApplication.created_at >= since)
    if verified:
        cap = current_app.config.get('JOB_APPLICATIONS_DAILY_CAP', 50)
        bucket = recent.filter(or_(JobApplication.recaptcha_verified.is_(True), JobApplication.recaptcha_verified.is_(None)))
    else:
        cap = current_app.config.get('JOB_APPLICATIONS_UNVERIFIED_DAILY_CAP', 10)
        bucket = recent.filter(JobApplication.recaptcha_verified.is_(False))
    if (cap <= 0 and not verified) or (cap > 0 and bucket.count() >= cap):
        log.warning('Job application daily cap reached (%s, verified=%s)', cap, verified)
        return error_envelope(
            'too_many_applications',
            'We are receiving a very high number of applications right now. Please email your CV to us instead.',
            None,
            429,
        )

    upload = request.files.get('cv')
    if not upload or not upload.filename:
        return error_envelope('cv_required', 'Please attach your CV.', None, 422)

    ext = Path(secure_filename(upload.filename)).suffix.lower()
    if ext not in _ALLOWED_CV_EXTENSIONS:
        return error_envelope('invalid_file', 'CV must be a PDF, DOC, or DOCX file.', None, 422)
    cv_original_name = secure_filename(upload.filename)
    cv_bytes = upload.read()
    if not cv_bytes.startswith(_CV_SIGNATURES[ext]):
        return error_envelope('invalid_file', 'CV must be a PDF, DOC, or DOCX file.', None, 422)
    try:
        cv_file_name = save_document(cv_bytes, ext)
    except Exception as exc:
        log.error('CV save failed for applicant %s: %s', payload.get('email'), exc, exc_info=True)
        cv_file_name = None

    application = JobApplication(
        full_name=payload['full_name'],
        email=payload['email'].lower(),
        phone=payload.get('phone'),
        position=payload['position'],
        cover_letter=payload.get('cover_letter'),
        cv_blob_url=cv_file_name,
        status='new',
        recaptcha_verified=verified,
    )
    db.session.add(application)
    db.session.commit()

    fields = {
        'Name':         application.full_name,
        'Email':        application.email,
        'Phone':        application.phone,
        'Position':     application.position,
        'Cover Letter': application.cover_letter,
        'CV':           cv_original_name,
    }

    try:
        _send_application_emails(
            application_id=application.id,
            fields=fields,
            cv_file_name=cv_file_name,
            cv_original_name=cv_original_name,
            confirm_applicant=verified,
        )
    except Exception:
        pass

    try:
        log_audit_action(action='public_job_created', entity='job_application', entity_id=application.id, ip=request.remote_addr)
    except Exception:
        pass
    return envelope(data={'id': application.id, 'status': application.status}, status=201)


def _send_application_emails(*, application_id: str, fields: dict, cv_file_name: str | None, cv_original_name: str | None, confirm_applicant: bool) -> None:
    """HR notification with the CV attached, then the applicant's
    confirmation (only for reCAPTCHA-verified requests, so the form can't be
    used to send our email to any address). Runs during the applicant's request."""
    try:
        email_attachments = None
        if cv_file_name and cv_original_name:
            doc = load_document(cv_file_name)
            if doc:
                email_attachments = [(doc[0], cv_original_name)]
        send_ticket_with_attachments(
            ticket_type='job_application',
            ticket_id=application_id,
            fields=fields,
            user_email=fields['Email'],
            attachments=email_attachments,
        )
    except Exception:
        log.exception('Job application HR email failed for %s', application_id)

    if not confirm_applicant:
        return
    send_confirmation(
        ticket_type='job_application',
        recipient_email=fields['Email'],
        recipient_name=fields['Name'],
        ticket_ref=None,
        details=fields,
    )
