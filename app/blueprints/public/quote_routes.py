from __future__ import annotations

from uuid import uuid4

from flask import request
from flask_smorest import Blueprint

from app.extensions import db, limiter
from app.models.quote import Quote
from app.schemas.public import QuoteCreateSchema
from app.services.audit_service import log_audit_action
from app.services.email_service import send_confirmation, send_ticket
from app.services.recaptcha_service import BOT, VERIFIED, recaptcha_verdict
from app.services.spam_signals_service import has_excessive_links, is_tor_exit_node
from app.services.ticket_service import create_ticket
from app.utils.response import envelope

blp = Blueprint('public-quotes', __name__, description='Quote requests')


@blp.route('/quotes', methods=['POST'])
@blp.arguments(QuoteCreateSchema)
@limiter.limit('10/minute')
def create_quote(payload):
    origin = request.headers.get('Origin') or request.headers.get('Referer')
    verdict = recaptcha_verdict(payload.get('recaptcha_token'), request.remote_addr, origin)
    is_spam = (
        payload.get('website')
        or verdict == BOT
        or is_tor_exit_node(request.remote_addr)
        or has_excessive_links(payload.get('details'), payload.get('name'), payload.get('company'), payload.get('phone'), payload.get('timeline'))
    )
    if is_spam:
        return envelope(data={'id': uuid4().hex, 'status': 'pending', 'ticket_ref': None}, status=201)

    quote = Quote(
        name=payload['name'],
        email=payload['email'].lower(),
        phone=payload.get('phone'),
        company=payload.get('company'),
        services=payload['services'],
        team_size=payload.get('team_size'),
        timeline=payload.get('timeline'),
        details=payload['details'],
    )
    db.session.add(quote)
    db.session.commit()

    fields = {
        'Name':      quote.name,
        'Email':     quote.email,
        'Phone':     quote.phone,
        'Company':   quote.company,
        'Services':  ', '.join(quote.services or []),
        'Team Size': quote.team_size,
        'Timeline':  quote.timeline,
        'Details':   quote.details,
    }

    ticket = create_ticket(
        ticket_type='quote',
        ticket_id=quote.id,
        fields=fields,
        sender_email=quote.email,
        sender_name=quote.name,
    )
    if ticket:
        quote.ticket_id  = ticket['ticket_id']
        quote.ticket_ref = ticket['ticket_ref']
        db.session.commit()

    try:
        send_ticket(ticket_type='quote', ticket_id=quote.id, fields=fields, user_email=quote.email)
    except Exception:
        pass

    # Only email the submitted address when reCAPTCHA verified the request:
    # an unverified one may be a script using that address as a target.
    if verdict == VERIFIED:
        try:
            send_confirmation(
                ticket_type='quote',
                recipient_email=quote.email,
                recipient_name=quote.name,
                ticket_ref=quote.ticket_ref,
                details=fields,
            )
        except Exception:
            pass

    log_audit_action(action='public_quote_created', entity='quote', entity_id=quote.id, ip=request.remote_addr)
    return envelope(data={'id': quote.id, 'status': quote.status, 'ticket_ref': quote.ticket_ref}, status=201)
