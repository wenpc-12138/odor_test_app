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

bp = Blueprint('cert', __name__)


@bp.route('/admin/certification')
@login_required
@role_required('admin')
def admin_certification():
    certifications = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()

    valid_cert_sniffer_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.sniffer_id).filter(SnifferCertification.status == 'valid').all()]

    sniffer_users = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True,
        ~User.sniffer_id.in_(valid_cert_sniffer_ids) if valid_cert_sniffer_ids else True
    ).all()

    certified_rows = SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.status == 'valid'
    ).all()
    certified_test_ids = [row[0] for row in certified_rows if row[0] is not None]
    tests = SnifferOlfactoryTest.query.filter(
        ~SnifferOlfactoryTest.id.in_(certified_test_ids) if certified_test_ids else True
    ).order_by(SnifferOlfactoryTest.created_at.desc()).limit(50).all()

    sniffer_test_status = {}
    sniffer_ids_needed = [u.sniffer_id for u in sniffer_users if u.sniffer_id]
    if sniffer_ids_needed:
        from sqlalchemy import func
        latest_tests = db.session.query(
            SnifferOlfactoryTest.sniffer_id,
            func.max(SnifferOlfactoryTest.id).label('max_id')
        ).filter(
            SnifferOlfactoryTest.sniffer_id.in_(sniffer_ids_needed)
        ).group_by(SnifferOlfactoryTest.sniffer_id).all()
        latest_test_ids = [row[1] for row in latest_tests]
        if latest_test_ids:
            for t in SnifferOlfactoryTest.query.filter(SnifferOlfactoryTest.id.in_(latest_test_ids)).all():
                sniffer_test_status[t.sniffer_id] = {
                    'test_id': t.id,
                    'phase': t.phase,
                    'passed': t.passed,
                    'test_round': t.test_round
                }


    test_records = []
    manual_test_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.source == 'manual'
    ).all() if row[0] is not None]

    all_active_sniffers = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True
    ).all()
    all_active_sniffer_ids = [u.sniffer_id for u in all_active_sniffers if u.sniffer_id]
    if all_active_sniffer_ids:
        query = SnifferOlfactoryTest.query.filter(
            SnifferOlfactoryTest.sniffer_id.in_(all_active_sniffer_ids)
        )
        if manual_test_ids:
            query = query.filter(~SnifferOlfactoryTest.id.in_(manual_test_ids))
        all_tests = query.order_by(SnifferOlfactoryTest.created_at.desc()).limit(100).all()
        for t in all_tests:
            sniffer = Sniffer.query.get(t.sniffer_id)
            sniffer_name = sniffer.name if sniffer else '未知'
            test_records.append({
                'id': t.id,
                'sniffer_name': sniffer_name,
                'phase': t.phase,
                'passed': t.passed,
                'test_round': t.test_round,
                'created_at': str(t.created_at)[:16] if t.created_at else ''
            })
    return render_template('certification.html',
                           certifications=certifications,
                           sniffer_users=sniffer_users,
                           sniffer_test_status=sniffer_test_status,
                           test_records=test_records,
                           tests=tests,
                           odorants=ODORANTS,
                           today=str(date.today()),
                           is_admin=True)


@bp.route('/api/personnel/issue_cert', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_issue_certification():
    data = request.json
    sniffer_id = data.get('sniffer_id')
    test_id = data.get('test_id')
    issue_date_str = data.get('issue_date')
    expiry_date_str = data.get('expiry_date')
    cert_number = data.get('cert_number', '')

    sniffer = Sniffer.query.get_or_404(sniffer_id)


    if issue_date_str:
        issue_date_val = datetime.strptime(issue_date_str, '%Y-%m-%d').date()
    else:
        issue_date_val = date.today()

    if expiry_date_str:
        expiry_date_val = datetime.strptime(expiry_date_str, '%Y-%m-%d').date()
    else:
        validity_days = data.get('validity_days', 365)
        expiry_date_val = date.today().replace(year=date.today().year + (validity_days // 365))


    existing = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    if not cert_number:
        cert_number = f'CERT-{sniffer.code}-{datetime.now().strftime("%Y%m%d%H%M")}'

    if existing:

        existing.cert_number = cert_number
        existing.issue_date = issue_date_val
        existing.expiry_date = expiry_date_val
        existing.status = 'valid'
        existing.issue_by = data.get('issue_by', '内部考核')
        existing.latest_test_id = test_id
        existing.source = 'test'
        existing.notes = data.get('notes', '')
        existing.updated_at = datetime.now()
        cert_id = existing.id
    else:
        cert = SnifferCertification(
            sniffer_id=sniffer_id,
            cert_number=cert_number,
            issue_date=issue_date_val,
            expiry_date=expiry_date_val,
            status='valid',
            issue_by=data.get('issue_by', '内部考核'),
            latest_test_id=test_id,
            source='test',
            notes=data.get('notes', '')
        )
        db.session.add(cert)
        db.session.flush()
        cert_id = cert.id


    sniffer.qualification_date = date.today()
    db.session.commit()

    return jsonify({'success': True, 'cert_number': cert_number, 'cert_id': cert_id})


@bp.route('/pc/certification')
@login_required
@role_required('pc_operator', 'admin')
def pc_certification():
    certifications = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()

    valid_cert_sniffer_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.sniffer_id).filter(SnifferCertification.status == 'valid').all()]

    sniffer_users = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True,
        ~User.sniffer_id.in_(valid_cert_sniffer_ids) if valid_cert_sniffer_ids else True
    ).all()

    certified_rows = SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.status == 'valid'
    ).all()
    certified_test_ids = [row[0] for row in certified_rows if row[0] is not None]
    tests = SnifferOlfactoryTest.query.filter(
        ~SnifferOlfactoryTest.id.in_(certified_test_ids) if certified_test_ids else True
    ).order_by(SnifferOlfactoryTest.created_at.desc()).limit(50).all()

    sniffer_test_status = {}
    sniffer_ids_needed = [u.sniffer_id for u in sniffer_users if u.sniffer_id]
    if sniffer_ids_needed:
        from sqlalchemy import func

        latest_tests = db.session.query(
            SnifferOlfactoryTest.sniffer_id,
            func.max(SnifferOlfactoryTest.id).label('max_id')
        ).filter(
            SnifferOlfactoryTest.sniffer_id.in_(sniffer_ids_needed)
        ).group_by(SnifferOlfactoryTest.sniffer_id).all()
        latest_test_ids = [row[1] for row in latest_tests]
        if latest_test_ids:
            for t in SnifferOlfactoryTest.query.filter(SnifferOlfactoryTest.id.in_(latest_test_ids)).all():
                sniffer_test_status[t.sniffer_id] = {
                    'test_id': t.id,
                    'phase': t.phase,
                    'passed': t.passed,
                    'test_round': t.test_round
                }


    test_records = []
    manual_test_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.source == 'manual'
    ).all() if row[0] is not None]

    all_active_sniffers = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True
    ).all()
    all_active_sniffer_ids = [u.sniffer_id for u in all_active_sniffers if u.sniffer_id]
    if all_active_sniffer_ids:
        query = SnifferOlfactoryTest.query.filter(
            SnifferOlfactoryTest.sniffer_id.in_(all_active_sniffer_ids)
        )
        if manual_test_ids:
            query = query.filter(~SnifferOlfactoryTest.id.in_(manual_test_ids))
        all_tests = query.order_by(SnifferOlfactoryTest.created_at.desc()).limit(100).all()
        for t in all_tests:
            sniffer = Sniffer.query.get(t.sniffer_id)
            sniffer_name = sniffer.name if sniffer else '未知'
            test_records.append({
                'id': t.id,
                'sniffer_name': sniffer_name,
                'phase': t.phase,
                'passed': t.passed,
                'test_round': t.test_round,
                'created_at': str(t.created_at)[:16] if t.created_at else ''
            })
    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('certification.html',
                           certifications=certifications,
                           sniffer_users=sniffer_users,
                           sniffer_test_status=sniffer_test_status,
                           test_records=test_records,
                           tests=tests,
                           odorants=ODORANTS,
                           today=str(date.today()),
                           is_admin=is_admin, user_role=user_role)


@bp.route('/api/certification/list_all')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_list_all():
    certs = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()
    return jsonify({
        'success': True,
        'certs': [{
            'id': c.id, 'sniffer_id': c.sniffer_id,
            'cert_number': c.cert_number,
            'issue_date': str(c.issue_date), 'expiry_date': str(c.expiry_date),
            'status': c.status, 'issue_by': c.issue_by or '',
        } for c in certs]
    })


@bp.route('/api/certification/list_by_sniffer/<int:sniffer_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_list_by_sniffer(sniffer_id):
    cert = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    return jsonify({'success': True, 'cert_id': cert.id if cert else None})


@bp.route('/api/certification/manual_issue', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_manual_issue():
    import uuid, os
    data = request.json
    sniffer_id = data.get('sniffer_id')
    user_id = data.get('user_id')
    age = data.get('age')
    health_status = data.get('health_status', '')
    notes = data.get('notes', '')
    correct_config = data.get('correct_config', {})
    answers = data.get('answers', {})                    
    results = data.get('results', {})                             
    issue_date_str = data.get('issue_date')
    expiry_date_str = data.get('expiry_date')
    issue_by = data.get('issue_by', '内部考核')
    cert_number = data.get('cert_number', '')

    if not sniffer_id or not user_id:
        return jsonify({'success': False, 'message': '请选择嗅辨员'})
    if not age or int(age) < 18 or int(age) > 45:
        return jsonify({'success': False, 'message': '年龄需在18-45之间'})
    if not issue_date_str or not expiry_date_str:
        return jsonify({'success': False, 'message': '请填写发证日期和有效期'})


    last_tests = SnifferOlfactoryTest.query.filter_by(test_user_id=user_id).count()
    test_round = last_tests + 1
    test = SnifferOlfactoryTest(
        sniffer_id=sniffer_id,
        test_user_id=user_id,
        test_date=date.today(),
        test_round=test_round,
        operator_id=session['user_id'],
        age=int(age),
        health_status=health_status,
        phase='completed',
        correct_config_json=json.dumps(correct_config, ensure_ascii=False),
        notes=notes
    )

    all_passed = True
    for key in ODORANTS:
        r = results.get(key, 'fail')
        setattr(test, key, r)
        if r != 'pass':
            all_passed = False
    test.passed = all_passed
    db.session.add(test)
    db.session.flush()


    selected_strs = {}
    for key in ODORANTS:
        ans = answers.get(key, '')
        selected_strs[key] = ans if ans else ''
    attempt = SnifferTestAttempt(
        test_id=test.id, attempt_number=1,
        answers_json=json.dumps(answers, ensure_ascii=False),
        methyl_cyclopentanone_selected=selected_strs.get('methyl_cyclopentanone', ''),
        beta_phenylethanol_selected=selected_strs.get('beta_phenylethanol', ''),
        gamma_undecalactone_selected=selected_strs.get('gamma_undecalactone', ''),
        beta_methylindole_selected=selected_strs.get('beta_methylindole', ''),
        isovaleric_acid_selected=selected_strs.get('isovaleric_acid', ''),
        methyl_cyclopentanone_result=results.get('methyl_cyclopentanone'),
        beta_phenylethanol_result=results.get('beta_phenylethanol'),
        gamma_undecalactone_result=results.get('gamma_undecalactone'),
        beta_methylindole_result=results.get('beta_methylindole'),
        isovaleric_acid_result=results.get('isovaleric_acid'),
        passed=all_passed
    )
    db.session.add(attempt)


    sniffer = Sniffer.query.get(sniffer_id)
    existing = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    if existing:
        existing.issue_date = datetime.strptime(issue_date_str, '%Y-%m-%d').date()
        existing.expiry_date = datetime.strptime(expiry_date_str, '%Y-%m-%d').date()
        existing.status = 'valid'
        existing.issue_by = issue_by
        existing.latest_test_id = test.id
        existing.source = 'manual'
        existing.notes = notes
        existing.updated_at = datetime.now()
        cert_id = existing.id
    else:
        if not cert_number:
            cert_number = f'CERT-{date.today().strftime("%Y%m%d")}-{uuid.uuid4().hex[:6].upper()}'
        cert = SnifferCertification(
            sniffer_id=sniffer_id,
            cert_number=cert_number,
            issue_date=datetime.strptime(issue_date_str, '%Y-%m-%d').date(),
            expiry_date=datetime.strptime(expiry_date_str, '%Y-%m-%d').date(),
            status='valid',
            issue_by=issue_by,
            latest_test_id=test.id,
            source='manual',
            notes=notes
        )
        db.session.add(cert)
        db.session.flush()
        cert_id = cert.id

    sniffer.qualification_date = date.today()
    db.session.commit()
    return jsonify({'success': True, 'message': '上岗证已发放', 'cert_id': cert_id})


@bp.route('/api/certification/upload_pdf/<int:cert_id>', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_upload_pdf(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未选择文件'})
    file = request.files['file']
    if file.filename == '':
        return jsonify({'success': False, 'message': '文件名为空'})
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'message': '仅支持PDF文件'})

    upload_dir = os.path.join(data_dir(), 'cert_pdfs')
    os.makedirs(upload_dir, exist_ok=True)
    filename = f'cert_{cert_id}_{uuid.uuid4().hex[:8]}.pdf'
    filepath = os.path.join(upload_dir, filename)
    file.save(filepath)

    cert.pdf_path = filename
    cert.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': 'PDF上传成功', 'filename': filename})


@bp.route('/api/certification/view_pdf/<int:cert_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_view_pdf(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    if not cert.pdf_path:
        return '暂无PDF文件', 404
    upload_dir = os.path.join(data_dir(), 'cert_pdfs')
    filepath = os.path.join(upload_dir, cert.pdf_path)
    if not os.path.exists(filepath):
        return 'PDF文件不存在', 404
    return send_file(filepath, mimetype='application/pdf')


@bp.route('/api/certification/detail/<int:cert_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_detail(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    sniffer = cert.sniffer
    test = cert.latest_test
    attempts = []
    if test:
        for a in test.attempts.all():
            attempts.append({
                'attempt_number': a.attempt_number,
                'passed': a.passed,
                'selected_dict': a.selected_dict,
                'result_dict': a.result_dict,
                'submitted_at': a.submitted_at.strftime('%Y-%m-%d %H:%M') if a.submitted_at else ''
            })

    return jsonify({
        'success': True,
        'cert': {
            'id': cert.id, 'cert_number': cert.cert_number,
            'issue_date': str(cert.issue_date), 'expiry_date': str(cert.expiry_date),
            'status': cert.status, 'issue_by': cert.issue_by or '',
            'source': cert.source or 'test', 'notes': cert.notes or '',
            'has_pdf': bool(cert.pdf_path), 'pdf_url': f'/api/certification/view_pdf/{cert.id}' if cert.pdf_path else '',
        },
        'sniffer': {
            'id': sniffer.id, 'name': sniffer.name,
            'qualification_date': str(sniffer.qualification_date) if sniffer.qualification_date else '',
        },
        'test': {
            'id': test.id if test else None, 'test_round': test.test_round if test else None,
            'test_date': str(test.test_date) if test else '', 'age': test.age if test else '',
            'health_status': test.health_status if test else '', 'passed': test.passed if test else False,
            'correct_config': test.correct_config if test else {},
        } if test else None,
        'attempts': attempts,
        'odorants': ODORANTS
    })


@bp.route('/api/certification/<int:cert_id>/revoke', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_revoke_cert(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    cert.status = 'revoked'
    cert.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/cert_db/list')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_list():
    status = request.args.get('status')
    rows = CertificationDB.list_certs(data_dir(), status=status)
    return jsonify({'success': True, 'data': rows})


@bp.route('/api/cert_db/detail/<int:cid>')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_detail(cid):
    row = CertificationDB.get_cert_by_id(data_dir(), cid)
    if not row:
        return jsonify({'success': False, 'error': '证书不存在'}), 404
    return jsonify({'success': True, 'data': row})


@bp.route('/api/cert_db/create', methods=['POST'])
@login_required
@role_required('admin')
def api_cert_db_create():
    data = request.get_json() or {}
    if not data.get('sniffer_id') or not data.get('cert_number'):
        return jsonify({'success': False, 'error': '人员ID和证书编号为必填项'}), 400
    try:
        cid = CertificationDB.create_cert(data_dir(), data)
        return jsonify({'success': True, 'id': cid, 'message': '证书创建成功'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400


@bp.route('/api/cert_db/update/<int:cid>', methods=['PUT'])
@login_required
@role_required('admin')
def api_cert_db_update(cid):
    data = request.get_json() or {}
    affected = CertificationDB.update_cert(data_dir(), cid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '证书不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '证书已更新'})


@bp.route('/api/cert_db/revoke/<int:cid>', methods=['POST'])
@login_required
@role_required('admin')
def api_cert_db_revoke(cid):
    affected = CertificationDB.revoke_cert(data_dir(), cid)
    if affected == 0:
        return jsonify({'success': False, 'error': '证书不存在'}), 404
    return jsonify({'success': True, 'message': '证书已吊销'})


@bp.route('/api/cert_db/nbutanol/list')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_nbutanol_list():
    sniffer_id = request.args.get('sniffer_id', type=int)
    rows = CertificationDB.list_nbutanol(data_dir(), sniffer_id=sniffer_id)
    return jsonify({'success': True, 'data': rows})


@bp.route('/api/cert_db/sniffer/<int:sniffer_id>')
@login_required
def api_cert_db_by_sniffer(sniffer_id):
    row = CertificationDB.get_cert_by_sniffer(data_dir(), sniffer_id)
    if not row:
        return jsonify({'success': False, 'error': '该人员暂无上岗证'}), 404
    return jsonify({'success': True, 'data': row})
