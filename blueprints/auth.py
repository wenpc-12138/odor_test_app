# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import os
import io
import re
import json
import uuid
import time
import random
import base64
import hashlib
import shutil
import tempfile
import traceback
from datetime import datetime, date, timedelta

from flask import (Blueprint, render_template, request, jsonify,
                   redirect, url_for, session, send_file, Response, flash,
                   make_response, current_app)
from models import (db, User, Experiment, Sniffer, ExperimentSniffer,
                    DilutionRound, SnifferResult, SnifferRoundAssignment, FinalResult,
                    ExperimentWorkflow, SnifferOlfactoryTest, SnifferOlfactoryAnswer,
                    SnifferTestAttempt, SnifferCertification, AppSetting, ODORANTS, AuditLog)
from audit_logger import record_audit
from calculator import HJ1262Calculator
from export_utils import export_pdf
from db_manager import PersonnelDB, CertificationDB, AccountDB, SelectExperimentDB, _get_conn
from network_manager import (
    get_network_summary, get_current_mode, set_current_mode,
    start_hotspot, stop_hotspot, configure_hotspot, get_hotspot_status,
    get_primary_ip, get_local_ips
)
from gb_round import gb_round

from common.auth import login_required, role_required, _is_mobile, _setup_session
from common.constants import SUB_ROUND_LABELS, THRESHOLD_DILUTION_SEQUENCE, get_sub_round_label
from common.paths import data_dir, _render_error_or_text, _get_next_sniffer_code, _get_control_number
from services.experiment_service import (
    _calc_exp_t_tests, _calc_stationary_result_direct, _calc_ambient_result_direct,
    _try_auto_calculate, _save_final_result, _analyze_ambient_dilution_level,
    _analyze_stationary_round, _calc_ambient_result, _add_extra_rounds, _calc_stationary_result,
)
from services.db_init import init_db, is_db_ready, set_db_ready
from services.cert_pdf import generate_cert_pdf
from logger_config import get_logger

_app_log = get_logger('app')

bp = Blueprint('auth', __name__)


@bp.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('auth.login_page'))
    role = session.get('role')
    redirect_map = {
        'admin': 'admin.admin_dashboard',
        'pc_operator': 'operator.pc_dashboard',
        'sniffer': 'mobile.mobile_select',
        'verifier': 'verification.pc_verification',
        'reviewer': 'review_archive.pc_review',
    }
    target = redirect_map.get(role)
    if target:
        return redirect(url_for(target))
    return redirect(url_for('auth.login_page'))


@bp.route('/api/health')
def health_check():
    return {'status': 'ok', 'db_ready': is_db_ready()}, 200


@bp.route('/login')
def login_page():
    resp = make_response(render_template('login.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


@bp.route('/api/login', methods=['POST'])
def api_login():
    data = request.json
    username = data.get('username', '').strip()
    password = data.get('password', '')

    if not username or not password:
        return jsonify({'success': False, 'message': '请输入用户名和密码'})

    user = User.query.filter_by(username=username).first()
    if not user:
        return jsonify({'success': False, 'message': '用户名不存在'})

    if not user.is_active:
        return jsonify({'success': False, 'message': '账户已被禁用，请联系管理员'})

    if not user.check_password(password):
        return jsonify({'success': False, 'message': '密码错误'})


    user.last_login = datetime.now()
    db.session.commit()

    roles = user.get_roles()
    is_mobile = _is_mobile()


    if is_mobile:
        if 'sniffer' not in roles:
            return jsonify({'success': False, 'message': '该账户无嗅辨员权限，请在电脑端登录'})
        _setup_session(user, active_role='sniffer')
        record_audit('登录', target=user.username, detail=f'手机端登录，角色：嗅辨师')
        return jsonify({
            'success': True,
            'role': 'sniffer',
            'display_name': user.display_name,
            'redirect': '/mobile'
        })


    if len(roles) == 1:

        _setup_session(user, active_role=roles[0])
        redirect_url = {
            'admin': '/admin/dashboard',
            'pc_operator': '/pc/dashboard',
            'sniffer': '/mobile',
            'verifier': '/pc/verification',
            'reviewer': '/pc/review',
        }.get(roles[0], '/')
        record_audit('登录', target=user.username, detail=f'PC端登录，角色：{User.ROLE_NAMES.get(roles[0], roles[0])}')
        return jsonify({
            'success': True,
            'role': roles[0],
            'display_name': user.display_name,
            'redirect': redirect_url
        })
    else:

        role_labels = []
        for r in roles:
            label = User.ROLE_NAMES.get(r, r)

            if r == 'sniffer' and len(roles) > 1:
                continue
            role_labels.append({'value': r, 'label': label})

        if not role_labels:
            role_labels.append({'value': 'sniffer', 'label': '嗅辨师'})

        return jsonify({
            'success': True,
            'needs_role_selection': True,
            'username': user.username,
            'display_name': user.display_name,
            'available_roles': role_labels
        })


@bp.route('/api/login/select-role', methods=['POST'])
def api_select_role():
    data = request.json
    username = data.get('username', '').strip()
    selected_role = data.get('role', '')

    if not username or not selected_role:
        return jsonify({'success': False, 'message': '参数错误'})

    user = User.query.filter_by(username=username).first()
    if not user:
        return jsonify({'success': False, 'message': '用户不存在'})

    roles = user.get_roles()
    if selected_role not in roles:
        return jsonify({'success': False, 'message': '无效的角色选择'})

    _setup_session(user, active_role=selected_role)
    user.last_login = datetime.now()
    db.session.commit()

    record_audit('登录', target=user.username, detail=f'PC端多角色选择登录，角色：{User.ROLE_NAMES.get(selected_role, selected_role)}')

    redirect_url = {
        'admin': '/admin/dashboard',
        'pc_operator': '/pc/dashboard',
        'sniffer': '/mobile',
        'verifier': '/pc/verification',
        'reviewer': '/pc/review',
    }.get(selected_role, '/')

    return jsonify({
        'success': True,
        'role': selected_role,
        'display_name': user.display_name,
        'redirect': redirect_url
    })


@bp.route('/logout')
def logout():
    record_audit('退出登录')
    session.clear()
    return redirect(url_for('auth.login_page'))


@bp.route('/api/get_user_info')
@login_required
def get_user_info():
    return jsonify({
        'user_id': session.get('user_id'),
        'username': session.get('username'),
        'display_name': session.get('display_name'),
        'role': session.get('role'),
    })
