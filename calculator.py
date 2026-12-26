# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import math
from typing import Dict, List, Tuple, Optional
from gb_round import gb_round


class HJ1262Calculator:


    WEIGHT_CORRECT_CERTAIN = 1.00          
    WEIGHT_CORRECT_UNCERTAIN = 0.33         
    WEIGHT_WRONG = 0.00                  
    M_TERMINATION = 0.58                       

    @staticmethod
    def calc_m_value(results: List[Dict]) -> float:
        if not results:
            return 0.0

        a = 0         
        b = 0             
        c = 0      

        for r in results:
            if r['is_correct']:
                if r.get('confidence') == 'uncertain':
                    b += 1
                else:
                    a += 1
            else:
                c += 1

        total = len(results)
        if total == 0:
            return 0.0
        return gb_round((HJ1262Calculator.WEIGHT_CORRECT_CERTAIN * a +
                      HJ1262Calculator.WEIGHT_CORRECT_UNCERTAIN * b +
                      HJ1262Calculator.WEIGHT_WRONG * c) / total, 4)

    @staticmethod
    def calc_personal_threshold(correct_dilutions: List[int],
                                wrong_dilution: Optional[int]) -> Optional[float]:
        if not correct_dilutions:
            return None

        a1 = max(correct_dilutions)
        if wrong_dilution is None:

            a2 = a1 * 3           
        else:
            a2 = wrong_dilution

        xi = (math.log10(a1) + math.log10(a2)) / 2
        return gb_round(xi, 6)

    @staticmethod
    def calc_ambient_odor_concentration(m1: float, m2: float,
                                        t1: int, t2: int) -> float:
        if m1 == m2:

            return float(t1)


        alpha = (m1 - HJ1262Calculator.M_TERMINATION) / (m1 - m2)

        beta = math.log10(t2 / t1)

        y = t1 * (10 ** (alpha * beta))
        return gb_round(y)

    @staticmethod
    def calc_stationary_odor_concentration(personal_thresholds: List[float]) -> Optional[float]:
        if not personal_thresholds or len(personal_thresholds) < 4:
            return None

        n = len(personal_thresholds)
        avg_x = sum(personal_thresholds) / n
        y = 10 ** avg_x
        return gb_round(y)

    @staticmethod
    def calc_stationary_t_test(rounds: List, sniffers: List) -> Dict:
        import math
        from models import SnifferResult


        rd_sniff = {}                                                          
        for rd in rounds:
            key = (rd.dilution_factor, rd.sub_round_number)
            if key not in rd_sniff:
                rd_sniff[key] = {}
            results = SnifferResult.query.filter_by(round_id=rd.id).all()
            for sr in results:
                rd_sniff[key][sr.sniffer_id] = sr


        dil_seq = sorted(set(d for d, _ in rd_sniff.keys()))
        all_subs = sorted(set(s for _, s in rd_sniff.keys()))
        if len(all_subs) < 2:
            return {'error': '数据不足：需要两组实验数据进行t检验'}


        personal_xi = {}                               
        for s in sniffers:
            for sn in all_subs[:2]:
                cds, wd = [], None
                for dil in dil_seq:
                    sr = rd_sniff.get((dil, sn), {}).get(s.id)
                    if sr and sr.selected_bag:
                        if sr.is_correct:
                            cds.append(dil)
                        elif wd is None:
                            wd = dil
                if cds:
                    a1 = max(cds)
                    a2 = a1 * 3 if wd is None else wd
                    personal_xi[(s.id, sn)] = gb_round(
                        (math.log10(a1) + math.log10(a2)) / 2, 4)


        sn1, sn2 = all_subs[0], all_subs[1]
        xi_round1 = {}
        xi_round2 = {}
        for s in sniffers:
            x1 = personal_xi.get((s.id, sn1))
            x2 = personal_xi.get((s.id, sn2))
            if x1 is not None and x2 is not None:
                xi_round1[s.name] = x1
                xi_round2[s.name] = x2

        if len(xi_round1) < 3:
            return {'error': f'数据不足：两次实验均有Xi的嗅辨员不足3人（当前{len(xi_round1)}人）'}


        ids_both = list(xi_round1.keys())
        n_t = len(ids_both)
        df = n_t - 1
        xi1_vals = [xi_round1[name] for name in ids_both]
        xi2_vals = [xi_round2[name] for name in ids_both]


        diffs = {name: gb_round(xi_round2[name] - xi_round1[name], 4) for name in ids_both}
        diff_vals = list(diffs.values())
        md = gb_round(sum(diff_vals) / n_t, 4)


        xbar1 = gb_round(sum(xi1_vals) / n_t, 4)
        xbar2 = gb_round(sum(xi2_vals) / n_t, 4)


        s1 = gb_round(math.sqrt(sum((x - xbar1) ** 2 for x in xi1_vals) / (n_t - 1)), 4)
        s2 = gb_round(math.sqrt(sum((x - xbar2) ** 2 for x in xi2_vals) / (n_t - 1)), 4)


        rel_dev1 = gb_round(s1 / xbar1, 4) if xbar1 != 0 else None
        rel_dev2 = gb_round(s2 / xbar2, 4) if xbar2 != 0 else None


        ss1 = sum((xi_round1[name] - xbar1) ** 2 for name in ids_both)
        ss2 = sum((xi_round2[name] - xbar2) ** 2 for name in ids_both)
        cov_sum = sum((xi_round1[name] - xbar1) * (xi_round2[name] - xbar2) for name in ids_both)
        gamma = gb_round(cov_sum / math.sqrt(ss1 * ss2), 4) if ss1 > 0 and ss2 > 0 else 0


        numerator = abs(xbar1 - xbar2)
        denom_inner = s1 ** 2 + s2 ** 2 - 2 * gamma * s1 * s2
        if denom_inner <= 0:
            denom_inner = 1e-10
        denom = math.sqrt(denom_inner / n_t)
        t_stat = gb_round(numerator / denom, 4) if denom != 0 else 0


        t_crit_map = {2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571}
        t_crit = t_crit_map.get(df, 2.447)
        passed = t_stat < t_crit
        p_hint = 'P>0.05' if passed else 'P≤0.05'
        conclusion = '两组实验结果间无显著性差异' if passed else '两组实验结果间存在显著性差异'


        op = '＜' if passed else '≥'
        t_result = (
            f'|t|=|X̄₁-X̄₂|/√((S₁²+S₂²-2γ·S₁·S₂)/n)'
            f'=|{xbar1}-{xbar2}|/√(({s1}²+{s2}²-2{gamma}{s1}{s2})/{n_t})'
            f'={t_stat}{op}{t_crit}=t({df},0.05)，则{p_hint}，表明{conclusion}'
        )

        return {
            'xi_round1': xi_round1,
            'xi_round2': xi_round2,
            'diffs': diffs,
            'diff_vals': diff_vals,
            'n': n_t,
            'df': df,
            'mean_diff': md,
            'std_diff': gb_round(math.sqrt(
                s1 ** 2 + s2 ** 2 - 2 * gamma * s1 * s2
            ), 4) if gamma is not None else None,

            'xbar1': xbar1,
            'xbar2': xbar2,
            's1': s1,
            's2': s2,
            'rel_dev1': rel_dev1,
            'rel_dev2': rel_dev2,
            'gamma': gamma,
            't_stat': t_stat,
            't_crit': t_crit,
            'passed': passed,
            'p_hint': p_hint,
            'conclusion': conclusion,
            't_result': t_result,
            'round1_label': f'第{sn1}次实验',
            'round2_label': f'第{sn2}次实验',
        }

    @staticmethod
    def check_t_test(results1: Dict, results2: Dict) -> Tuple[bool, float]:
        thresholds1 = results1.get('personal_thresholds', [])
        thresholds2 = results2.get('personal_thresholds', [])

        if len(thresholds1) < 4 or len(thresholds2) < 4:
            return False, 0.0

        if len(thresholds1) != len(thresholds2):

            n = min(len(thresholds1), len(thresholds2))
            thresholds1 = thresholds1[:n]
            thresholds2 = thresholds2[:n]
        else:
            n = len(thresholds1)

        if n < 4:
            return False, 0.0


        diffs = [thresholds1[i] - thresholds2[i] for i in range(n)]
        mean_diff = sum(diffs) / n

        if n == 1:
            return True, 1.0


        variance = sum((d - mean_diff) ** 2 for d in diffs) / (n - 1)
        std_diff = math.sqrt(variance) if variance > 0 else 1e-10


        t_stat = mean_diff / (std_diff / math.sqrt(n))



        t_critical_map = {
            3: 3.182,                  
            4: 2.776,        
            5: 2.571,        
        }
        t_critical = t_critical_map.get(n - 1, 2.447)

        passed = abs(t_stat) < t_critical
        return passed, gb_round(t_stat, 4)

    @staticmethod
    def process_ambient_experiment(round_data: List[Dict]) -> Dict:
        m_values = []
        for rd in round_data:
            m = HJ1262Calculator.calc_m_value(rd['results'])
            m_values.append({
                'round_number': rd['round_number'],
                'dilution_factor': rd['dilution_factor'],
                'm_value': m
            })


        termination_idx = None
        for i, mv in enumerate(m_values):
            if mv['m_value'] <= HJ1262Calculator.M_TERMINATION:
                termination_idx = i
                break

        if termination_idx is None:
            return {
                'status': 'incomplete',
                'message': '未达到终止条件(M≤0.58)，需继续稀释',
                'm_values': m_values
            }

        if termination_idx == 0:

            odor_concentration = f"<{m_values[0]['dilution_factor']}"
            return {
                'status': 'complete',
                'odor_concentration': odor_concentration,
                'm_values': m_values,
                'termination_round': m_values[0]['round_number'],
                'calculation': '初始稀释倍数下M≤0.58，臭气浓度低于检出限'
            }


        m1_data = m_values[termination_idx - 1]
        m2_data = m_values[termination_idx]
        m1 = m1_data['m_value']
        m2 = m2_data['m_value']
        t1 = m1_data['dilution_factor']
        t2 = m2_data['dilution_factor']

        alpha = (m1 - HJ1262Calculator.M_TERMINATION) / (m1 - m2)
        beta = math.log10(t2 / t1)
        y = HJ1262Calculator.calc_ambient_odor_concentration(m1, m2, t1, t2)

        return {
            'status': 'complete',
            'odor_concentration': y,
            'm_values': m_values,
            'termination_round': m2_data['round_number'],
            'alpha': gb_round(alpha, 6),
            'beta': gb_round(beta, 6),
            'calculation': (
                f'M1={m1}, M2={m2}, t1={t1}, t2={t2}\n'
                f'α = (M1-0.58)/(M1-M2) = ({m1}-0.58)/({m1}-{m2}) = {gb_round(alpha, 4)}\n'
                f'β = lg(t2/t1) = lg({t2}/{t1}) = {gb_round(beta, 4)}\n'
                f'Y = t1  10^(αβ) = {t1}  10^({gb_round(alpha*beta, 4)}) = {y}'
            )
        }

    @staticmethod
    def process_stationary_experiment(experiment_data: Dict) -> Dict:
        sniffer_data = experiment_data.get('sniffer_results', {})
        personal_thresholds = []

        for sniffer_id, rounds in sniffer_data.items():
            correct_dils = []
            wrong_dil = None

            sorted_rounds = sorted(rounds, key=lambda x: x['dilution_factor'])

            for rd in sorted_rounds:
                if rd['is_correct']:
                    correct_dils.append(rd['dilution_factor'])
                else:
                    if wrong_dil is None:
                        wrong_dil = rd['dilution_factor']

            if correct_dils:
                threshold = HJ1262Calculator.calc_personal_threshold(
                    correct_dils, wrong_dil)
                if threshold is not None:
                    personal_thresholds.append({
                        'sniffer_id': sniffer_id,
                        'threshold': threshold,
                        'correct_max': max(correct_dils),
                        'wrong_first': wrong_dil
                    })

        if len(personal_thresholds) < 4:
            return {
                'status': 'incomplete',
                'message': f'有效嗅辨员不足4人（当前{len(personal_thresholds)}人）',
                'personal_thresholds': personal_thresholds
            }

        avg_x = sum(p['threshold'] for p in personal_thresholds) / len(personal_thresholds)
        y = 10 ** avg_x


        all_round_nums = []
        for rounds in sniffer_data.values():
            for rd in rounds:
                if rd.get('round_number') is not None:
                    all_round_nums.append(rd['round_number'])
        termination_round = max(all_round_nums) if all_round_nums else None

        return {
            'status': 'complete',
            'odor_concentration': gb_round(y),
            'personal_thresholds': personal_thresholds,
            'avg_threshold': gb_round(avg_x, 6),
            'termination_round': termination_round,
            'calculation': (
                f'个人嗅觉阈值Xi = (lg a1 + lg a2)/2\n'
                + '\n'.join([
                    f"嗅辨员{p['sniffer_id']}: Xi={p['threshold']:.4f}"
                    for p in personal_thresholds
                ])
                + f'\n平均嗅觉阈值 X_avg = {avg_x:.4f}'
                + f'\n臭气浓度 Y = 10^X_avg = {gb_round(y)}'
            )
        }

    @staticmethod
    def select_best_stationary_pair(rounds, sniffers):
        import math
        from models import DilutionRound

        available_subs = sorted(set(
            rd.sub_round_number for rd in rounds
            if isinstance(rd, DilutionRound)
        ))
        if len(available_subs) < 3:
            return {'passed': False, 'error': '子轮次数据不足3组，无法进行配对选择'}

        pairs = [(1, 2), (1, 3), (2, 3)]
        all_results = []

        best_pair = None
        best_t_stat = float('inf')
        best_passed = False
        best_t_result = None

        for (sa, sb) in pairs:
            filtered = [rd for rd in rounds if rd.sub_round_number in (sa, sb)]
            t_result = HJ1262Calculator.calc_stationary_t_test(filtered, sniffers)

            if 'error' in t_result:
                all_results.append({
                    'subs': [sa, sb], 'passed': False, 't_stat': None,
                    'error': t_result['error']
                })
                continue

            t_stat = t_result['t_stat']
            passed = t_result['passed']

            all_results.append({
                'subs': [sa, sb], 'passed': passed, 't_stat': t_stat,
                'conclusion': t_result.get('conclusion', '')
            })


            is_better = False
            if best_pair is None:
                is_better = True
            elif passed and not best_passed:
                is_better = True
            elif (passed == best_passed) and t_stat < best_t_stat:
                is_better = True

            if is_better:
                best_pair = [sa, sb]
                best_t_stat = t_stat
                best_passed = passed
                best_t_result = t_result

        if best_t_result is None:
            return {'passed': False, 'error': '无法完成t检验配对选择', 'all_pairs': all_results}

        return {
            'passed': best_passed,
            'selected_subs': best_pair,
            'selected_subs_str': ','.join(str(s) for s in best_pair),
            't_stat': best_t_stat,
            'conclusion': best_t_result.get('conclusion', ''),
            'all_pairs': all_results,
        }

    @staticmethod
    def get_dilution_sequence(start_dilution: int = 10,
                              increment_type: str = '3') -> List[int]:
        sequence = []
        current = start_dilution

        while current <= 100000:
            sequence.append(current)
            if increment_type == '3':
                current = current * 3 if str(current)[0] != '3' else int(str(current)[0] + '0' * (len(str(current))))

                if len(sequence) % 2 == 1:
                    current = sequence[-1] * 3
                else:
                    current = sequence[-1] * 10 // 3
            else:
                current *= 10

        return sequence

    @staticmethod
    def get_ambient_dilution_sequence() -> List[int]:
        return [10, 100, 1000, 10000]

    @staticmethod
    def get_standard_dilution_sequence() -> List[int]:
        return [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]



    @staticmethod
    def calc_b4_evaluation(values: List[float]) -> Dict:
        import math as _math
        n = len(values)
        if n < 2:
            return {
                'status': 'insufficient',
                'message': f'数据不足（需要至少2个值，当前{n}个）',
                'count': n,
                'mean': gb_round(values[0], 4) if n == 1 else None,
                'std_dev': None,
                'antilog_std': None,
                'qualified': False,
                'values': values,
            }

        mean_val = sum(values) / n
        variance = sum((v - mean_val) ** 2 for v in values) / (n - 1)
        std_val = _math.sqrt(variance) if variance > 0 else 0.0
        antilog = _math.pow(10, std_val)


        qualified = antilog <= 2.3

        return {
            'status': 'complete',
            'count': n,
            'mean': gb_round(mean_val, 4),
            'std_dev': gb_round(std_val, 4),
            'antilog_std': gb_round(antilog, 2),
            'qualified': qualified,
            'criterion': '10^S ≤ 2.3',
            'values': [gb_round(v, 4) for v in values],
            'detail': (
                f'μ = ΣXi / {n} = {gb_round(mean_val, 4)}\n'
                f'σ = {gb_round(std_val, 4)}\n'
                f'10^σ = 10^{gb_round(std_val, 4)} = {gb_round(antilog, 2)}\n'
                f'判定: 10^σ = {gb_round(antilog, 2)} {"≤" if qualified else ">"} 2.3 → '
                f'{" 合格（嗅觉灵敏度稳定）" if qualified else " 不合格（嗅觉灵敏度不稳定）"}'
            )
        }
