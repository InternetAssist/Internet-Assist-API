from __future__ import annotations

from flask import Blueprint, g, request

from app.extensions import limiter
from app.services import data_cleanup, file_settings
from app.services.audit_service import log_audit_action
from app.utils.decorators import roles_required
from app.utils.response import envelope

blp = Blueprint('settings', __name__)

_VALID_OVERRIDES = {'auto', 'winter', 'spring', 'summer', 'autumn', 'off'}


# ── Season ambience — stored in a flat JSON file, not the DB ──────────────────
# Decorative and rarely changed, so it doesn't need a DB row or a live SSE
# push. Clients cache the value locally and only re-check occasionally.

@blp.route('/settings/season')
def get_season():
    resp, status = envelope(data=file_settings.get('season'), status=200)
    # Browsers re-check on every page load, so an admin change shows up on the
    # visitor's next page. When nothing changed the answer is a tiny 304.
    resp.headers['Cache-Control'] = 'no-cache'
    resp.status_code = status
    resp.add_etag()
    return resp.make_conditional(request)


@blp.route('/admin/settings/season', methods=['GET'])
@roles_required('admin')
def admin_get_season():
    return envelope(data=file_settings.get('season'), status=200)


@blp.route('/admin/settings/season', methods=['PATCH'])
@roles_required('admin')
def patch_season():
    payload = request.get_json(silent=True) or {}
    current = file_settings.get('season')

    enabled  = payload.get('enabled',  current.get('enabled',  True))
    override = payload.get('override', current.get('override', 'auto'))

    if not isinstance(enabled, bool):
        return envelope(error={'code': 'invalid', 'message': '`enabled` must be a boolean', 'details': None}, status=422)
    if override not in _VALID_OVERRIDES:
        return envelope(
            error={'code': 'invalid', 'message': f'`override` must be one of {sorted(_VALID_OVERRIDES)}', 'details': None},
            status=422,
        )

    new_value = {'enabled': enabled, 'override': override}
    file_settings.set('season', new_value)

    log_audit_action(
        actor_user_id=g.current_user.id,
        action='admin_update_season',
        entity='site_setting',
        entity_id='season',
        diff={'old': current, 'new': new_value},
        ip=request.remote_addr,
    )
    return envelope(data=new_value, status=200)


# ── Enquiry forwarding on/off — same flat-file approach as season ───────────
# Gates whether Contact/Quote/Job Application submissions email the enquiry
# inbox (NOTIFY_EMAIL_1/2). The underlying form/ticket submission itself is
# unaffected either way -- this only controls the extra email notification.

@blp.route('/admin/settings/enquiry-forwarding', methods=['GET'])
@roles_required('admin')
def admin_get_enquiry_forwarding():
    return envelope(data=file_settings.get('enquiry_forwarding'), status=200)


@blp.route('/admin/settings/enquiry-forwarding', methods=['PATCH'])
@roles_required('admin')
def patch_enquiry_forwarding():
    payload = request.get_json(silent=True) or {}
    enabled = payload.get('enabled')
    if not isinstance(enabled, bool):
        return envelope(error={'code': 'invalid', 'message': '`enabled` must be a boolean', 'details': None}, status=422)

    current = file_settings.get('enquiry_forwarding')
    new_value = {'enabled': enabled}
    file_settings.set('enquiry_forwarding', new_value)

    log_audit_action(
        actor_user_id=g.current_user.id,
        action='admin_update_enquiry_forwarding',
        entity='site_setting',
        entity_id='enquiry_forwarding',
        diff={'old': current, 'new': new_value},
        ip=request.remote_addr,
    )
    return envelope(data=new_value, status=200)


# ── Data clean-up — permanently delete contacts / quotes / audit logs ─────────
# Admin-only, CSRF-guarded like every admin write, rate-limited, and the API
# itself requires the typed confirmation phrase (not just the UI). The
# clean-up is recorded in the audit log *after* deleting, so even clearing
# all audit logs leaves a record of who did it.

def _parse_age(raw) -> tuple[int | None, str | None]:
    if raw in (None, '', 'all'):
        return None, None
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return None, 'invalid'
    return (days, None) if days in data_cleanup.AGE_OPTIONS_DAYS else (None, 'invalid')


@blp.route('/admin/data-cleanup', methods=['GET'])
@roles_required('admin')
def admin_data_cleanup_counts():
    days, err = _parse_age(request.args.get('older_than_days'))
    if err:
        return envelope(error={'code': 'invalid', 'message': 'older_than_days must be one of '
                               f'{list(data_cleanup.AGE_OPTIONS_DAYS)} or "all"', 'details': None}, status=422)
    return envelope(data={
        'older_than_days': days,
        'counts': data_cleanup.counts(days),
        'age_options_days': list(data_cleanup.AGE_OPTIONS_DAYS),
        'confirm_phrase': data_cleanup.CONFIRM_PHRASE,
    }, status=200)


@blp.route('/admin/data-cleanup', methods=['POST'])
@roles_required('admin')
@limiter.limit('5/hour')
def admin_data_cleanup():
    payload = request.get_json(silent=True) or {}
    targets = payload.get('targets')
    if not isinstance(targets, list) or not targets or any(not isinstance(t, str) or t not in data_cleanup.TARGETS for t in targets):
        return envelope(error={'code': 'invalid', 'message': 'targets must be a non-empty list of '
                               f'{list(data_cleanup.TARGETS)}', 'details': None}, status=422)
    days, err = _parse_age(payload.get('older_than_days'))
    if err:
        return envelope(error={'code': 'invalid', 'message': 'older_than_days must be one of '
                               f'{list(data_cleanup.AGE_OPTIONS_DAYS)} or "all"', 'details': None}, status=422)
    if payload.get('confirm') != data_cleanup.CONFIRM_PHRASE:
        return envelope(error={'code': 'confirmation_required',
                               'message': f'Type {data_cleanup.CONFIRM_PHRASE} to confirm', 'details': None}, status=422)

    targets = list(dict.fromkeys(targets))
    # Recorded before deleting: deletions commit in batches, so if the run
    # fails part-way there is still a record that it was started, and by whom.
    log_audit_action(
        actor_user_id=g.current_user.id,
        action='admin_data_cleanup_started',
        entity='data_cleanup',
        diff={'targets': targets, 'older_than_days': days},
        ip=request.remote_addr,
    )
    deleted = data_cleanup.delete(targets, days)
    log_audit_action(
        actor_user_id=g.current_user.id,
        action='admin_data_cleanup',
        entity='data_cleanup',
        diff={'targets': targets, 'older_than_days': days, 'deleted': deleted},
        ip=request.remote_addr,
    )
    return envelope(data={'deleted': deleted, 'older_than_days': days}, status=200)
