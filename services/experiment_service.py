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

from models import (db, User, Experiment, Sniffer, ExperimentSniffer,
                    DilutionRound, SnifferResult, SnifferRoundAssignment, FinalResult,
                    ExperimentWorkflow, SnifferOlfactoryTest, SnifferOlfactoryAnswer,
                    SnifferTestAttempt, SnifferCertification, AppSetting, ODORANTS, AuditLog)
from audit_logger import record_audit
from calculator import HJ1262Calculator
from db_manager import PersonnelDB, CertificationDB, AccountDB, SelectExperimentDB, _get_conn
from gb_round import gb_round

from common.constants import SUB_ROUND_LABELS, THRESHOLD_DILUTION_SEQUENCE, get_sub_round_label
from common.paths import data_dir
from logger_config import get_logger

_app_log = get_logger('app')
def _calc_exp_t_tests(experiments, rounds_by_exp=None):
    exp_t_test = {}
    stationary_exps = [e for e in experiments if e.sample_type == 'stationary']
    if not stationary_exps:
        return exp_t_test

    stationary_ids = [e.id for e in stationary_exps]


    if rounds_by_exp:
        st_rounds_by_exp = {eid: rds for eid, rds in rounds_by_exp.items() if eid in stationary_ids}
    else:
        all_st_rounds = DilutionRound.query.filter(
            DilutionRound.experiment_id.in_(stationary_ids)
        ).order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
        st_rounds_by_exp = {}
        for rd in all_st_rounds:
            st_rounds_by_exp.setdefault(rd.experiment_id, []).append(rd)


    all_st_es = ExperimentSniffer.query.filter(
        ExperimentSniffer.experiment_id.in_(stationary_ids)
    ).all()
    st_sniffer_ids = set(es.sniffer_id for es in all_st_es)
    st_sniffers_map = {}
    if st_sniffer_ids:
        for s in Sniffer.query.filter(Sniffer.id.in_(st_sniffer_ids)).all():
            st_sniffers_map[s.id] = s
    st_sniffers_by_exp = {}
    for es in all_st_es:
        s = st_sniffers_map.get(es.sniffer_id)
        if s:
            st_sniffers_by_exp.setdefault(es.experiment_id, []).append(s)


    for exp in stationary_exps:
        rounds = st_rounds_by_exp.get(exp.id, [])
        sniffers = st_sniffers_by_exp.get(exp.id, [])
        t_result = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers)
        if 'error' in t_result:
            exp_t_test[exp.id] = {'passed': None, 'conclusion': t_result['error'], 'error': True}
        else:
            exp_t_test[exp.id] = {
                'passed': t_result.get('passed', False),
                'conclusion': t_result.get('conclusion', ''),
                'error': False
            }

    return exp_t_test

def _calc_stationary_result_direct(exp):
    rounds = exp.rounds.order_by(DilutionRound.round_number).all()
    sniffer_results = {}
    for rd in rounds:
        results = SnifferResult.query.filter_by(round_id=rd.id).all()
        for r in results:
            sid = str(r.sniffer_id)
            if sid not in sniffer_results:
                sniffer_results[sid] = []
            sniffer_results[sid].append({
                'dilution_factor': rd.dilution_factor,
                'is_correct': r.is_correct,
                'selected_bag': r.selected_bag,
                'round_number': rd.round_number
            })
    return HJ1262Calculator.process_stationary_experiment(
        {'sniffer_results': sniffer_results})

def _calc_ambient_result_direct(exp):
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    round_groups = {}
    for rd in rounds:
        key = rd.round_number
        if key not in round_groups:
            round_groups[key] = {'dilution_factor': rd.dilution_factor, 'results': []}
        sub_results = SnifferResult.query.filter_by(round_id=rd.id).all()
        for r in sub_results:
            round_groups[key]['results'].append({
                'is_correct': r.is_correct,
                'confidence': r.confidence
            })

    round_data = []
    for rn in sorted(round_groups.keys()):
        g = round_groups[rn]
        result_list = g['results']
        while len(result_list) < exp.sniffer_count * exp.repetition_count:
            result_list.append({'is_correct': False, 'confidence': 'certain'})
        round_data.append({
            'round_number': rn,
            'dilution_factor': g['dilution_factor'],
            'results': result_list
        })
    return HJ1262Calculator.process_ambient_experiment(round_data)

def _try_auto_calculate(exp):
    if exp.sample_type in ('ambient', 'fugitive'):
        result = _calc_ambient_result(exp)
        if result['status'] == 'complete':
            _save_final_result(exp, result)
            result['auto_calc'] = True
        return result


    rounds = exp.rounds.order_by(
        DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(
        ExperimentSniffer.experiment_id == exp.id
    ).order_by(ExperimentSniffer.sniffer_order).all()

    t_result = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers)

    if 'error' not in t_result and not t_result['passed']:

        if not exp.extra_round_added:
            _add_extra_rounds(exp)
            return {
                'status': 'need_extra_round',
                'auto_calc': True,
                'message': (
                    f' t检验结果表明两次嗅辨阈值存在显著性差异 '
                    f'(|t|={t_result["t_stat"]}≥{t_result["t_crit"]}=t({t_result["df"]},0.05))，'
                    f'已自动补充第3次实验。请完成第3次配气后系统将自动计算。'
                ),
                't_stat': t_result['t_stat'],
                't_crit': t_result['t_crit'],
                'df': t_result['df'],
            }
        else:

            best = HJ1262Calculator.select_best_stationary_pair(rounds, sniffers)
            if 'error' in best:
                return {'status': 'error', 'auto_calc': True,
                        'message': best['error']}

            selected_subs = best['selected_subs']
            result = _calc_stationary_result(exp, selected_sub_rounds=selected_subs)

            if result['status'] == 'complete':
                _save_final_result(
                    exp, result,
                    selected_sub_rounds=best['selected_subs_str'])
                result['selected_sub_rounds'] = best['selected_subs_str']
                result['t_test_passed'] = best['passed']
                result['auto_calc'] = True
                if best['passed']:
                    result['message'] = (
                        f' 已选用第{selected_subs[0]}、{selected_subs[1]}次实验数据'
                        f'（t检验通过，|t|={best["t_stat"]}）')
                else:
                    result['message'] = (
                        f' 3组配对t检验均未通过，已选用|t|最小的一组'
                        f'（第{selected_subs[0]}、{selected_subs[1]}次，|t|={best["t_stat"]}）')

            return result


    selected_sub_rounds = [1, 2] if ('error' not in t_result and t_result['passed']) else None
    result = _calc_stationary_result(exp, selected_sub_rounds=selected_sub_rounds)

    if result['status'] == 'complete':
        _save_final_result(exp, result, selected_sub_rounds='1,2' if selected_sub_rounds else None)
        result['auto_calc'] = True

    return result

def _save_final_result(exp, result, selected_sub_rounds=None):
    existing = FinalResult.query.filter_by(experiment_id=exp.id).first()
    if existing:
        db.session.delete(existing)
        db.session.flush()

    fr = FinalResult(
        experiment_id=exp.id,
        odor_concentration=result.get('odor_concentration'),
        result_type='quantitative',
        termination_round=result.get('termination_round'),
        m_values_json=json.dumps(result.get('m_values', []), ensure_ascii=False),
        personal_thresholds_json=json.dumps(
            result.get('personal_thresholds', []), ensure_ascii=False),
        alpha=result.get('alpha'),
        beta=result.get('beta'),
        calculation_detail=result.get('calculation', ''),
        selected_sub_rounds=selected_sub_rounds,
    )
    db.session.add(fr)
    exp.status = 'completed'
    db.session.commit()

def _analyze_ambient_dilution_level(exp, round_number):

    all_sub_rounds = DilutionRound.query.filter_by(
        experiment_id=exp.id, round_number=round_number
    ).order_by(DilutionRound.sub_round_number).all()

    if not all_sub_rounds:
        return {'round_number': round_number, 'need_next_round': True,
                'message': f'第{round_number}轮 无数据'}


    all_results = []
    for srd in all_sub_rounds:
        results = SnifferResult.query.filter_by(round_id=srd.id).all()
        for r in results:
            all_results.append({
                'is_correct': r.is_correct,
                'confidence': r.confidence,
                'sniffer_id': r.sniffer_id,
                'sub_round': srd.sub_round_number
            })

    result_list = [{'is_correct': r['is_correct'], 'confidence': r['confidence']}
                   for r in all_results]


    expected = exp.sniffer_count * exp.repetition_count
    while len(result_list) < expected:
        result_list.append({'is_correct': False, 'confidence': 'certain'})

    m_value = HJ1262Calculator.calc_m_value(result_list)

    dilution = all_sub_rounds[0].dilution_factor

    need_next = m_value > HJ1262Calculator.M_TERMINATION
    return {
        'round_number': round_number,
        'dilution_factor': dilution,
        'sub_round_count': len(all_sub_rounds),
        'm_value': gb_round(m_value, 4),
        'need_next_round': need_next,
        'message': (
            f'稀释{dilution}({len(all_sub_rounds)}次配气) M={m_value:.4f} > 0.58，需继续下一稀释倍数'
            if need_next else
            f'稀释{dilution}({len(all_sub_rounds)}次配气) M={m_value:.4f} ≤ 0.58，达到终止条件，可计算结果'
        ),
    }

def _analyze_stationary_round(exp, rd):
    results = SnifferResult.query.filter_by(round_id=rd.id).all()

    sniffer_data = {}
    for r in results:
        sid = str(r.sniffer_id)
        if sid not in sniffer_data:
            sniffer_data[sid] = []
        sniffer_data[sid].append({
            'dilution_factor': rd.dilution_factor,
            'is_correct': r.is_correct,
            'selected_bag': r.selected_bag,
            'round_number': rd.round_number
        })

    current_round = rd.round_number

    all_rounds = exp.rounds.order_by(DilutionRound.round_number).all()
    for other_rd in all_rounds:
        if other_rd.id == rd.id:
            continue
        other_results = SnifferResult.query.filter_by(round_id=other_rd.id).all()
        for r in other_results:
            sid = str(r.sniffer_id)
            if sid not in sniffer_data:
                sniffer_data[sid] = []
            sniffer_data[sid].append({
                'dilution_factor': other_rd.dilution_factor,
                'is_correct': r.is_correct,
                'selected_bag': r.selected_bag,
                'round_number': other_rd.round_number
            })


    personal_thresholds = []
    for sid, rounds_list in sniffer_data.items():
        correct_dils = []
        wrong_dil = None
        for rd_item in sorted(rounds_list, key=lambda x: x['dilution_factor']):
            if rd_item['is_correct']:
                correct_dils.append(rd_item['dilution_factor'])
            elif wrong_dil is None:
                wrong_dil = rd_item['dilution_factor']
        if correct_dils:
            threshold = HJ1262Calculator.calc_personal_threshold(correct_dils, wrong_dil)
            if threshold is not None:
                personal_thresholds.append({
                    'sniffer_id': sid,
                    'threshold': threshold
                })

    need_next = len(personal_thresholds) < 4
    return {
        'round_number': rd.round_number,
        'dilution_factor': rd.dilution_factor,
        'personal_thresholds': len(personal_thresholds),
        'need_next_round': need_next,
        'message': (
            f'第{rd.round_number}轮 有效个人阈值{len(personal_thresholds)}个 < 4，需继续下一轮'
            if need_next else
            f'第{rd.round_number}轮 有效个人阈值≥4，可计算结果'
        ),
        'correct_bag': rd.correct_bag
    }

def _calc_ambient_result(exp):
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()


    round_groups = {}
    for rd in rounds:
        key = rd.round_number
        if key not in round_groups:
            round_groups[key] = {'dilution_factor': rd.dilution_factor, 'results': []}
        sub_results = SnifferResult.query.filter_by(round_id=rd.id).all()
        for r in sub_results:
            round_groups[key]['results'].append({
                'is_correct': r.is_correct,
                'confidence': r.confidence
            })

    round_data = []
    for rn in sorted(round_groups.keys()):
        g = round_groups[rn]
        result_list = g['results']
        while len(result_list) < exp.sniffer_count * exp.repetition_count:
            result_list.append({'is_correct': False, 'confidence': 'certain'})

        round_data.append({
            'round_number': rn,
            'dilution_factor': g['dilution_factor'],
            'results': result_list
        })

    return HJ1262Calculator.process_ambient_experiment(round_data)

def _add_extra_rounds(exp):
    all_rounds = DilutionRound.query.filter_by(
        experiment_id=exp.id
    ).order_by(DilutionRound.round_number).all()

    round_numbers = sorted(set(rd.round_number for rd in all_rounds))
    if not round_numbers:
        return

    for rn in round_numbers:

        first_rd = next(
            (rd for rd in all_rounds if rd.round_number == rn), None)
        if not first_rd:
            continue


        existing = DilutionRound.query.filter_by(
            experiment_id=exp.id, round_number=rn, sub_round_number=3
        ).first()
        if existing:
            continue


        rd3 = DilutionRound(
            experiment_id=exp.id,
            round_number=rn,
            sub_round_number=3,
            expected_sub_rounds=3,        
            dilution_factor=first_rd.dilution_factor,
            sample_volume_ml=first_rd.sample_volume_ml,
            correct_bag=first_rd.correct_bag,
            bag_a_odorous=True,
            bag_b_odorous=True,
            bag_c_odorous=True,
            status='pending'
        )
        db.session.add(rd3)


    DilutionRound.query.filter_by(
        experiment_id=exp.id
    ).update({'expected_sub_rounds': 3}, synchronize_session=False)

    exp.extra_round_added = True
    exp.status = 'pairing'          
    db.session.commit()

def _calc_stationary_result(exp, selected_sub_rounds=None):
    rounds = exp.rounds.order_by(DilutionRound.round_number).all()
    if selected_sub_rounds is not None:
        rounds = [rd for rd in rounds if rd.sub_round_number in selected_sub_rounds]
    sniffer_results = {}

    for rd in rounds:
        results = SnifferResult.query.filter_by(round_id=rd.id).all()
        for r in results:
            sid = str(r.sniffer_id)
            if sid not in sniffer_results:
                sniffer_results[sid] = []
            sniffer_results[sid].append({
                'dilution_factor': rd.dilution_factor,
                'is_correct': r.is_correct,
                'selected_bag': r.selected_bag,
                'round_number': rd.round_number
            })

    return HJ1262Calculator.process_stationary_experiment(
        {'sniffer_results': sniffer_results})
