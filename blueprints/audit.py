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

bp = Blueprint('audit', __name__)


@bp.route('/admin/audit_log')
@login_required
@role_required('admin')
def admin_audit_log():
    return render_template('audit_log.html',
                         is_admin=True,
                         user_role=session.get('role', ''),
                         api_url='/api/audit_log/list')


@bp.route('/pc/audit_log')
@login_required
@role_required('pc_operator', 'verifier', 'reviewer', 'admin')
def pc_audit_log():
    return render_template('audit_log.html',
                         is_admin=session.get('role') == 'admin',
                         user_role=session.get('role', ''),
                         api_url='/api/audit_log/list')


@bp.route('/api/audit_log/list')
@login_required
def api_audit_log_list():
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 50, type=int)
    action_filter = request.args.get('action', '')
    username_filter = request.args.get('username', '')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')

    query = AuditLog.query

    if action_filter:
        query = query.filter(AuditLog.action == action_filter)
    if username_filter:
        query = query.filter(AuditLog.username.like(f'%{username_filter}%'))
    if date_from:
        query = query.filter(AuditLog.created_at >= datetime.strptime(date_from, '%Y-%m-%d'))
    if date_to:
        query = query.filter(AuditLog.created_at <= datetime.strptime(date_to + ' 23:59:59', '%Y-%m-%d %H:%M:%S'))

    pagination = query.order_by(AuditLog.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return jsonify({
        'logs': [log.to_dict() for log in pagination.items],
        'total': pagination.total,
        'pages': pagination.pages,
        'page': page,
        'per_page': per_page
    })


@bp.route('/api/audit_log/actions')
@login_required
def api_audit_log_actions():
    from sqlalchemy import func, distinct
    actions = db.session.query(distinct(AuditLog.action)).order_by(AuditLog.action).all()
    return jsonify({'actions': [a[0] for a in actions]})
