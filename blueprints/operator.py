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

bp = Blueprint('operator', __name__)


@bp.route('/pc/dashboard')
@login_required
@role_required('pc_operator', 'admin')
def pc_dashboard():
    experiments = Experiment.query.order_by(Experiment.created_at.desc()).all()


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
            sniffer = sniffer_map[u.sniffer_id]
            sniffer_list.append({'id': sniffer.id, 'name': u.display_name})
        else:
            code = _get_next_sniffer_code(u.id)
            sniffer = Sniffer(name=u.display_name, code=code)
            db.session.add(sniffer)
            db.session.flush()
            u.sniffer_id = sniffer.id
            sniffer_list.append({'id': sniffer.id, 'name': u.display_name})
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


    sniffers = Sniffer.query.order_by(Sniffer.is_active.desc(), Sniffer.code).all()


    preparer_list = User.query.filter(User.role_filter('pc_operator'), User.is_active == True).all()


    workflows = {}
    if all_exp_ids:
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(all_exp_ids)).all():
            workflows[wf.experiment_id] = wf

    return render_template('pc_dashboard.html',
                           total_exp_count=len(experiments),
                           sniffing_count=Experiment.query.filter_by(status='sniffing').count(),
                           completed_count=Experiment.query.filter_by(status='completed').count(),
                           sniffers=sniffers,
                           commission_groups=grouped_list,
                           ungrouped_experiments=ungrouped,
                           sniffer_list=sniffer_list,
                           preparer_list=preparer_list,
                           exp_round_display=exp_round_display,
                           exp_concentration=exp_concentration,
                           workflows=workflows,
                           today=date.today().isoformat())


@bp.route('/pc/experiment/create', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def pc_create_experiment():
    data = request.form
    sample_type = data.get('sample_type', 'ambient')

    commission_mapping = {
        'ambient': 'WT-HJ-2026',
        'fugitive': 'WT-WZZ-2026',
        'stationary': 'WT-GD-2026'
    }
    commission_no = data.get('commission_no', '').strip()
    if not commission_no:
        commission_no = commission_mapping.get(sample_type, 'WT-2026')
    exp = Experiment(
        commission_no=commission_no,
        sample_code='',            
        sample_name=data.get('sample_name', ''),
        sample_type=sample_type,
        sampling_date=datetime.strptime(data['sampling_date'], '%Y-%m-%d').date()
        if data.get('sampling_date') else date.today(),
        sampling_location=data.get('sampling_location', ''),
        sampling_method=data.get('sampling_method', ''),
        analysis_date=date.today(),            
        env_temperature=float(data.get('env_temperature', 25)),
        env_humidity=float(data.get('env_humidity', 50)),
        env_pressure=float(data.get('env_pressure', 101.3)),
        initial_dilution=int(data.get('initial_dilution', 10)),
        bag_volume=float(data.get('bag_volume', 3.0)),
        preparer1_id=int(data['preparer1']) if data.get('preparer1') else None,
        preparer2_id=int(data['preparer2']) if data.get('preparer2') else None,
        notes=data.get('notes', ''),
        status='draft'
    )
    db.session.add(exp)
    db.session.commit()


    sniffer_ids = request.form.getlist('sniffers')
    required_count = 6 if exp.sample_type in ('ambient', 'fugitive') else 4
    actual_count = len(sniffer_ids)
    if actual_count != required_count:

        db.session.delete(exp)
        db.session.commit()
        flash(f'嗅辨员数量不正确：{exp.sample_type}类型需要{required_count}名嗅辨员，当前选择了{actual_count}名')
        return redirect(url_for('operator.pc_dashboard'))
    for i, sid in enumerate(sniffer_ids):
        es = ExperimentSniffer(
            experiment_id=exp.id,
            sniffer_id=int(sid),
            sniffer_order=i + 1
        )
        db.session.add(es)
    db.session.commit()


    record_audit('创建实验', target=f'实验#{exp.id}', detail=f'委托单号：{commission_no}，样品类型：{sample_type}，嗅辨员：{actual_count}名')
    return redirect(url_for('operator.pc_experiment_detail', exp_id=exp.id))


@bp.route('/pc/experiment/<int:exp_id>')
@login_required
@role_required('pc_operator', 'admin')
def pc_experiment_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(
        ExperimentSniffer.experiment_id == exp_id
    ).order_by(ExperimentSniffer.sniffer_order).all()

    round_results = {}
    round_assignments = {}                                         
    for rd in rounds:
        results = SnifferResult.query.filter_by(round_id=rd.id).all()
        round_results[rd.id] = results
        assignments = SnifferRoundAssignment.query.filter_by(round_id=rd.id).all()
        if assignments:
            round_assignments[rd.id] = {a.sniffer_id: a.correct_bag for a in assignments}


    round_groups = {}
    for rd in rounds:
        key = rd.round_number
        if key not in round_groups:
            round_groups[key] = []
        round_groups[key].append(rd)

    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()


    preparer1 = User.query.get(exp.preparer1_id) if exp.preparer1_id else None
    preparer2 = User.query.get(exp.preparer2_id) if exp.preparer2_id else None


    if exp.sample_type in ('ambient', 'fugitive'):
        dilution_sequence = HJ1262Calculator.get_ambient_dilution_sequence()
    else:
        dilution_sequence = HJ1262Calculator.get_standard_dilution_sequence()


    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')


    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None

    return render_template('pc_experiment.html',
                           experiment=exp,
                           rounds=rounds,
                           round_groups=round_groups,
                           sniffers=sniffers,
                           round_results=round_results,
                           round_assignments=round_assignments,
                           final_result=final_result,
                           sub_round_labels=SUB_ROUND_LABELS,
                           preparer1=preparer1,
                           preparer2=preparer2,
                           dilution_sequence=dilution_sequence,
                           is_admin=is_admin, user_role=user_role,
                           t_test_data=t_test_data)
