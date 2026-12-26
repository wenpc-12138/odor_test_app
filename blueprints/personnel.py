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

bp = Blueprint('personnel', __name__)


@bp.route('/api/sniffers', methods=['GET'])
@login_required
def api_get_sniffers():
    sniffers = Sniffer.query.filter_by(is_active=True).all()
    return jsonify([{
        'id': s.id, 'name': s.name, 'code': s.code,
        'age': s.age, 'department': s.department
    } for s in sniffers])


@bp.route('/api/sniffers', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_add_sniffer():
    data = request.json
    sniffer = Sniffer(
        name=data['name'],
        code=data.get('code', f'XB{Sniffer.query.count()+1:03d}'),
        age=data.get('age'),
        department=data.get('department', ''),
        phone=data.get('phone', ''),
        qualification_date=datetime.strptime(data['qualification_date'], '%Y-%m-%d').date()
        if data.get('qualification_date') else None
    )
    db.session.add(sniffer)
    db.session.commit()
    return jsonify({'success': True, 'id': sniffer.id})


@bp.route('/api/sniffers/<int:sniffer_id>', methods=['PUT'])
@login_required
@role_required('admin', 'pc_operator')
def api_update_sniffer(sniffer_id):
    data = request.json
    sniffer = Sniffer.query.get_or_404(sniffer_id)
    if 'is_active' in data:
        sniffer.is_active = data['is_active']
    if 'name' in data:
        sniffer.name = data['name']
    if 'code' in data:
        sniffer.code = data['code']
    if 'department' in data:
        sniffer.department = data['department']
    if 'phone' in data:
        sniffer.phone = data['phone']
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/admin/personnel')
@login_required
@role_required('admin')
def admin_personnel():
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    tests = SnifferOlfactoryTest.query.order_by(SnifferOlfactoryTest.created_at.desc()).all()
    sniffer_status = {}
    for u in sniffer_users:
        latest = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id).order_by(
            SnifferOlfactoryTest.created_at.desc()).first()
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        sniffer_status[u.id] = {'user': u, 'latest_test': latest, 'certification': cert}
    return render_template('admin_personnel.html', sniffer_status=sniffer_status, tests=tests, odorants=ODORANTS)


@bp.route('/pc/personnel')
@login_required
@role_required('pc_operator', 'admin')
def pc_personnel():
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    tests = SnifferOlfactoryTest.query.order_by(SnifferOlfactoryTest.created_at.desc()).all()


    sniffer_status = {}
    for u in sniffer_users:
        latest = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id).order_by(
            SnifferOlfactoryTest.created_at.desc()).first()
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        sniffer_status[u.id] = {
            'user': u,
            'latest_test': latest,
            'certification': cert,
        }

    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('personnel.html',
                           sniffer_status=sniffer_status,
                           tests=tests,
                           odorants=ODORANTS,
                           is_admin=is_admin, user_role=user_role)


@bp.route('/api/personnel_db/list')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_db_list():
    rows = PersonnelDB.list_all(data_dir())
    return jsonify({'success': True, 'data': rows})


@bp.route('/api/personnel_db/detail/<int:pid>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_db_detail(pid):
    row = PersonnelDB.get_by_id(data_dir(), pid)
    if not row:
        return jsonify({'success': False, 'error': '人员不存在'}), 404
    return jsonify({'success': True, 'data': row})


@bp.route('/api/personnel_db/create', methods=['POST'])
@login_required
@role_required('admin')
def api_personnel_db_create():
    data = request.get_json() or {}
    if not data.get('name') or not data.get('code'):
        return jsonify({'success': False, 'error': '姓名和编号为必填项'}), 400
    try:
        pid = PersonnelDB.create(data_dir(), data)
        return jsonify({'success': True, 'id': pid, 'message': '人员添加成功'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400


@bp.route('/api/personnel_db/update/<int:pid>', methods=['PUT'])
@login_required
@role_required('admin')
def api_personnel_db_update(pid):
    data = request.get_json() or {}
    affected = PersonnelDB.update(data_dir(), pid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '人员不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '人员信息已更新'})


@bp.route('/api/personnel_db/delete/<int:pid>', methods=['DELETE'])
@login_required
@role_required('admin')
def api_personnel_db_delete(pid):
    affected = PersonnelDB.delete(data_dir(), pid)
    if affected == 0:
        return jsonify({'success': False, 'error': '人员不存在'}), 404
    return jsonify({'success': True, 'message': '人员已删除'})


@bp.route('/api/personnel/nbutanol/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_list(sniffer_id):
    rows = CertificationDB.list_nbutanol(data_dir(), sniffer_id=sniffer_id)
    stats = CertificationDB.get_nbutanol_stats(data_dir(), sniffer_id)
    return jsonify({'success': True, 'data': rows, 'stats': stats})


@bp.route('/api/personnel/nbutanol/create', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_create():
    data = request.get_json() or {}
    if not data.get('sniffer_id'):
        return jsonify({'success': False, 'error': '缺少嗅辨员ID'}), 400
    nid = CertificationDB.create_nbutanol(data_dir(), data)
    return jsonify({'success': True, 'id': nid, 'message': '正丁醇记录已添加'})


@bp.route('/api/personnel/nbutanol/update/<int:nbid>', methods=['PUT'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_update(nbid):
    data = request.get_json() or {}
    affected = CertificationDB.update_nbutanol(data_dir(), nbid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '记录不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '记录已更新'})


@bp.route('/api/personnel/nbutanol/delete/<int:nbid>', methods=['DELETE'])
@login_required
@role_required('admin')
def api_personnel_nbutanol_delete(nbid):
    affected = CertificationDB.delete_nbutanol(data_dir(), nbid)
    if affected == 0:
        return jsonify({'success': False, 'error': '记录不存在'}), 404
    return jsonify({'success': True, 'message': '记录已删除'})


@bp.route('/api/personnel/nbutanol/batch_init', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_batch_init():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少嗅辨员ID'}), 400

    results = data.get('results', [])                                                    
    if len(results) != 9:
        return jsonify({'success': False, 'error': '初始化需要9次测试结果（3天3次）'}), 400

    created = []
    for r in results:
        r['sniffer_id'] = sniffer_id
        r['test_type'] = 'init'
        nid = CertificationDB.create_nbutanol(data_dir(), r)
        created.append(nid)

    return jsonify({'success': True, 'ids': created, 'message': f'成功录入{len(created)}次初始化数据'})


@bp.route('/api/personnel/sniffer_status')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_sniffer_status():
    from models import User, SnifferOlfactoryTest, SnifferCertification, NButanolThreshold
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    result = []
    for u in sniffer_users:

        latest_test = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id)\
            .order_by(SnifferOlfactoryTest.created_at.desc()).first()

        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None

        nb_stats = CertificationDB.get_nbutanol_stats(data_dir(), u.sniffer_id) if u.sniffer_id else None

        personnel = PersonnelDB.get_by_id(data_dir(), u.sniffer_id) if u.sniffer_id else None

        result.append({
            'user_id': u.id,
            'sniffer_id': u.sniffer_id,
            'display_name': u.display_name,
            'username': u.username,
            'is_active': u.is_active if hasattr(u, 'is_active') else True,

            'latest_test': {
                'id': latest_test.id, 'passed': latest_test.passed,
                'test_date': latest_test.created_at.strftime('%Y-%m-%d') if latest_test and latest_test.created_at else None,
                'test_round': latest_test.test_round,
            } if latest_test else None,

            'certification': {
                'id': cert.id, 'cert_number': cert.cert_number,
                'status': cert.status, 'expiry_date': cert.expiry_date.strftime('%Y-%m-%d') if cert and cert.expiry_date else None,
            } if cert else None,

            'nbutanol_stats': nb_stats,

            'personnel': {
                'name': personnel.get('name'), 'code': personnel.get('code'),
                'age': personnel.get('age'), 'department': personnel.get('department'),
                'phone': personnel.get('phone'), 'qualification_date': personnel.get('qualification_date'),
            } if personnel else None,
        })
    return jsonify({'success': True, 'data': result})


@bp.route('/api/personnel/sniffer_detail/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_sniffer_detail(sniffer_id):
    from models import User, SnifferOlfactoryTest, SnifferCertification, NButanolThreshold

    personnel = PersonnelDB.get_by_id(data_dir(), sniffer_id)
    if not personnel:
        return jsonify({'success': False, 'error': '人员不存在'}), 404

    user = User.query.filter_by(sniffer_id=sniffer_id).first()

    cert = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    cert_db = CertificationDB.get_cert_by_sniffer(data_dir(), sniffer_id)

    tests = SnifferOlfactoryTest.query.filter_by(
        sniffer_id=sniffer_id).order_by(SnifferOlfactoryTest.created_at.desc()).all()

    nb_rows = CertificationDB.list_nbutanol(data_dir(), sniffer_id=sniffer_id)
    nb_stats = CertificationDB.get_nbutanol_stats(data_dir(), sniffer_id)

    if user:
        db_tests = CertificationDB.list_tests_by_sniffer(data_dir(), sniffer_id, limit=50) if hasattr(CertificationDB, 'list_tests_by_sniffer') else []
    else:
        db_tests = []

    return jsonify({
        'success': True,
        'data': {
            'personnel': personnel,
            'user': {'id': user.id, 'display_name': user.display_name, 'username': user.username} if user else None,
            'certification': {'id': cert.id, 'cert_number': cert.cert_number, 'issue_date': str(cert.issue_date),
                               'expiry_date': str(cert.expiry_date), 'status': cert.status} if cert else None,
            'certification_db': cert_db,
            'tests': [{'id': t.id, 'test_date': str(t.created_at.date()) if t.created_at else None,
                       'passed': t.passed, 'test_round': t.test_round,
                       'phase': t.phase if hasattr(t, 'phase') else None} for t in tests],
            'db_tests': db_tests,
            'nbutanol_records': nb_rows,
            'nbutanol_stats': nb_stats,
        }
    })
