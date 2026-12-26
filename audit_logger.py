# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


from flask import session, request, has_request_context
from models import db, AuditLog


def record_audit(action, target='', detail=''):
    if not has_request_context():
        return

    try:
        user_id = session.get('user_id')
        username = session.get('username', '')
        display_name = session.get('display_name', '')
        role = session.get('role', '')
        ip_address = request.environ.get('HTTP_X_REAL_IP') or request.remote_addr or ''
        client_port = request.environ.get('REMOTE_PORT', '')
        user_agent = (request.headers.get('User-Agent', '') or '')[:500]

        log = AuditLog(
            user_id=user_id,
            username=username,
            display_name=display_name,
            role=role,
            action=action,
            target=target,
            detail=detail,
            ip_address=ip_address,
            client_port=client_port,
            user_agent=user_agent
        )
        db.session.add(log)
        db.session.commit()
    except Exception:

        db.session.rollback()
