# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

from functools import wraps

from flask import request, jsonify, session, redirect, url_for

from models import (db, User, Experiment, Sniffer, ExperimentSniffer,
                    DilutionRound, SnifferResult, SnifferRoundAssignment, FinalResult,
                    ExperimentWorkflow, SnifferOlfactoryTest, SnifferOlfactoryAnswer,
                    SnifferTestAttempt, SnifferCertification, AppSetting, ODORANTS, AuditLog)

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:

            if request.is_json or (request.method == 'POST' and request.headers.get('Content-Type') == 'application/json'):
                return jsonify({'success': False, 'error': '未登录或会话已过期，请重新登录'}), 401

            if request.args.get('format') == 'json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'error': '未登录或会话已过期，请重新登录'}), 401
            return redirect(url_for('auth.login_page'))
        return f(*args, **kwargs)
    return decorated

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            session_roles = (session.get('roles', '') or '').split(',')
            session_roles = [r.strip() for r in session_roles if r.strip()]

            if not session_roles and session.get('role'):
                session_roles = [session.get('role')]

            if 'admin' in session_roles:
                return f(*args, **kwargs)

            active_role = session.get('role', '')
            if active_role not in roles:
                if request.is_json or (request.method == 'POST' and request.headers.get('Content-Type') == 'application/json'):
                    return jsonify({'error': '权限不足'}), 403
                return '权限不足', 403
            return f(*args, **kwargs)
        return decorated
    return decorator

def _is_mobile():
    ua = request.headers.get('User-Agent', '').lower()
    mobile_keywords = ['mobile', 'android', 'iphone', 'ipad', 'ipod', 'webos', 'blackberry', 'windows phone']
    return any(kw in ua for kw in mobile_keywords)

def _setup_session(user, active_role=None):
    roles = user.get_roles()
    session['user_id'] = user.id
    session['username'] = user.username
    session['display_name'] = user.display_name
    session['roles'] = ','.join(roles)

    if active_role and active_role in roles:
        session['role'] = active_role
    else:
        session['role'] = user.primary_role

    if 'sniffer' in roles and user.sniffer_id:
        session['sniffer_id'] = user.sniffer_id
        sniffer = Sniffer.query.get(user.sniffer_id)
        if sniffer:
            session['sniffer_name'] = sniffer.name
