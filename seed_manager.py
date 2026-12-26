# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import sys, os, math, random, json
random.seed(42)

os.chdir(r'c:\Users\wenpc\CodeBuddy\20260516092753\odor_test_app')
sys.path.insert(0, r'c:\Users\wenpc\CodeBuddy\20260516092753\odor_test_app')

from app import app, db
from models import (
    User, Experiment, Sniffer, ExperimentSniffer,
    DilutionRound, SnifferResult, SnifferRoundAssignment, FinalResult
)
from datetime import date, datetime
from gb_round import gb_round


def create_stationary_experiment(sample_code, sample_name, bag_volume,
                                  env_temp, env_humidity, analysis_date,
                                  initial_dilution, sniffer_patterns):
    commission_no = 'WT-2026-01'


    exp = Experiment(
        commission_no=commission_no,
        sample_code=sample_code,
        sample_name=sample_name,
        sample_type='stationary',
        sampling_date=analysis_date,
        sampling_location='固定污染源排放口',
        sampling_method='真空瓶采样法',
        analysis_date=analysis_date,
        env_temperature=env_temp,
        env_humidity=env_humidity,
        initial_dilution=initial_dilution,
        bag_volume=bag_volume,
        status='completed',
        method_standard='环境空气和废气 臭气的测定 三点比较式臭袋法 HJ 1262-2022',
        preparer1_id=2,                
        preparer2_id=10,                
        notes=f'委托单WT-2026-01，{sample_name}'
    )
    db.session.add(exp)
    db.session.flush()            


    for so in range(1, 5):
        es = ExperimentSniffer(
            experiment_id=exp.id,
            sniffer_id=so,
            sniffer_order=so
        )
        db.session.add(es)


    all_dils = set()
    for so in range(1, 5):
        pat = sniffer_patterns[so]
        all_dils.update(pat['correct_dils'])
        if pat['wrong_dil']:
            all_dils.add(pat['wrong_dil'])
    all_dils = sorted(all_dils)


    bag_options = ['A', 'B', 'C']
    round_map = {}                                      

    for rn, dil in enumerate(all_dils, 1):
        for sub in [1, 2]:
            correct_bag = random.choice(bag_options)
            other_bags = [b for b in bag_options if b != correct_bag]

            dr = DilutionRound(
                experiment_id=exp.id,
                round_number=rn,
                sub_round_number=sub,
                expected_sub_rounds=2,
                dilution_factor=dil,
                correct_bag=correct_bag,
                status='completed'
            )
            db.session.add(dr)
            db.session.flush()
            round_map[(dil, sub)] = dr


            for so in range(1, 5):
                ind_bag = random.choice(bag_options)
                sra = SnifferRoundAssignment(
                    round_id=dr.id,
                    sniffer_id=so,
                    correct_bag=ind_bag
                )
                db.session.add(sra)


            for so in range(1, 5):
                pat = sniffer_patterns[so]
                ind_bag = SnifferRoundAssignment.query.filter_by(
                    round_id=dr.id, sniffer_id=so
                ).first().correct_bag


                if dil in pat['correct_dils']:
                    is_correct = True
                    selected_bag = ind_bag      
                elif pat['wrong_dil'] and dil >= pat['wrong_dil']:
                    is_correct = False

                    wrong_bags = [b for b in bag_options if b != ind_bag]
                    selected_bag = random.choice(wrong_bags)
                else:

                    is_correct = True
                    selected_bag = ind_bag


                confidence = 'certain'
                if is_correct and random.random() < 0.3:
                    confidence = 'uncertain'

                sr = SnifferResult(
                    round_id=dr.id,
                    sniffer_id=so,
                    experiment_id=exp.id,
                    repetition=1,
                    selected_bag=selected_bag,
                    confidence=confidence,
                    is_correct=is_correct
                )
                db.session.add(sr)

    db.session.flush()



    personal_thresholds = []
    for so in range(1, 5):
        pat = sniffer_patterns[so]
        if not pat['correct_dils']:
            continue          

        a1 = max(pat['correct_dils'])
        a2 = pat['wrong_dil'] if pat['wrong_dil'] else a1 * 3
        xi = (math.log10(a1) + math.log10(a2)) / 2
        personal_thresholds.append({
            'sniffer_id': so,
            'threshold': gb_round(xi, 6),
            'correct_max': a1,
            'wrong_first': a2 if pat['wrong_dil'] else a2
        })

    if len(personal_thresholds) >= 4:
        avg_x = sum(p['threshold'] for p in personal_thresholds) / len(personal_thresholds)
        y = gb_round(10 ** avg_x)
        result_type = 'quantitative'
        odor_conc = str(y)
        calc_detail = (
            f'个人嗅觉阈值Xi = (lg a1 + lg a2)/2\n' +
            '\n'.join([f"嗅辨员{p['sniffer_id']}: a1={p['correct_max']}, a2={p['wrong_first']}, Xi={p['threshold']:.4f}" for p in personal_thresholds]) +
            f'\n平均嗅觉阈值 X_avg = {avg_x:.4f}' +
            f'\n臭气浓度 Y = 10^X_avg = {y}'
        )
    else:
        result_type = 'below_detection'
        odor_conc = '<10'
        avg_x = 0
        calc_detail = '所有嗅辨员在初始稀释倍数10下均未正确辨识，臭气浓度低于检出限'

    fr = FinalResult(
        experiment_id=exp.id,
        odor_concentration=odor_conc,
        result_type=result_type,
        m_values_json=None,
        personal_thresholds_json=json.dumps(personal_thresholds, ensure_ascii=False),
        alpha=None,
        beta=None,
        calculation_detail=calc_detail,
        calculated_at=datetime.now()
    )
    db.session.add(fr)

    print(f'  {sample_code}: 浓度={odor_conc}, 嗅辨={len(personal_thresholds)}人, 稀释轮次={len(all_dils)}')
    return exp


def main():
    with app.app_context():
        today = date.today()






        p1 = {
            1: {'correct_dils': [10, 30, 100], 'wrong_dil': 300},
            2: {'correct_dils': [10, 30, 100], 'wrong_dil': 300},
            3: {'correct_dils': [10, 30], 'wrong_dil': 100},
            4: {'correct_dils': [10, 30], 'wrong_dil': 100},
        }



        p2 = {
            1: {'correct_dils': [10, 30, 100, 300, 1000], 'wrong_dil': 3000},
            2: {'correct_dils': [10, 30, 100, 300], 'wrong_dil': 1000},
            3: {'correct_dils': [10, 30, 100, 300], 'wrong_dil': 1000},
            4: {'correct_dils': [10, 30, 100], 'wrong_dil': 300},
        }



        p3 = {
            1: {'correct_dils': [10, 30], 'wrong_dil': 100},
            2: {'correct_dils': [10], 'wrong_dil': 30},
            3: {'correct_dils': [10], 'wrong_dil': 30},
            4: {'correct_dils': [10], 'wrong_dil': 30},
        }



        p4 = {
            1: {'correct_dils': [], 'wrong_dil': 10},
            2: {'correct_dils': [], 'wrong_dil': 10},
            3: {'correct_dils': [], 'wrong_dil': 10},
            4: {'correct_dils': [], 'wrong_dil': 10},
        }

        samples = [
            ('WT-2026-01-001', '固定污染源废气-排放口A', p1, 3.0, 25.0, 52.0),
            ('WT-2026-01-002', '固定污染源废气-排放口B', p2, 3.0, 26.0, 55.0),
            ('WT-2026-01-003', '固定污染源废气-排放口C', p3, 3.0, 24.0, 50.0),
            ('WT-2026-01-004', '固定污染源废气-排放口D', p4, 3.0, 23.0, 48.0),
        ]

        print('=' * 60)
        print('  生成 WT-2026-01 委托单 - 4个固定污染源样品')
        print('=' * 60)

        for sample_code, sample_name, patterns, bag_vol, temp, hum in samples:
            create_stationary_experiment(
                sample_code=sample_code,
                sample_name=sample_name,
                bag_volume=bag_vol,
                env_temp=temp,
                env_humidity=hum,
                analysis_date=today,
                initial_dilution=10,
                sniffer_patterns=patterns
            )

        db.session.commit()
        print('=' * 60)
        print('  全部数据已生成并提交！')
        print('=' * 60)


if __name__ == '__main__':
    main()
