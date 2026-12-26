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

bp = Blueprint('admin', __name__)


@bp.route('/admin/dashboard')
@login_required
@role_required('admin')
def admin_dashboard():

    stats = {
        'experiment_count': Experiment.query.count(),
        'sniffing_count': Experiment.query.filter_by(status='sniffing').count(),
        'completed_count': Experiment.query.filter_by(status='completed').count(),
        'user_count': User.query.count(),
        'sniffer_count': User.query.filter(User.role_filter('sniffer'), User.is_active == True).count(),
        'active_experiments': Experiment.query.filter(
            Experiment.status.in_(['pairing', 'sniffing'])
        ).count(),
    }
    users = User.query.order_by(User.role, User.created_at.desc()).all()
    experiments = Experiment.query.order_by(Experiment.created_at.desc()).all()
    sniffers = Sniffer.query.order_by(Sniffer.is_active.desc(), Sniffer.code).all()


    all_exp_ids = [e.id for e in experiments]
    all_rounds = DilutionRound.query.filter(
        DilutionRound.experiment_id.in_(all_exp_ids)
    ).order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    rounds_by_exp = {}
    for rd in all_rounds:
        rounds_by_exp.setdefault(rd.experiment_id, []).append(rd)

    exp_round_display = {}
    exp_concentration = {}
    for exp in experiments:
        rds = rounds_by_exp.get(exp.id, [])
        if rds:
            last_rd = rds[-1]
            exp_round_display[exp.id] = f'{last_rd.round_number}-{last_rd.sub_round_number}'
        else:
            exp_round_display[exp.id] = '-'
        fr = getattr(exp, 'final_result', None)
        if fr and fr.odor_concentration is not None:
            exp_concentration[exp.id] = str(fr.odor_concentration)
        else:
            exp_concentration[exp.id] = '-'


    commission_groups = {}
    ungrouped = []
    for exp in experiments:
        cno = (exp.commission_no or '').strip()
        if cno:
            if cno not in commission_groups:
                commission_groups[cno] = []
            commission_groups[cno].append(exp)
        else:
            ungrouped.append(exp)
    grouped_list = [{'commission_no': k, 'experiments': v} for k, v in commission_groups.items()]


    sniffer_users = User.query.filter(User.role_filter('sniffer'), User.is_active == True).all()
    sniffer_ids = [u.sniffer_id for u in sniffer_users if u.sniffer_id]
    sniffer_map = {}
    if sniffer_ids:
        for s in Sniffer.query.filter(Sniffer.id.in_(sniffer_ids)).all():
            sniffer_map[s.id] = s
    sniffer_list = []
    for u in sniffer_users:
        if u.sniffer_id and u.sniffer_id in sniffer_map:
            s = sniffer_map[u.sniffer_id]
            sniffer_list.append({'id': s.id, 'name': u.display_name})
        else:
            code = _get_next_sniffer_code(u.id)
            s = Sniffer(name=u.display_name, code=code)
            db.session.add(s)
            db.session.flush()
            u.sniffer_id = s.id
            sniffer_list.append({'id': s.id, 'name': u.display_name})
    db.session.commit()


    today_date = date.today()

    valid_cert_sniffer_ids = set()
    if sniffer_ids:
        certs = SnifferCertification.query.filter(
            SnifferCertification.sniffer_id.in_(sniffer_ids),
            SnifferCertification.status == 'valid',
            SnifferCertification.expiry_date >= today_date
        ).all()
        valid_cert_sniffer_ids = {c.sniffer_id for c in certs}


    today_exp_status = SelectExperimentDB.get_today_experiments_status_for_sniffers(
        data_dir(), sniffer_ids)


    for s in sniffer_list:
        sid = s['id']
        has_cert = sid in valid_cert_sniffer_ids
        exp_stat = today_exp_status.get(sid, {}).get('status', 'none')
        exp_id = today_exp_status.get(sid, {}).get('exp_id')
        if not has_cert:
            s['status_tag'] = 'no_cert'           
        elif exp_stat == 'failed':
            s['status_tag'] = 'failed'             
        elif exp_stat in ('in_progress', 'none'):
            s['status_tag'] = 'not_done'           
        elif exp_stat == 'passed':
            s['status_tag'] = 'passed'             
        else:
            s['status_tag'] = 'not_done'
        s['select_exp_id'] = exp_id

    preparer_list = User.query.filter(User.role_filter('pc_operator'), User.is_active == True).all()


    workflows = {}
    if all_exp_ids:
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(all_exp_ids)).all():
            workflows[wf.experiment_id] = wf

    return render_template('admin_dashboard.html',
                           stats=stats,
                           users=users,
                           experiments=experiments,
                           sniffers=sniffers,
                           commission_groups=grouped_list,
                           ungrouped_experiments=ungrouped,
                           exp_round_display=exp_round_display,
                           exp_concentration=exp_concentration,
                           sniffer_list=sniffer_list,
                           preparer_list=preparer_list,
                           workflows=workflows,
                           today=date.today().isoformat())


@bp.route('/admin/verification')
@login_required
@role_required('admin')
def admin_verification():
    submitted_exp_ids = [row[0] for row in ExperimentWorkflow.query.with_entities(
        ExperimentWorkflow.experiment_id).filter(
        ExperimentWorkflow.workflow_status == 'submitted'
    ).all()]
    experiments = Experiment.query.filter(
        Experiment.id.in_(submitted_exp_ids) if submitted_exp_ids else False
    ).order_by(Experiment.created_at.desc()).all()
    exp_ids = [e.id for e in experiments]
    workflows = {}
    if exp_ids:
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(exp_ids)).all():
            workflows[wf.experiment_id] = wf
    exp_concentration = {}
    exp_round_display = {}
    for e in experiments:
        fr = getattr(e, 'final_result', None)
        exp_concentration[e.id] = str(fr.odor_concentration) if fr and fr.odor_concentration else '-'
        rds = e.rounds.order_by(DilutionRound.round_number.desc()).first()
        exp_round_display[e.id] = f'{rds.round_number}-{rds.sub_round_number}' if rds else '-'
    return render_template('verification.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@bp.route('/admin/verification/<int:exp_id>')
@login_required
@role_required('admin')
def admin_verification_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('verification_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@bp.route('/admin/review')
@login_required
@role_required('admin')
def admin_review():
    experiments = Experiment.query.filter(
        Experiment.status.in_(['verified', 'reviewed'])
    ).order_by(Experiment.created_at.desc()).all()
    exp_ids = [e.id for e in experiments]
    workflows = {}
    if exp_ids:
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(exp_ids)).all():
            workflows[wf.experiment_id] = wf
    exp_concentration = {}
    exp_round_display = {}
    for e in experiments:
        fr = getattr(e, 'final_result', None)
        exp_concentration[e.id] = str(fr.odor_concentration) if fr and fr.odor_concentration else '-'
        rds = e.rounds.order_by(DilutionRound.round_number.desc()).first()
        exp_round_display[e.id] = f'{rds.round_number}-{rds.sub_round_number}' if rds else '-'
    return render_template('review.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@bp.route('/admin/review/<int:exp_id>')
@login_required
@role_required('admin')
def admin_review_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('review_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@bp.route('/admin/archive')
@login_required
@role_required('admin')
def admin_archive():
    experiments = Experiment.query.filter_by(status='archived').order_by(Experiment.created_at.desc()).all()
    workflows = {}
    if experiments:
        exp_ids = [e.id for e in experiments]
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(exp_ids)).all():
            workflows[wf.experiment_id] = wf
    exp_concentration = {}
    exp_round_display = {}
    for e in experiments:
        fr = getattr(e, 'final_result', None)
        exp_concentration[e.id] = str(fr.odor_concentration) if fr and fr.odor_concentration else '-'
        rds = e.rounds.order_by(DilutionRound.round_number.desc()).first()
        exp_round_display[e.id] = f'{rds.round_number}-{rds.sub_round_number}' if rds else '-'
    return render_template('archive.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@bp.route('/admin/archive/<int:exp_id>')
@login_required
@role_required('admin')
def admin_archive_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('archive_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@bp.route('/api/admin/users', methods=['GET'])
@login_required
@role_required('admin')
def admin_get_users():
    users = User.query.order_by(User.role, User.created_at.desc()).all()
    return jsonify([u.to_dict() for u in users])


@bp.route('/api/admin/users', methods=['POST'])
@login_required
@role_required('admin')
def admin_create_user():
    data = request.json
    username = data.get('username', '').strip()
    password = data.get('password', '')
    display_name = data.get('display_name', '')
    role = data.get('role', 'sniffer')
    signature = data.get('signature', '')


    if isinstance(role, list):
        role = ','.join(role)

    if not role:
        role = 'sniffer'

    if not username or not password or not display_name:
        return jsonify({'success': False, 'message': '用户名、密码和显示名称不能为空'})

    if User.query.filter_by(username=username).first():
        return jsonify({'success': False, 'message': '用户名已存在'})

    user = User(
        username=username,
        display_name=display_name,
        role=role,
        signature=signature,
        is_active=True
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    record_audit('创建用户', target=username, detail=f'角色：{role}，显示名：{display_name}')
    return jsonify({'success': True, 'id': user.id, 'message': '用户创建成功'})


@bp.route('/api/admin/users/<int:user_id>', methods=['PUT'])
@login_required
@role_required('admin')
def admin_update_user(user_id):
    user = User.query.get_or_404(user_id)
    data = request.json

    if 'display_name' in data:
        user.display_name = data['display_name']
    if 'signature' in data:
        user.signature = data['signature']
    if 'role' in data:
        role_val = data['role']
        if isinstance(role_val, list):
            role_val = ','.join(role_val)
        if role_val:
            user.role = role_val
    if 'is_active' in data:
        user.is_active = data['is_active']
    if 'password' in data and data['password']:
        user.set_password(data['password'])

    user.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': '用户信息已更新'})


@bp.route('/api/admin/users/<int:user_id>', methods=['DELETE'])
@login_required
@role_required('admin')
def admin_delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == 'admin':
        return jsonify({'success': False, 'message': '不能删除默认管理员账户'})
    record_audit('删除用户', target=user.username, detail=f'显示名：{user.display_name}，角色：{user.role}')
    db.session.delete(user)
    db.session.commit()
    return jsonify({'success': True, 'message': '用户已删除'})


@bp.route('/api/admin/users/<int:user_id>/toggle-status', methods=['POST'])
@login_required
@role_required('admin')
def admin_toggle_user_status(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == 'admin':
        return jsonify({'success': False, 'message': '不能禁用默认管理员账户'})
    user.is_active = not user.is_active
    user.updated_at = datetime.now()
    db.session.commit()
    status_text = '启用' if user.is_active else '禁用'
    record_audit(f'{status_text}用户', target=user.username, detail=f'显示名：{user.display_name}')
    return jsonify({'success': True, 'is_active': user.is_active})


@bp.route('/api/admin/users/<int:user_id>/signature', methods=['POST'])
@login_required
@role_required('admin')
def admin_upload_signature(user_id):
    user = User.query.get_or_404(user_id)
    data = request.json
    signature_b64 = data.get('signature', '')
    if not signature_b64:
        return jsonify({'success': False, 'message': '无签名数据'})

    if len(signature_b64) > 140000:
        return jsonify({'success': False, 'message': '签名图片过大，请压缩后上传'})
    user.signature = signature_b64
    user.updated_at = datetime.now()
    db.session.commit()
    record_audit('上传签名', target=user.username, detail=f'显示名：{user.display_name}')
    return jsonify({'success': True, 'message': '签名上传成功'})


@bp.route('/api/admin/users/<int:user_id>/signature', methods=['GET'])
@login_required
@role_required('admin', 'pc_operator', 'verifier', 'reviewer')
def admin_get_signature(user_id):
    user = User.query.get_or_404(user_id)
    return jsonify({'success': True, 'signature': user.signature or ''})


@bp.route('/api/admin/experiments/<int:exp_id>', methods=['DELETE'])
@login_required
@role_required('admin')
def admin_delete_experiment(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    db.session.delete(exp)                 
    db.session.commit()
    record_audit('删除实验', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，样品类型：{exp.sample_type}')
    return jsonify({'success': True, 'message': '实验已删除'})


@bp.route('/api/admin/experiments/<int:exp_id>/reset', methods=['POST'])
@login_required
@role_required('admin')
def admin_reset_experiment(exp_id):
    exp = Experiment.query.get_or_404(exp_id)

    for rd in exp.rounds.all():
        db.session.delete(rd)
    existing_fr = FinalResult.query.filter_by(experiment_id=exp_id).first()
    if existing_fr:
        db.session.delete(existing_fr)
    exp.status = 'draft'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('重置实验', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}')
    return jsonify({'success': True, 'message': '实验已重置'})


@bp.route('/api/admin/stats', methods=['GET'])
@login_required
@role_required('admin')
def admin_get_stats():
    total_exps = Experiment.query.count()
    completed = Experiment.query.filter_by(status='completed').count()
    sniffing = Experiment.query.filter_by(status='sniffing').count()
    total_sniffers = User.query.filter(User.role_filter('sniffer'), User.is_active == True).count()
    total_users = User.query.count()
    recent_exps = Experiment.query.order_by(
        Experiment.created_at.desc()).limit(5).all()

    return jsonify({
        'total_experiments': total_exps,
        'completed_experiments': completed,
        'sniffing_experiments': sniffing,
        'total_sniffers': total_sniffers,
        'total_users': total_users,
        'recent_experiments': [{
            'id': exp.id,
            'sample_code': exp.sample_code,
            'sample_name': exp.sample_name,
            'status': exp.status,
            'sample_type': exp.sample_type,
            'created_at': exp.created_at.strftime('%Y-%m-%d %H:%M') if exp.created_at else ''
        } for exp in recent_exps]
    })


@bp.route('/admin/control_number')
@login_required
@role_required('admin')
def admin_control_number():
    return render_template('control_number.html',
                         is_admin=session.get('role') == 'admin',
                         user_role=session.get('role', ''),
                         stationary_cn=AppSetting.get('stationary_control_number', ''),
                         ambient_cn=AppSetting.get('ambient_control_number', ''))


@bp.route('/api/admin/settings', methods=['GET'])
@login_required
@role_required('admin')
def api_get_settings():
    return jsonify({
        'stationary_control_number': AppSetting.get('stationary_control_number', ''),
        'ambient_control_number': AppSetting.get('ambient_control_number', ''),
    })


@bp.route('/api/admin/settings', methods=['POST'])
@login_required
@role_required('admin')
def api_save_settings():
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': '无效请求'}), 400
    if 'stationary_control_number' in data:
        AppSetting.set('stationary_control_number', data['stationary_control_number'])
    if 'ambient_control_number' in data:
        AppSetting.set('ambient_control_number', data['ambient_control_number'])
    record_audit('修改文件受控号', detail=f"固定污染源：{data.get('stationary_control_number', '')}，环境空气：{data.get('ambient_control_number', '')}")
    return jsonify({'success': True, 'message': '设置已保存'})
