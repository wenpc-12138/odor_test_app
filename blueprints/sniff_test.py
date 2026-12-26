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

bp = Blueprint('sniff_test', __name__)


@bp.route('/threshold/sniff/<int:experiment_id>')
@login_required
def threshold_sniff(experiment_id):
    exp_type = request.args.get('type', '')
    if exp_type == 'select':

        exp = SelectExperimentDB.get_threshold_experiment(data_dir(), experiment_id)
        if not exp:
            exp = CertificationDB.get_threshold_experiment(data_dir(), experiment_id)
    else:
        exp = CertificationDB.get_threshold_experiment(data_dir(), experiment_id)
        if not exp:
            exp = SelectExperimentDB.get_threshold_experiment(data_dir(), experiment_id)
    if not exp:
        flash('实验不存在', 'error')
        target = 'personnel.admin_personnel' if session.get('role') == 'admin' else 'personnel.pc_personnel'
        return redirect(url_for(target))
    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    personnel_url = '/admin/personnel' if is_admin else '/pc/personnel'
    return render_template('threshold_sniff.html', experiment_id=experiment_id, exp_type=exp_type,
                           personnel_url=personnel_url, is_admin=is_admin,
                           user_role=user_role)


@bp.route('/api/personnel/create_test', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_create_olfactory_test():
    data = request.json
    user_id = data.get('user_id')
    sniffer_id = data.get('sniffer_id')

    user = User.query.get_or_404(user_id)
    if not sniffer_id:
        sniffer_id = user.sniffer_id
    if not sniffer_id:
        return jsonify({'success': False, 'message': '该用户未关联嗅辨员'})


    existing = SnifferOlfactoryTest.query.filter_by(
        test_user_id=user_id
    ).filter(
        SnifferOlfactoryTest.phase.in_(['config', 'testing'])
    ).order_by(SnifferOlfactoryTest.created_at.desc()).first()
    if existing:
        return jsonify({
            'success': True, 'test_id': existing.id, 'test_round': existing.test_round,
            'message': '已存在进行中的考核，直接复用'
        })


    total_tests = SnifferOlfactoryTest.query.filter_by(test_user_id=user_id).count()
    test_round = total_tests + 1

    test = SnifferOlfactoryTest(
        sniffer_id=sniffer_id,
        test_user_id=user_id,
        test_date=date.today(),
        test_round=test_round,
        operator_id=session['user_id']
    )
    db.session.add(test)
    db.session.commit()

    return jsonify({'success': True, 'test_id': test.id, 'test_round': test_round})


@bp.route('/api/personnel/submit_result', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_submit_olfactory_result():
    data = request.json
    test_id = data.get('test_id')
    results = data.get('results', {})                                

    test = SnifferOlfactoryTest.query.get_or_404(test_id)

    for key in ODORANTS:
        if key in results:
            setattr(test, key, results[key])


    all_passed = all(
        getattr(test, key) == 'pass'
        for key in ODORANTS
    )
    test.passed = all_passed
    db.session.commit()

    return jsonify({'success': True, 'passed': all_passed})


@bp.route('/api/certification/start_test', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_start_test():
    data = request.json
    user_id = data.get('user_id')
    sniffer_id = data.get('sniffer_id')
    age = data.get('age')
    health_status = data.get('health_status', '')
    notes = data.get('notes', '')

    correct_config = data.get('correct_config', {})

    user = User.query.get_or_404(user_id)
    if not sniffer_id:
        sniffer_id = user.sniffer_id
    if not sniffer_id:
        return jsonify({'success': False, 'message': '该用户未关联嗅辨员'})


    existing_cert = SnifferCertification.query.filter_by(
        sniffer_id=sniffer_id, status='valid'
    ).first()
    if existing_cert:
        return jsonify({'success': False, 'message': '该嗅辨员已持有有效上岗证，无需再次考核'})

    if not age:
        return jsonify({'success': False, 'message': '请填写年龄'})
    if int(age) < 18 or int(age) > 45:
        return jsonify({'success': False, 'message': '年龄需在18-45之间'})

    if len(correct_config) != 5:
        return jsonify({'success': False, 'message': '请为5种物质分别配置正确答案'})


    for key in ODORANTS:
        bags = correct_config.get(key, [])
        if len(bags) != 2:
            return jsonify({'success': False, 'message': f'{ODORANTS[key]}：需配置2个正确袋号'})
        for bag in bags:
            if bag not in ('A', 'B', 'C', 'D', 'E'):
                return jsonify({'success': False, 'message': f'{ODORANTS[key]}：袋号无效'})


    cert_prefs = data.get('cert_prefs', {})
    cert_prefs_json = json.dumps(cert_prefs, ensure_ascii=False) if cert_prefs else None


    test = SnifferOlfactoryTest.query.filter_by(
        test_user_id=user_id, phase='config'
    ).order_by(SnifferOlfactoryTest.created_at.desc()).first()

    if test:

        test_round = test.test_round
        test.age = age
        test.health_status = health_status
        test.phase = 'testing'
        test.correct_config_json = json.dumps(correct_config, ensure_ascii=False)
        test.cert_prefs_json = cert_prefs_json
        test.notes = notes
        test.operator_id = session['user_id']
        db.session.commit()
    else:

        total_tests = SnifferOlfactoryTest.query.filter_by(test_user_id=user_id).count()
        test_round = total_tests + 1
        test = SnifferOlfactoryTest(
            sniffer_id=sniffer_id,
            test_user_id=user_id,
            test_date=date.today(),
            test_round=test_round,
            operator_id=session['user_id'],
            age=age,
            health_status=health_status,
            phase='testing',
            correct_config_json=json.dumps(correct_config, ensure_ascii=False),
            cert_prefs_json=cert_prefs_json,
            notes=notes
        )
        db.session.add(test)
        db.session.commit()

    return jsonify({
        'success': True,
        'test_id': test.id,
        'test_round': test_round,
        'message': f'考核已创建，第{test_round}次考核'
    })


@bp.route('/api/certification/submit_mobile_answers', methods=['POST'])
@login_required
@role_required('sniffer', 'admin')
def api_cert_submit_mobile_answers():
    data = request.json
    test_id = data.get('test_id')
    answers = data.get('answers', {})                                 

    sniffer_id = session.get('sniffer_id')
    test = SnifferOlfactoryTest.query.get_or_404(test_id)
    role = session.get('role')
    if role != 'admin' and test.sniffer_id != sniffer_id:
        return jsonify({'success': False, 'message': '该考核不属于当前用户'})

    if test.phase != 'testing':
        return jsonify({'success': False, 'message': '该考核不在答题阶段'})

    if len(answers) == 0:
        return jsonify({'success': False, 'message': '请至少选择1种物质'})

    correct_config = test.correct_config
    results = {}
    selected_strs = {}


    for key in answers:
        if key not in ODORANTS:
            continue
        user_bags = set(answers.get(key, []))
        correct_bags = set(correct_config.get(key, []))
        is_pass = user_bags == correct_bags
        results[key] = 'pass' if is_pass else 'fail'
        selected_strs[key] = ','.join(sorted(user_bags)) if user_bags else ''


    for key in ODORANTS:
        if key not in results:
            existing = getattr(test, key)
            if existing:
                results[key] = existing

    is_final = len(results) == 5              
    all_passed = is_final and all(v == 'pass' for k, v in results.items())
    _need_pdf = False
    cert_record = None


    for key in selected_strs:
        setattr(test, key, results[key])

    if is_final:
        attempt_count = test.attempt_count + 1

        all_selected = {}
        for k in ODORANTS:
            all_selected[k] = selected_strs.get(k, '')
        attempt = SnifferTestAttempt(
            test_id=test_id,
            attempt_number=attempt_count,
            answers_json=json.dumps(answers, ensure_ascii=False),
            methyl_cyclopentanone_selected=selected_strs.get('methyl_cyclopentanone'),
            beta_phenylethanol_selected=selected_strs.get('beta_phenylethanol'),
            gamma_undecalactone_selected=selected_strs.get('gamma_undecalactone'),
            beta_methylindole_selected=selected_strs.get('beta_methylindole'),
            isovaleric_acid_selected=selected_strs.get('isovaleric_acid'),
            methyl_cyclopentanone_result=results.get('methyl_cyclopentanone'),
            beta_phenylethanol_result=results.get('beta_phenylethanol'),
            gamma_undecalactone_result=results.get('gamma_undecalactone'),
            beta_methylindole_result=results.get('beta_methylindole'),
            isovaleric_acid_result=results.get('isovaleric_acid'),
            passed=all_passed
        )
        db.session.add(attempt)
        test.passed = all_passed

        if all_passed:
            test.phase = 'completed'

            sniffer = test.sniffer
            cert_prefs = test.cert_prefs
            cert_number = cert_prefs.get('cert_number', '') or f'CERT-{sniffer.code}-{datetime.now().strftime("%Y%m%d%H%M")}'
            validity_years = cert_prefs.get('validity_years', 3) if cert_prefs else 3
            expiry_date_val = date.today().replace(year=date.today().year + validity_years)
            existing = SnifferCertification.query.filter_by(sniffer_id=test.sniffer_id).first()
            if existing:
                existing.cert_number = cert_number
                existing.issue_date = date.today()
                existing.expiry_date = expiry_date_val
                existing.status = 'valid'
                existing.issue_by = cert_prefs.get('issue_by', '内部考核') if cert_prefs else '内部考核'
                existing.latest_test_id = test.id
                existing.source = 'test'
                existing.notes = cert_prefs.get('notes', '') if cert_prefs else ''
                existing.updated_at = datetime.now()
                cert_record = existing
            else:
                cert_record = SnifferCertification(
                    sniffer_id=test.sniffer_id,
                    cert_number=cert_number,
                    issue_date=date.today(),
                    expiry_date=expiry_date_val,
                    status='valid',
                    issue_by=cert_prefs.get('issue_by', '内部考核') if cert_prefs else '内部考核',
                    latest_test_id=test.id,
                    source='test',
                    notes=cert_prefs.get('notes', '') if cert_prefs else ''
                )
                db.session.add(cert_record)

            sniffer.qualification_date = date.today()

            _need_pdf = True

    db.session.commit()


    if is_final and all_passed and _need_pdf:
        try:
            pdf_filename = generate_cert_pdf(cert_record, test)
            cert_record.pdf_path = pdf_filename
            db.session.commit()
        except Exception as e:
            import traceback
            traceback.print_exc()

    return jsonify({
        'success': True,
        'final': is_final,
        'passed': all_passed,
        'answered_count': len(answers),
        'total_count': len(results),
        'results': results,
        'message': '恭喜全部通过！' if all_passed else ('全部完成但未通过，可重新尝试' if is_final else f'已保存 {len(results)}/5 题答案')
    })


@bp.route('/api/certification/get_test_mobile/<int:test_id>')
@login_required
@role_required('sniffer', 'admin')
def api_cert_get_test_mobile(test_id):
    test = SnifferOlfactoryTest.query.get_or_404(test_id)
    sniffer_id = session.get('sniffer_id')
    role = session.get('role')

    if role != 'admin' and test.sniffer_id != sniffer_id:
        return jsonify({'success': False, 'message': '无权访问'})

    attempts = []
    for a in test.attempts.all():
        attempts.append({
            'id': a.id,
            'attempt_number': a.attempt_number,
            'passed': a.passed,
            'selected_dict': a.selected_dict,
            'result_dict': a.result_dict,
            'submitted_at': a.submitted_at.strftime('%Y-%m-%d %H:%M') if a.submitted_at else ''
        })

    return jsonify({
        'success': True,
        'test': {
            'id': test.id,
            'sniffer_id': test.sniffer_id,
            'test_round': test.test_round,
            'test_date': str(test.test_date),
            'age': test.age,
            'health_status': test.health_status,
            'phase': test.phase,
            'passed': test.passed,
            'notes': test.notes or '',
            'sniffer_name': test.sniffer.name if test.sniffer else '',
            'user_name': test.test_user.display_name if test.test_user else '',
            'correct_config': test.correct_config,
            'config_bags': test.correct_config,          
            'cert_prefs': test.cert_prefs,
        },
        'attempts': attempts,
        'odorants': ODORANTS
    })


@bp.route('/api/certification/test/<int:test_id>/reset', methods=['POST'])
@login_required
@role_required('sniffer', 'admin')
def api_cert_reset_test(test_id):
    test = SnifferOlfactoryTest.query.get_or_404(test_id)


    role = session.get('role')
    sniffer_id = session.get('sniffer_id')
    if role != 'admin' and test.sniffer_id != sniffer_id:
        return jsonify({'success': False, 'message': '无权操作'})

    test.phase = 'testing'

    for key in ODORANTS:
        setattr(test, key, None)
    test.passed = False
    db.session.commit()
    return jsonify({'success': True, 'message': '考核已重置，可重新答题'})


@bp.route('/api/certification/manual_record', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_manual_record():
    data = request.json
    test_id = data.get('test_id')
    results = data.get('results', {})
    selected = data.get('selected', {})
    passed = data.get('passed', False)

    test = SnifferOlfactoryTest.query.get_or_404(test_id)
    for key in ODORANTS:
        if key in results:
            setattr(test, key, results[key])
    test.passed = passed
    if passed:
        test.phase = 'completed'

    attempt_count = test.attempt_count + 1
    attempt = SnifferTestAttempt(
        test_id=test_id,
        attempt_number=attempt_count,
        answers_json=json.dumps(selected, ensure_ascii=False),
        methyl_cyclopentanone_selected=selected.get('methyl_cyclopentanone', ''),
        beta_phenylethanol_selected=selected.get('beta_phenylethanol', ''),
        gamma_undecalactone_selected=selected.get('gamma_undecalactone', ''),
        beta_methylindole_selected=selected.get('beta_methylindole', ''),
        isovaleric_acid_selected=selected.get('isovaleric_acid', ''),
        methyl_cyclopentanone_result=results.get('methyl_cyclopentanone'),
        beta_phenylethanol_result=results.get('beta_phenylethanol'),
        gamma_undecalactone_result=results.get('gamma_undecalactone'),
        beta_methylindole_result=results.get('beta_methylindole'),
        isovaleric_acid_result=results.get('isovaleric_acid'),
        passed=passed
    )
    db.session.add(attempt)
    db.session.commit()

    return jsonify({'success': True, 'message': '结果已记录'})


@bp.route('/api/certification/update_cert/<int:cert_id>', methods=['PUT'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_update(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    data = request.json
    if 'issue_date' in data:
        cert.issue_date = datetime.strptime(data['issue_date'], '%Y-%m-%d').date()
    if 'expiry_date' in data:
        cert.expiry_date = datetime.strptime(data['expiry_date'], '%Y-%m-%d').date()
    if 'status' in data:
        cert.status = data['status']
    if 'notes' in data:
        cert.notes = data['notes']
    cert.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': '上岗证信息已更新'})


@bp.route('/mobile/test/<int:test_id>')
@login_required
@role_required('sniffer', 'admin')
def mobile_olfactory_test(test_id):
    test = SnifferOlfactoryTest.query.get_or_404(test_id)
    sniffer_id = session.get('sniffer_id')
    role = session.get('role')

    if role != 'admin' and test.sniffer_id != sniffer_id:
        return '该考核不属于当前用户', 403


    if role != 'admin' and test.phase == 'testing':
        has_valid_cert = SnifferCertification.query.filter_by(
            sniffer_id=sniffer_id, status='valid'
        ).first() is not None
        if has_valid_cert:
            from flask import flash, redirect, url_for
            return '您已持有有效上岗证，无需再次考核', 403

    if test.phase not in ('testing', 'completed'):
        return render_template('mobile_olfactory_test.html', test=test, answered={}, odorants=ODORANTS)


    answered = {}
    latest_attempt = test.attempts.order_by(SnifferTestAttempt.created_at.desc()).first()
    if latest_attempt and latest_attempt.answers_dict:
        for key in ODORANTS:
            user_bags = latest_attempt.answers_dict.get(key, [])
            correct_bags = test.correct_config.get(key, [])
            if user_bags:
                is_correct = set(user_bags) == set(correct_bags)
                answered[key] = {
                    'selected': ','.join(sorted(user_bags)),
                    'correct': is_correct,
                }

    return render_template('mobile_olfactory_test.html',
                           test=test, answered=answered, odorants=ODORANTS)


@bp.route('/api/mobile/submit_olfactory_answer', methods=['POST'])
@login_required
@role_required('sniffer', 'admin')
def api_submit_olfactory_answer():
    data = request.json
    test_id = data.get('test_id')
    odorant_key = data.get('odorant_key')
    selected_bag = data.get('selected_bag')
    correct_bag = data.get('correct_bag')

    sniffer_id = session.get('sniffer_id')
    test = SnifferOlfactoryTest.query.get_or_404(test_id)
    role = session.get('role')
    if role != 'admin' and test.sniffer_id != sniffer_id:
        return jsonify({'success': False, 'message': '该考核不属于当前用户'})


    existing = SnifferOlfactoryAnswer.query.filter_by(
        test_id=test_id, sniffer_id=sniffer_id, odorant_key=odorant_key
    ).first()
    if existing:
        return jsonify({'success': False, 'message': '该题目已提交'})

    is_correct = (selected_bag == correct_bag)

    answer = SnifferOlfactoryAnswer(
        test_id=test_id,
        sniffer_id=sniffer_id,
        odorant_key=odorant_key,
        presented_bag=correct_bag,
        selected_bag=selected_bag,
        is_correct=is_correct,
    )
    db.session.add(answer)


    setattr(test, odorant_key, 'pass' if is_correct else 'fail')


    answered_count = SnifferOlfactoryAnswer.query.filter_by(test_id=test_id).count()
    if answered_count >= len(ODORANTS):
        all_passed = all(
            getattr(test, key) == 'pass' for key in ODORANTS
        )
        test.passed = all_passed

    db.session.commit()

    return jsonify({
        'success': True,
        'is_correct': is_correct,
        'all_answered': answered_count >= len(ODORANTS),
        'test_passed': test.passed,
    })
