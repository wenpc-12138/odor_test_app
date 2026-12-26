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

bp = Blueprint('experiment', __name__)


@bp.route('/api/experiment/<int:exp_id>/set_sample_code', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_set_sample_code(exp_id):
    data = request.json
    sample_code = data.get('sample_code', '').strip()
    if not sample_code:
        return jsonify({'success': False, 'message': '样品编号不能为空'})
    exp = Experiment.query.get_or_404(exp_id)
    exp.sample_code = sample_code
    exp.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'sample_code': sample_code})


@bp.route('/api/experiment/<int:exp_id>/round/create', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_create_round(exp_id):
    data = request.json
    exp = Experiment.query.get_or_404(exp_id)

    round_num = data.get('round_number')
    dilution = data.get('dilution_factor')
    sample_volume = data.get('sample_volume_ml', 0)
    rep_count = data.get('repetition_count', exp.repetition_count)

    individual = data.get('individual_bags', False)
    correct_bag = data.get('correct_bag', 'A')
    sniffer_bags = data.get('sniffer_bags', {})

    if individual and sniffer_bags:
        first_bag = list(sniffer_bags.values())[0] if sniffer_bags else 'A'
        rd = DilutionRound(
            experiment_id=exp_id,
            round_number=round_num,
            sub_round_number=1,
            expected_sub_rounds=rep_count,
            dilution_factor=dilution,
            sample_volume_ml=sample_volume,
            correct_bag=first_bag,
            bag_a_odorous=True,
            bag_b_odorous=True,
            bag_c_odorous=True,
            status='pending'
        )
        db.session.add(rd)
        db.session.flush()

        for sniffer_id_str, bag in sniffer_bags.items():
            sid = int(sniffer_id_str)
            assign = SnifferRoundAssignment(
                round_id=rd.id,
                sniffer_id=sid,
                correct_bag=bag.upper()
            )
            db.session.add(assign)
    else:
        bag_a = correct_bag == 'A'
        bag_b = correct_bag == 'B'
        bag_c = correct_bag == 'C'

        rd = DilutionRound(
            experiment_id=exp_id,
            round_number=round_num,
            sub_round_number=1,
            expected_sub_rounds=rep_count,
            dilution_factor=dilution,
            sample_volume_ml=sample_volume,
            correct_bag=correct_bag,
            bag_a_odorous=bag_a,
            bag_b_odorous=bag_b,
            bag_c_odorous=bag_c,
            status='pending'
        )
        db.session.add(rd)

    if exp.status == 'draft':
        exp.status = 'pairing'

    if round_num == 1 and exp.analysis_start_time is None:
        exp.analysis_start_time = datetime.now()
    db.session.commit()

    return jsonify({
        'success': True,
        'round_id': rd.id,
        'round_number': round_num,
        'expected_sub_rounds': rep_count
    })


@bp.route('/api/experiment/<int:exp_id>/round/<int:round_number>/next_sub', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_start_next_sub_round(exp_id, round_number):
    data = request.json
    exp = Experiment.query.get_or_404(exp_id)

    existing = DilutionRound.query.filter_by(
        experiment_id=exp_id, round_number=round_number
    ).order_by(DilutionRound.sub_round_number).all()

    if not existing:
        return jsonify({'success': False, 'message': '该稀释倍数无已创建的子轮次'})

    expected = existing[0].expected_sub_rounds
    current_max = max(s.sub_round_number for s in existing)

    if current_max >= expected:
        return jsonify({'success': False, 'message': f'已达最大配气次数({expected}次)'})


    incomplete = [s for s in existing if s.status != 'completed']
    if incomplete:
        return jsonify({'success': False, 'message': f'还有{len(incomplete)}次配气未完成，请等待所有嗅辨员完成'})

    next_sub_num = current_max + 1

    individual = data.get('individual_bags', False)
    correct_bag = data.get('correct_bag', 'A')
    sniffer_bags = data.get('sniffer_bags', {})

    if individual and sniffer_bags:
        first_bag = list(sniffer_bags.values())[0] if sniffer_bags else 'A'
        rd = DilutionRound(
            experiment_id=exp_id,
            round_number=round_number,
            sub_round_number=next_sub_num,
            expected_sub_rounds=expected,
            dilution_factor=existing[0].dilution_factor,
            sample_volume_ml=existing[0].sample_volume_ml,
            correct_bag=first_bag,
            bag_a_odorous=True,
            bag_b_odorous=True,
            bag_c_odorous=True,
            status='pending'
        )
        db.session.add(rd)
        db.session.flush()

        for sniffer_id_str, bag in sniffer_bags.items():
            sid = int(sniffer_id_str)
            assign = SnifferRoundAssignment(
                round_id=rd.id,
                sniffer_id=sid,
                correct_bag=bag.upper()
            )
            db.session.add(assign)
    else:
        bag_a = correct_bag == 'A'
        bag_b = correct_bag == 'B'
        bag_c = correct_bag == 'C'

        rd = DilutionRound(
            experiment_id=exp_id,
            round_number=round_number,
            sub_round_number=next_sub_num,
            expected_sub_rounds=expected,
            dilution_factor=existing[0].dilution_factor,
            sample_volume_ml=existing[0].sample_volume_ml,
            correct_bag=correct_bag,
            bag_a_odorous=bag_a,
            bag_b_odorous=bag_b,
            bag_c_odorous=bag_c,
            status='pending'
        )
        db.session.add(rd)

    exp.status = 'sniffing'
    db.session.commit()

    return jsonify({
        'success': True,
        'round_id': rd.id,
        'sub_round_number': next_sub_num,
        'expected_sub_rounds': expected
    })


@bp.route('/api/experiment/<int:exp_id>/start', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_start_experiment(exp_id):
    exp = Experiment.query.get_or_404(exp_id)

    if not exp.preparer1_id or not exp.preparer2_id:
        return jsonify({'success': False, 'message': '根据HJ 1262-2022标准要求，配气师必须2名，请先指定两名配气师'})
    exp.status = 'sniffing'
    db.session.commit()
    record_audit('开始实验', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}')
    return jsonify({'success': True})


@bp.route('/api/experiment/<int:exp_id>/calculate', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_calculate(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    result = _try_auto_calculate(exp)
    return jsonify(result)


@bp.route('/api/experiment/<int:exp_id>/analysis', methods=['GET'])
@login_required
@role_required('pc_operator', 'admin')
def api_experiment_analysis(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(
        ExperimentSniffer.experiment_id == exp_id
    ).order_by(ExperimentSniffer.sniffer_order).all()


    round_groups = {}
    for rd in rounds:
        key = rd.round_number
        if key not in round_groups:
            round_groups[key] = {
                'round_number': rd.round_number,
                'dilution_factor': rd.dilution_factor,
                'expected_sub_rounds': rd.expected_sub_rounds,
                'sub_rounds': [],
                'total_results': 0,
                'completed_sub_rounds': 0,
            }
        results = SnifferResult.query.filter_by(round_id=rd.id).all()
        round_groups[key]['sub_rounds'].append({
            'id': rd.id,
            'sub_round_number': rd.sub_round_number,
            'status': rd.status,
            'correct_bag': rd.correct_bag,
            'completed_count': len(results),
        })
        round_groups[key]['total_results'] += len(results)
        if rd.status == 'completed':
            round_groups[key]['completed_sub_rounds'] += 1


    for g in round_groups.values():
        g['all_completed'] = g['completed_sub_rounds'] >= g['expected_sub_rounds']

    analysis = {
        'experiment_id': exp.id,
        'sample_type': exp.sample_type,
        'status': exp.status,
        'sniffer_count': exp.sniffer_count,
        'repetition_count': exp.repetition_count,
        'extra_round_added': exp.extra_round_added,
        'rounds': [],
        'need_next_round': False,
        'can_calculate': False,
        'message': ''
    }

    for rn in sorted(round_groups.keys()):
        g = round_groups[rn]
        rd_info = {
            'round_number': rn,
            'dilution_factor': g['dilution_factor'],
            'sub_rounds': g['sub_rounds'],
            'total_results': g['total_results'],
            'all_completed': g['all_completed'],
        }

        if g['all_completed'] and exp.sample_type in ('ambient', 'fugitive'):

            all_result_list = []
            for sub in g['sub_rounds']:
                sub_results = SnifferResult.query.filter_by(round_id=sub['id']).all()
                for r in sub_results:
                    all_result_list.append({'is_correct': r.is_correct, 'confidence': r.confidence})
            while len(all_result_list) < exp.sniffer_count * exp.repetition_count:
                all_result_list.append({'is_correct': False, 'confidence': 'certain'})
            m_value = HJ1262Calculator.calc_m_value(all_result_list)
            rd_info['m_value'] = gb_round(m_value, 4)
            rd_info['need_next'] = m_value > HJ1262Calculator.M_TERMINATION

        analysis['rounds'].append(rd_info)


    last_completed = [r for r in analysis['rounds'] if r.get('all_completed')]
    if last_completed:
        lr = last_completed[-1]
        if exp.sample_type in ('ambient', 'fugitive') and 'need_next' in lr:
            analysis['need_next_round'] = lr['need_next']
            if lr['need_next']:
                next_seq = HJ1262Calculator.get_ambient_dilution_sequence()
                if lr['round_number'] < len(next_seq):
                    analysis['suggested_dilution'] = next_seq[lr['round_number']]
                    analysis['message'] = f'稀释{lr["dilution_factor"]} M={lr["m_value"]} > 0.58，需继续稀释，请创建第{lr["round_number"]+1}轮（建议稀释{analysis["suggested_dilution"]}）'
                else:
                    analysis['message'] = f'稀释{lr["dilution_factor"]} M={lr["m_value"]} > 0.58，但已达最大稀释倍数'
            else:
                analysis['can_calculate'] = True
                analysis['message'] = f'稀释{lr["dilution_factor"]} M={lr["m_value"]} ≤ 0.58，达到终止条件，嗅辨完成后系统将自动计算'
        elif exp.sample_type == 'stationary':
            all_results = {}
            for rd in rounds:
                r_results = SnifferResult.query.filter_by(round_id=rd.id).all()
                for r in r_results:
                    sid = str(r.sniffer_id)
                    if sid not in all_results:
                        all_results[sid] = []
                    all_results[sid].append({
                        'dilution_factor': rd.dilution_factor,
                        'is_correct': r.is_correct,
                        'selected_bag': r.selected_bag,
                        'round_number': rd.round_number
                    })
            valid_count = 0
            for sid, items in all_results.items():
                correct_dils = [it['dilution_factor'] for it in items if it['is_correct']]
                if correct_dils:
                    valid_count += 1
            if valid_count >= 4:
                analysis['can_calculate'] = True

                try:
                    t_result = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers)
                    if 'error' not in t_result:
                        analysis['t_test_passed'] = t_result['passed']
                        analysis['t_stat'] = t_result['t_stat']
                        analysis['t_crit'] = t_result['t_crit']
                except Exception:
                    pass
                analysis['message'] = f'有效个人嗅觉阈值≥4人，可计算结果'
            else:
                analysis['need_next_round'] = True
                next_seq = HJ1262Calculator.get_standard_dilution_sequence()
                if lr['round_number'] < len(next_seq):
                    analysis['suggested_dilution'] = next_seq[lr['round_number']]
                    analysis['message'] = f'有效个人阈值{valid_count}人 < 4人，请创建第{lr["round_number"]+1}轮'
                else:
                    analysis['message'] = f'有效个人阈值{valid_count}人 < 4人，但已达最大稀释倍数'

    return jsonify(analysis)


@bp.route('/api/experiment/<int:exp_id>/export/pdf')
@login_required
def api_export_pdf(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(
        ExperimentSniffer.experiment_id == exp_id
    ).order_by(ExperimentSniffer.sniffer_order).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()


    effective_sub_rounds = None
    if exp.sample_type == 'stationary' and final_result:
        if final_result.selected_sub_rounds:
            effective_sub_rounds = sorted(int(x.strip()) for x in final_result.selected_sub_rounds.split(','))


    sig_data = {}
    sniffer_users = []


    if exp.preparer1:
        sig_data['preparer1_name'] = exp.preparer1.display_name
        sig_data['preparer1_sig'] = exp.preparer1.signature or ''
    if exp.preparer2:
        sig_data['preparer2_name'] = exp.preparer2.display_name
        sig_data['preparer2_sig'] = exp.preparer2.signature or ''


    wf = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    if wf:

        if wf.verified_by and wf.verifier and wf.workflow_status in ('verified', 'reviewed', 'archived'):
            sig_data['verifier_name'] = wf.verifier.display_name
            sig_data['verifier_sig'] = wf.verifier.signature or ''

        if wf.reviewed_by and wf.reviewer and wf.workflow_status in ('reviewed', 'archived'):
            sig_data['reviewer_name'] = wf.reviewer.display_name
            sig_data['reviewer_sig'] = wf.reviewer.signature or ''


    for s in sniffers:
        user = User.query.filter_by(sniffer_id=s.id).first()
        if user:
            sniffer_users.append(user)
        else:
            sniffer_users.append(None)

    pdf_bytes = export_pdf(exp, rounds, sniffers, final_result,
                           effective_sub_rounds=effective_sub_rounds,
                           control_number=_get_control_number(exp.sample_type),
                           sig_data=sig_data,
                           sniffer_users=sniffer_users)
    filename = f"臭气测定原始记录_{exp.sample_code}_{datetime.now().strftime('%Y%m%d')}.pdf"

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype='application/pdf',
        as_attachment=False,
        download_name=filename
    )
