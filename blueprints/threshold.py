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

bp = Blueprint('threshold', __name__)


@bp.route('/api/threshold/all_status')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_all_status():
    from models import User, SnifferCertification
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    certified = []
    for u in sniffer_users:
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        if cert and cert.status == 'valid':
            personnel = PersonnelDB.get_by_id(data_dir(), u.sniffer_id) if u.sniffer_id else None
            certified.append({
                'user_id': u.id, 'sniffer_id': u.sniffer_id, 'display_name': u.display_name,
                'cert_number': cert.cert_number,
                'expiry_date': str(cert.expiry_date) if cert.expiry_date else None,
                'personnel': {'name': personnel.get('name'), 'code': personnel.get('code'),
                              'department': personnel.get('department')} if personnel else None,
            })
    try:
        result = CertificationDB.get_all_sniffers_threshold_status(data_dir(), certified)
        return jsonify({'success': True, 'data': result, 'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/certified_sniffers')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_certified_sniffers():
    from models import User, SnifferCertification
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    result = []
    today_str = datetime.now().strftime('%Y-%m-%d')
    for u in sniffer_users:
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        cert_valid = bool(cert and cert.status == 'valid')
        personnel = PersonnelDB.get_by_id(data_dir(), u.sniffer_id) if u.sniffer_id else None
        

        today_select_status = 'none'                          
        try:
            sel_conn = _get_conn(SelectExperimentDB.get_path(data_dir()))
            sel_cur = sel_conn.cursor()
            sel_cur.execute(
                """SELECT b.qualified FROM b4_evaluation_records b
                   JOIN threshold_experiments e ON b.select_exp_id = e.id
                   WHERE e.sniffer_id = ? AND date(b.created_at) = ?
                   ORDER BY b.created_at DESC LIMIT 1""",
                (u.sniffer_id, today_str))
            today_b4 = sel_cur.fetchone()
            if today_b4:
                today_select_status = 'passed' if today_b4['qualified'] else 'failed'
            sel_conn.close()
        except Exception:
            pass
        

        monthly_management_done = False
        init_all_done = False
        try:
            cert_status = CertificationDB.get_threshold_status(data_dir(), u.sniffer_id)
            init_all_done = cert_status.get('init_all_done', False)
            monthly_management_done = init_all_done or cert_status.get('month_all_done', False)
        except Exception:
            pass
        





        if not cert_valid:
            registration_status = 'no_cert'
        elif not init_all_done:
            registration_status = 'need_initial'
        elif not monthly_management_done:
            registration_status = 'need_monthly'
        else:
            registration_status = 'all_done'
        
        result.append({
            'user_id': u.id, 'sniffer_id': u.sniffer_id, 'display_name': u.display_name,
            'cert_number': cert.cert_number if cert else None,
            'expiry_date': str(cert.expiry_date) if (cert and cert.expiry_date) else None,
            'cert_valid': cert_valid,
            'registration_status': registration_status,
            'personnel': {'name': personnel.get('name'), 'code': personnel.get('code'),
                          'department': personnel.get('department')} if personnel else None,
            'today_select_status': today_select_status,
            'monthly_management_done': monthly_management_done,
        })
    return jsonify({'success': True, 'data': result})


@bp.route('/api/threshold/status/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_status(sniffer_id):
    try:
        status = CertificationDB.get_threshold_status(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': status})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/create', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_create():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    bag_config = data.get('bag_config')                                        
    day_number = data.get('day_number', 1)
    experiment_number = data.get('experiment_number', 1)
    if not sniffer_id or not bag_config:
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        operator_id = session.get('user_id')
        result = CertificationDB.operator_create_threshold_experiment(
            data_dir(), sniffer_id, operator_id, bag_config,
            day_number=day_number, experiment_number=experiment_number)
        if result['success']:
            CertificationDB.push_threshold_experiment(data_dir(), result['experiment_id'])
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/create_step', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_create_step():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    day_number = data.get('day_number', 1)
    experiment_number = data.get('experiment_number', 1)
    experiment_type = data.get('experiment_type', 'init')
    if experiment_type == 'select':
        return jsonify({'success': False, 'error': '选取实验请使用专用接口 /api/threshold/select/create_step'}), 400
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        operator_id = session.get('user_id')
        result = CertificationDB.operator_create_threshold_experiment_step(
            data_dir(), sniffer_id, operator_id,
            day_number=day_number, experiment_number=experiment_number,
            experiment_type=experiment_type)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/void_maintain', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_void_maintain():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少sniffer_id'}), 400
    try:
        result = CertificationDB.void_maintain_experiments(data_dir(), int(sniffer_id))
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/configure_next', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_configure_next():
    data = request.get_json() or {}
    exp_id = data.get('experiment_id')
    dilution_factor = data.get('dilution_factor')
    correct_bag = data.get('correct_bag')
    if not all([exp_id, dilution_factor, correct_bag]):
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        result = CertificationDB.configure_dilution_step(
            data_dir(), int(exp_id), int(dilution_factor), correct_bag)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/config_status/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_config_status(exp_id):
    try:
        result = CertificationDB.get_threshold_config_status(data_dir(), exp_id)
        if not result:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        return jsonify({'success': True, 'data': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/operator/list')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_operator_list():
    operator_id = session.get('user_id')
    try:
        exps = CertificationDB.get_operator_threshold_experiments(data_dir(), operator_id)
        return jsonify({'success': True, 'data': exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/mobile/exps')
@login_required
@role_required('sniffer', 'admin')
def api_threshold_mobile_exps():
    sniffer_id = session.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': True, 'data': []})
    try:

        exps = CertificationDB.get_sniffer_threshold_experiments(data_dir(), sniffer_id)

        select_exps = SelectExperimentDB.get_sniffer_threshold_experiments(data_dir(), sniffer_id)
        all_exps = exps + select_exps
        return jsonify({'success': True, 'data': all_exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/experiment/<int:exp_id>')
@login_required
def api_threshold_experiment(exp_id):
    try:
        exp_type = request.args.get('type', '')
        if exp_type == 'select':

            exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
            if exp:
                db_cls = SelectExperimentDB
            else:
                exp = CertificationDB.get_threshold_experiment(data_dir(), exp_id)
                db_cls = CertificationDB
        else:
            exp = CertificationDB.get_threshold_experiment(data_dir(), exp_id)
            if exp:
                db_cls = CertificationDB
            else:
                exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
                db_cls = SelectExperimentDB

        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = db_cls.get_threshold_answers(data_dir(), exp_id)
        answered_dilutions = {a['dilution_factor'] for a in answers}


        bag_config = db_cls.get_threshold_bag_config(data_dir(), exp_id)
        configured_dils = set(bag_config.keys()) if isinstance(bag_config, dict) else set()

        next_dilution = None
        correct_bag = None
        waiting_for_config = False

        for d in THRESHOLD_DILUTION_SEQUENCE:

            if d not in configured_dils:
                if d not in answered_dilutions:
                    waiting_for_config = True            
                continue
            if d not in answered_dilutions:
                next_dilution = d
                correct_bag = bag_config.get(d)
                break

        is_finished = exp['status'] == 'completed'
        all_answered = next_dilution is None and not waiting_for_config

        return jsonify({
            'success': True,
            'data': {
                'experiment': exp, 'answers': answers, 'next_dilution': next_dilution,
                'correct_bag': correct_bag, 'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE,
                'total_answered': len(answers), 'total_configured': len(configured_dils),
                'experiment_finished': is_finished,
                'waiting_for_config': waiting_for_config and not is_finished,
                'all_answered': all_answered,
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/submit', methods=['POST'])
@login_required
def api_threshold_submit():
    data = request.get_json() or {}
    exp_id = data.get('experiment_id')
    dilution_factor = data.get('dilution_factor')
    selected_bag = data.get('selected_bag')
    missing = []
    if not exp_id: missing.append('experiment_id')
    if not dilution_factor: missing.append('dilution_factor')
    if not selected_bag: missing.append('selected_bag')
    if missing:
        return jsonify({'success': False, 'error': '缺少必填参数: ' + ', '.join(missing)}), 400
    try:

        exp_type = data.get('type', '')
        if exp_type == 'select':
            exp = SelectExperimentDB.get_threshold_experiment(data_dir(), int(exp_id))
            if exp:
                db_cls = SelectExperimentDB
            else:
                exp = CertificationDB.get_threshold_experiment(data_dir(), int(exp_id))
                db_cls = CertificationDB
        else:
            exp = CertificationDB.get_threshold_experiment(data_dir(), int(exp_id))
            if exp:
                db_cls = CertificationDB
            else:
                exp = SelectExperimentDB.get_threshold_experiment(data_dir(), int(exp_id))
                db_cls = SelectExperimentDB

        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404

        result = db_cls.submit_threshold_answer(
            data_dir(), int(exp_id), int(dilution_factor), selected_bag)
        if not result['success']:
            return jsonify(result), 400
        exp = db_cls.get_threshold_experiment(data_dir(), int(exp_id))
        answers = db_cls.get_threshold_answers(data_dir(), int(exp_id))
        return jsonify({
            'success': True,
            'data': {
                'is_correct': result['is_correct'],
                'experiment_finished': result['experiment_finished'],
                'correct_bag': result['correct_bag'],
                'personal_threshold': result.get('personal_threshold') or (exp or {}).get('personal_threshold'),
                'experiment': exp, 'answers': answers,
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/finish/<int:exp_id>', methods=['POST'])
@login_required
def api_threshold_finish(exp_id):
    try:
        exp_type = request.args.get('type', '')
        if exp_type == 'select':

            exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
            if exp:
                result = SelectExperimentDB.finish_threshold_experiment(data_dir(), exp_id)
            else:
                result = CertificationDB.finish_threshold_experiment(data_dir(), exp_id)
        else:
            exp = CertificationDB.get_threshold_experiment(data_dir(), exp_id)
            if exp:
                result = CertificationDB.finish_threshold_experiment(data_dir(), exp_id)
            else:
                result = SelectExperimentDB.finish_threshold_experiment(data_dir(), exp_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/summary/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_summary(sniffer_id):
    try:
        summary = CertificationDB.get_threshold_summary(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': summary})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/create_step', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_create_step():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        operator_id = session.get('user_id')
        result = SelectExperimentDB.operator_create_threshold_experiment_step(
            data_dir(), int(sniffer_id), operator_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/configure_next', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_configure_next():
    data = request.get_json() or {}
    exp_id = data.get('experiment_id')
    dilution_factor = data.get('dilution_factor')
    correct_bag = data.get('correct_bag')
    if not all([exp_id, dilution_factor, correct_bag]):
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        result = SelectExperimentDB.configure_dilution_step(
            data_dir(), int(exp_id), int(dilution_factor), correct_bag)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/config_status/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_config_status(exp_id):
    try:
        result = SelectExperimentDB.get_threshold_config_status(data_dir(), exp_id)
        if not result:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        return jsonify({'success': True, 'data': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/status/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_status(sniffer_id):
    try:
        status = SelectExperimentDB.get_threshold_status(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': status})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/submit', methods=['POST'])
@login_required
def api_threshold_select_submit():
    data = request.get_json() or {}
    exp_id = data.get('experiment_id')
    dilution_factor = data.get('dilution_factor')
    selected_bag = data.get('selected_bag')
    if not all([exp_id, dilution_factor, selected_bag]):
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400
    try:
        result = SelectExperimentDB.submit_threshold_answer(
            data_dir(), int(exp_id), int(dilution_factor), selected_bag)
        if not result['success']:
            return jsonify(result), 400
        exp = SelectExperimentDB.get_threshold_experiment(data_dir(), int(exp_id))
        answers = SelectExperimentDB.get_threshold_answers(data_dir(), int(exp_id))
        return jsonify({
            'success': True,
            'data': {
                'is_correct': result['is_correct'],
                'experiment_finished': result['experiment_finished'],
                'correct_bag': result['correct_bag'],
                'personal_threshold': result.get('personal_threshold') or (exp or {}).get('personal_threshold'),
                'experiment': exp, 'answers': answers,
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/finish/<int:exp_id>', methods=['POST'])
@login_required
def api_threshold_select_finish(exp_id):
    try:
        result = SelectExperimentDB.finish_threshold_experiment(data_dir(), exp_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/experiment/<int:exp_id>/detail')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_experiment_detail(exp_id):
    try:
        exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = SelectExperimentDB.get_threshold_answers(data_dir(), exp_id)
        bag_config = SelectExperimentDB.get_threshold_bag_config(data_dir(), exp_id)
        sniffer_user = User.query.get(exp.get('sniffer_id'))
        return jsonify({'success': True, 'data': {
            'experiment': exp,
            'answers': answers,
            'bag_config': bag_config,
            'sniffer_name': sniffer_user.display_name if sniffer_user else '未知',
            'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE,
        }})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/mobile/exps')
@login_required
@role_required('sniffer', 'admin')
def api_threshold_select_mobile_exps():
    sniffer_id = session.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': True, 'data': []})
    try:
        exps = SelectExperimentDB.get_sniffer_threshold_experiments(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/experiment/<int:exp_id>')
@login_required
def api_threshold_select_experiment(exp_id):
    try:
        exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = SelectExperimentDB.get_threshold_answers(data_dir(), exp_id)
        answered_dilutions = {a['dilution_factor'] for a in answers}
        bag_config = SelectExperimentDB.get_threshold_bag_config(data_dir(), exp_id)
        configured_dils = set(bag_config.keys()) if isinstance(bag_config, dict) else set()

        next_dilution = None
        correct_bag = None
        waiting_for_config = False
        for d in THRESHOLD_DILUTION_SEQUENCE:
            if d not in configured_dils:
                if d not in answered_dilutions:
                    waiting_for_config = True
                continue
            if d not in answered_dilutions:
                next_dilution = d
                correct_bag = bag_config.get(d)
                break

        is_finished = exp['status'] == 'completed'
        all_answered = next_dilution is None and not waiting_for_config

        return jsonify({
            'success': True,
            'data': {
                'experiment': exp, 'answers': answers, 'next_dilution': next_dilution,
                'correct_bag': correct_bag, 'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE,
                'total_answered': len(answers), 'total_configured': len(configured_dils),
                'experiment_finished': is_finished,
                'waiting_for_config': waiting_for_config and not is_finished,
                'all_answered': all_answered,
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/b4_evaluate/<int:sniffer_id>/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_evaluate(sniffer_id, exp_id):
    try:
        from calculator import HJ1262Calculator


        current_exp = SelectExperimentDB.get_threshold_experiment(data_dir(), exp_id)
        if not current_exp:
            return jsonify({'success': False, 'error': '选取实验不存在'}), 404
        if current_exp.get('status') != 'completed':
            return jsonify({'success': False, 'error': '实验尚未完成'}), 400

        current_xi = current_exp.get('personal_threshold')
        if current_xi is None:
            return jsonify({'success': False, 'error': '当前实验无嗅辨阈值Xi'}), 400


        conn = _get_conn(CertificationDB.get_path(data_dir()))
        cur = conn.cursor()
        cur.execute(
            """SELECT personal_threshold, created_at, id FROM threshold_experiments
               WHERE sniffer_id=? AND status='completed' AND personal_threshold IS NOT NULL
               AND experiment_type != 'select'
               ORDER BY created_at DESC LIMIT 9""",
            (sniffer_id,))
        recent_rows = [dict(r) for r in cur.fetchall()]
        conn.close()


        recent_values = [r['personal_threshold'] for r in reversed(recent_rows)]
        all_values = recent_values + [current_xi]


        result = HJ1262Calculator.calc_b4_evaluation(all_values)

        return jsonify({
            'success': True,
            'data': {
                'current_experiment': {
                    'id': current_exp['id'],
                    'xi': current_xi,
                    'correct_max_dilution': current_exp.get('correct_max_dilution'),
                    'wrong_first_dilution': current_exp.get('wrong_first_dilution'),
                },
                'recent_count': len(recent_rows),
                'total_count': len(all_values),
                'all_values': result['values'],
                'mean': result['mean'],
                'std_dev': result['std_dev'],
                'antilog_std': result['antilog_std'],
                'qualified': result['qualified'],
                'criterion': result['criterion'],
                'detail': result['detail'],
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/b4_save', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_save():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    select_exp_id = data.get('select_exp_id')
    xi_values = data.get('xi_values')
    xi_count = data.get('xi_count')
    mean_val = data.get('mean')
    std_dev = data.get('std_dev')
    antilog_std = data.get('antilog_std')
    qualified = data.get('qualified')
    criterion = data.get('criterion', '10^S <= 2.3')
    detail = data.get('detail', '')

    if not all([sniffer_id, select_exp_id, xi_values is not None,
                mean_val is not None, std_dev is not None, antilog_std is not None]):
        return jsonify({'success': False, 'error': '缺少必填参数'}), 400

    try:
        result = SelectExperimentDB.save_b4_evaluation_record(
            data_dir(), sniffer_id, select_exp_id,
            xi_values, xi_count or len(xi_values),
            mean_val, std_dev, antilog_std, bool(qualified), criterion, detail)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/b4_records/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_records(sniffer_id):
    try:
        records = SelectExperimentDB.get_b4_evaluation_records(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': records})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/b4_detail/<int:record_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_detail(record_id):
    try:
        detail = SelectExperimentDB.get_b4_detail_with_answers(data_dir(), record_id)
        if not detail:
            return jsonify({'success': False, 'error': '记录不存在'}), 404
        return jsonify({'success': True, 'data': detail})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/select/today_count/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_today_count(sniffer_id):
    try:
        cnt = SelectExperimentDB.get_today_completed_count(data_dir(), sniffer_id)
        return jsonify({'success': True, 'data': {'sniffer_id': sniffer_id, 'today_completed': cnt}})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/api/threshold/experiment/<int:exp_id>/detail')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_experiment_detail(exp_id):
    try:
        exp = CertificationDB.get_threshold_experiment(data_dir(), exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = CertificationDB.get_threshold_answers(data_dir(), exp_id)
        bag_config = CertificationDB.get_threshold_bag_config(data_dir(), exp_id)
        sniffer_user = User.query.get(exp.get('sniffer_id'))
        return jsonify({'success': True, 'data': {
            'experiment': exp,
            'answers': answers,
            'bag_config': bag_config,
            'sniffer_name': sniffer_user.display_name if sniffer_user else '未知',
            'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE,
        }})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
