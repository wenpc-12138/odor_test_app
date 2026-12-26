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

bp = Blueprint('review_archive', __name__)


@bp.route('/pc/review')
@login_required
@role_required('reviewer', 'admin')
def pc_review():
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

    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('review.html',
                           experiments=experiments,
                           workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=is_admin, user_role=user_role)


@bp.route('/pc/review/<int:exp_id>')
@login_required
@role_required('reviewer', 'admin')
def pc_review_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None

    return render_template('review_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data)


@bp.route('/api/review/submit', methods=['POST'])
@login_required
@role_required('reviewer', 'admin')
def api_submit_review():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf:
        return jsonify({'success': False, 'message': '尚未通过校核，无法复核'})
    if wf.workflow_status != 'verified':
        return jsonify({'success': False, 'message': '该实验不在待复核状态'}), 400

    wf.workflow_status = 'reviewed'
    wf.reviewed_by = session['user_id']
    wf.reviewed_at = datetime.now()
    wf.review_comment = comment
    exp.status = 'reviewed'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('复核提交', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，备注：{comment}')
    return jsonify({'success': True, 'message': '复核已提交，等待数据归档'})


@bp.route('/api/review/reject', methods=['POST'])
@login_required
@role_required('reviewer', 'admin')
def api_reject_review():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf or wf.workflow_status != 'verified':
        return jsonify({'success': False, 'message': '该实验不在待复核状态，无法退回'}), 400

    wf.workflow_status = 'submitted'
    wf.reviewed_by = session['user_id']
    wf.reviewed_at = datetime.now()
    wf.review_comment = '[退回] ' + comment if comment else '[退回]'
    exp.status = 'submitted'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('复核退回', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，备注：{comment}')
    return jsonify({'success': True, 'message': '已退回校核流程，需重新校核'})


@bp.route('/api/review/archive', methods=['POST'])
@login_required
@role_required('reviewer', 'admin')
def api_review_archive():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf:
        return jsonify({'success': False, 'message': '工作流不存在'}), 400
    if wf.workflow_status != 'reviewed':
        return jsonify({'success': False, 'message': '该实验尚未通过复核，无法归档'}), 400

    wf.workflow_status = 'archived'
    wf.archived_by = session['user_id']
    wf.archived_at = datetime.now()
    if comment:
        wf.review_comment = (wf.review_comment or '') + ' [归档备注: ' + comment + ']'
    exp.status = 'archived'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('数据归档', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，备注：{comment}')
    return jsonify({'success': True, 'message': '数据归档成功'})


@bp.route('/api/archive/reject', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_reject_archive():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf or wf.workflow_status not in ('reviewed', 'archived'):
        return jsonify({'success': False, 'message': '该实验不在已归档状态，无法退回'}), 400

    wf.workflow_status = 'verified'
    wf.archived_by = session['user_id']
    wf.archived_at = datetime.now()
    wf.reviewed_by = None
    wf.reviewed_at = None
    wf.review_comment = '[归档退回] ' + comment if comment else '[归档退回]'
    exp.status = 'verified'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('归档退回', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，备注：{comment}')
    return jsonify({'success': True, 'message': '已退回复核流程'})


@bp.route('/pc/archive')
@login_required
@role_required('admin')
def pc_archive():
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

    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('archive.html',
                           experiments=experiments,
                           workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=is_admin, user_role=user_role)


@bp.route('/pc/archive/<int:exp_id>')
@login_required
@role_required('admin')
def pc_archive_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    is_admin = session.get('role') == 'admin'
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('archive_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=is_admin)
