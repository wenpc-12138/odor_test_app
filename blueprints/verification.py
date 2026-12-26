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

bp = Blueprint('verification', __name__)


@bp.route('/pc/verification')
@login_required
@role_required('verifier', 'admin')
def pc_verification():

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

    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('verification.html',
                           experiments=experiments,
                           workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=is_admin, user_role=user_role)


@bp.route('/pc/verification/<int:exp_id>')
@login_required
@role_required('verifier', 'admin')
def pc_verification_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')

    return render_template('verification_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data,
                           is_admin=is_admin, user_role=user_role)


@bp.route('/api/experiment/submit_for_verification', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_submit_for_verification():
    data = request.json
    exp_id = data.get('experiment_id')
    exp = Experiment.query.get_or_404(exp_id)

    if exp.status != 'completed':
        return jsonify({'success': False, 'message': '只有已完成的实验才能提交校核'}), 400

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf:
        wf = ExperimentWorkflow(experiment_id=exp_id, workflow_status='submitted')
        db.session.add(wf)
    else:
        wf.workflow_status = 'submitted'
    wf.verified_by = session['user_id']
    wf.verified_at = datetime.now()
    db.session.commit()
    record_audit('提交校核', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}')
    return jsonify({'success': True, 'message': '已提交到校核流程', 'experiment_id': exp_id})


@bp.route('/api/experiment/batch_submit_for_verification', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_batch_submit_for_verification():
    data = request.json
    exp_ids = data.get('experiment_ids', [])
    if not exp_ids:
        return jsonify({'success': False, 'message': '没有可提交的实验'}), 400

    submitted = 0
    skipped = 0
    errors = []
    for exp_id in exp_ids:
        exp = Experiment.query.get(exp_id)
        if not exp:
            errors.append(f'实验#{exp_id}不存在')
            skipped += 1
            continue
        if exp.status != 'completed':
            skipped += 1
            continue

        wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
        if not wf:
            wf = ExperimentWorkflow(experiment_id=exp_id, workflow_status='submitted')
            db.session.add(wf)
        elif wf.workflow_status != 'completed':

            skipped += 1
            continue
        else:
            wf.workflow_status = 'submitted'
        wf.verified_by = session['user_id']
        wf.verified_at = datetime.now()
        submitted += 1

    db.session.commit()
    msg = f'成功提交 {submitted} 个实验'
    if skipped > 0:
        msg += f'，跳过 {skipped} 个'
    if errors:
        msg += '（' + '；'.join(errors) + '）'
    return jsonify({'success': True, 'submitted': submitted, 'skipped': skipped, 'message': msg})


@bp.route('/api/verification/submit', methods=['POST'])
@login_required
@role_required('verifier', 'admin')
def api_submit_verification():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf:
        wf = ExperimentWorkflow(experiment_id=exp_id, workflow_status='submitted')
        db.session.add(wf)

    wf.workflow_status = 'verified'
    wf.verified_by = session['user_id']
    wf.verified_at = datetime.now()
    wf.verification_comment = comment

    exp.status = 'verified'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('校核通过', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，备注：{comment}')
    return jsonify({'success': True, 'message': '校核已提交，已转入复核流程'})


@bp.route('/api/verification/reject', methods=['POST'])
@login_required
@role_required('verifier', 'admin')
def api_reject_verification():
    data = request.json
    exp_id = data.get('experiment_id')
    comment = data.get('comment', '')
    exp = Experiment.query.get_or_404(exp_id)

    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if not wf or wf.workflow_status != 'submitted':
        return jsonify({'success': False, 'message': '该实验不在待校核状态，无法退回'}), 400

    wf.workflow_status = 'completed'
    wf.verified_by = session['user_id']
    wf.verified_at = datetime.now()
    wf.verification_comment = '[退回] ' + comment if comment else '[退回]'
    exp.status = 'completed'
    exp.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': '已退回，实验返回实验列表可重新提交'})
