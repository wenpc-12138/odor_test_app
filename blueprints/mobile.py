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

bp = Blueprint('mobile', __name__)


@bp.route('/mobile')
@login_required
@role_required('sniffer', 'admin')
def mobile_select():
    experiments = Experiment.query.filter(
        Experiment.status.in_(['pairing', 'sniffing'])
    ).order_by(Experiment.created_at.desc()).all()


    sniffer_id = session.get('sniffer_id')
    pending_tests = []
    threshold_exps = []
    if sniffer_id:
        has_valid_cert = SnifferCertification.query.filter_by(
            sniffer_id=sniffer_id, status='valid'
        ).first() is not None
        if not has_valid_cert:
            pending_tests = SnifferOlfactoryTest.query.filter_by(
                sniffer_id=sniffer_id
            ).filter(
                SnifferOlfactoryTest.phase.in_(['config', 'testing'])
            ).order_by(SnifferOlfactoryTest.created_at.desc()).all()

        cert_exps = CertificationDB.get_sniffer_threshold_experiments(data_dir(), sniffer_id)
        select_exps = SelectExperimentDB.get_sniffer_threshold_experiments(data_dir(), sniffer_id)

    return render_template('mobile_select.html',
                           experiments=experiments,
                           pending_tests=pending_tests,
                           cert_exps=cert_exps,
                           select_exps=select_exps)


@bp.route('/mobile/experiment/<int:exp_id>')
@login_required
@role_required('sniffer', 'admin')
def mobile_sniff(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    sniffer_id = session.get('sniffer_id')

    if not sniffer_id:
        user = User.query.get(session['user_id'])
        if user and user.role == 'sniffer':
            return render_template('mobile_identity.html', experiment=exp)
        return render_template('mobile_identity.html', experiment=exp)


    if exp.status == 'pairing':
        return render_template('mobile_sniff.html',
                               experiment=exp,
                               current_round=None,
                               repetition_count=exp.repetition_count,
                               already_done=False,
                               sub_round_label='',
                               is_pairing=True)


    current_round = DilutionRound.query.filter_by(
        experiment_id=exp_id, status='pending'
    ).order_by(DilutionRound.round_number, DilutionRound.sub_round_number).first()

    if not current_round:
        current_round = DilutionRound.query.filter_by(
            experiment_id=exp_id
        ).order_by(DilutionRound.round_number.desc(), DilutionRound.sub_round_number.desc()).first()


    already_done = False
    sub_round_label = '第一次'
    if current_round:
        existing = SnifferResult.query.filter_by(
            round_id=current_round.id,
            sniffer_id=sniffer_id
        ).first()
        already_done = existing is not None
        sub_round_label = get_sub_round_label(current_round.sub_round_number)

    return render_template('mobile_sniff.html',
                           experiment=exp,
                           current_round=current_round,
                           repetition_count=exp.repetition_count,
                           already_done=already_done,
                           sub_round_label=sub_round_label,
                           is_pairing=False)


@bp.route('/api/mobile/set_sniffer', methods=['POST'])
@login_required
def api_set_sniffer():
    data = request.json
    sniffer_id = data.get('sniffer_id')
    sniffer = Sniffer.query.get(sniffer_id)
    if sniffer:
        session['sniffer_id'] = sniffer_id
        session['sniffer_name'] = sniffer.name
        return jsonify({'success': True, 'name': sniffer.name})
    return jsonify({'success': False, 'message': '嗅辨员不存在'})


@bp.route('/api/mobile/submit', methods=['POST'])
@login_required
@role_required('sniffer', 'admin')
def api_mobile_submit():
    data = request.json
    round_id = data.get('round_id')
    sniffer_id = session.get('sniffer_id')
    exp_id = data.get('experiment_id')

    if not sniffer_id:
        return jsonify({'success': False, 'message': '请先选择嗅辨员身份'})


    exp = Experiment.query.get(exp_id)
    if not exp:
        return jsonify({'success': False, 'message': '实验不存在'})
    if exp.status != 'sniffing':
        return jsonify({'success': False, 'message': '实验尚未开始嗅辨，请等待配气师启动实验'})

    rd = DilutionRound.query.get(round_id)
    if not rd:
        return jsonify({'success': False, 'message': '轮次不存在'})

    selected_bag = data.get('selected_bag')

    confidence = 'certain' if exp.sample_type == 'stationary' else data.get('confidence', 'certain')


    assignment = SnifferRoundAssignment.query.filter_by(
        round_id=round_id, sniffer_id=sniffer_id
    ).first()
    if assignment:
        is_correct = selected_bag == assignment.correct_bag
    else:
        is_correct = selected_bag == rd.correct_bag


    existing = SnifferResult.query.filter_by(
        round_id=round_id, sniffer_id=sniffer_id
    ).first()
    if existing:
        return jsonify({'success': False, 'message': '该子轮次已提交，请勿重复提交'})

    result = SnifferResult(
        round_id=round_id,
        sniffer_id=sniffer_id,
        experiment_id=exp_id,
        repetition=1,              
        selected_bag=selected_bag,
        confidence=confidence,
        is_correct=is_correct
    )
    db.session.add(result)
    db.session.commit()


    sniffer_name = session.get('sniffer_name', '')
    correct_tag = '正确' if is_correct else '错误'
    record_audit('提交嗅辨结果', target=f'实验#{exp_id}', detail=f'嗅辨员：{sniffer_name}，子轮次#{rd.sub_round_number}，选择：{selected_bag}，{correct_tag}')


    exp = Experiment.query.get(exp_id)
    total_needed = exp.sniffer_count               
    total_results = SnifferResult.query.filter_by(round_id=round_id).count()
    sub_round_complete = total_results >= total_needed
    dilution_level_complete = False
    all_sub_rounds_complete = False
    analysis = None

    if sub_round_complete:
        rd.status = 'completed'
        db.session.commit()


        first_sub = DilutionRound.query.filter_by(
            experiment_id=exp_id,
            round_number=rd.round_number,
            sub_round_number=1
        ).first()
        expected_sub_count = first_sub.expected_sub_rounds if first_sub else 1
        existing_completed = DilutionRound.query.filter_by(
            experiment_id=exp_id,
            round_number=rd.round_number,
            status='completed'
        ).count()
        all_sub_rounds_complete = existing_completed >= expected_sub_count

        if all_sub_rounds_complete:
            dilution_level_complete = True

            if exp.sample_type in ('ambient', 'fugitive'):
                analysis = _analyze_ambient_dilution_level(exp, rd.round_number)
            else:
                analysis = _analyze_stationary_round(exp, rd)


    auto_calc_result = None
    if dilution_level_complete and analysis and not analysis.get('need_next_round'):
        try:

            exp_fresh = Experiment.query.get(exp_id)
            if exp_fresh.status == 'sniffing':
                auto_calc_result = _try_auto_calculate(exp_fresh)
        except Exception as e:
            auto_calc_result = {'status': 'error', 'message': f'自动计算异常: {e}'}

    return jsonify({
        'success': True,
        'is_correct': is_correct,
        'sub_round_complete': sub_round_complete,
        'dilution_level_complete': dilution_level_complete,
        'analysis': analysis,
        'auto_calc': auto_calc_result,
    })


@bp.route('/api/mobile/round/<int:round_id>/status')
@login_required
def api_round_status(round_id):
    rd = DilutionRound.query.get_or_404(round_id)
    results = SnifferResult.query.filter_by(round_id=round_id).all()
    exp = Experiment.query.get(rd.experiment_id)
    total_needed = exp.sniffer_count             
    sniffer_id = session.get('sniffer_id')


    first_sub = DilutionRound.query.filter_by(
        experiment_id=rd.experiment_id, round_number=rd.round_number, sub_round_number=1
    ).first()
    sibling_count = first_sub.expected_sub_rounds if first_sub else 1


    correct_bag = None
    if rd.status == 'completed':
        if sniffer_id:
            assignment = SnifferRoundAssignment.query.filter_by(
                round_id=round_id, sniffer_id=sniffer_id
            ).first()
            if assignment:
                correct_bag = assignment.correct_bag
            else:
                correct_bag = rd.correct_bag
        else:
            correct_bag = rd.correct_bag

    return jsonify({
        'round_number': rd.round_number,
        'sub_round_number': rd.sub_round_number,
        'total_sub_rounds': sibling_count,
        'dilution_factor': rd.dilution_factor,
        'status': rd.status,
        'completed_count': len(results),
        'total_needed': total_needed,
        'has_individual_bags': SnifferRoundAssignment.query.filter_by(round_id=round_id).count() > 0,
        'correct_bag': correct_bag
    })
