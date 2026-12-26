# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import os
import json
import io
import uuid
from datetime import datetime, date
from functools import wraps

from flask import (Flask, render_template, request, jsonify,
                   redirect, url_for, session, send_file, Response, flash, make_response)
from flask_cors import CORS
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


SUB_ROUND_LABELS = {1: '第一次', 2: '第二次', 3: '第三次', 4: '第四次', 5: '第五次'}


def _get_next_sniffer_code(preferred_id):
    proposed = f'SN{preferred_id:04d}'
    existing = Sniffer.query.filter_by(code=proposed).first()
    if existing:
        max_sniffer = Sniffer.query.filter(Sniffer.code.like('SN%')).order_by(Sniffer.code.desc()).first()
        if max_sniffer and max_sniffer.code.startswith('SN'):
            try:
                max_num = int(max_sniffer.code[2:])
            except (ValueError, IndexError):
                max_num = 0
            proposed = f'SN{max_num + 1:04d}'
        else:
            proposed = f'SN0001'
    return proposed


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

def get_sub_round_label(n):
    return SUB_ROUND_LABELS.get(n, f'第{n}次')


PACKAGED_MODE = os.environ.get('ODOR_PACKAGED', '0') == '1'


app = Flask(__name__)


_base_dir = os.path.dirname(os.path.abspath(__file__))
if not PACKAGED_MODE:
    app.instance_path = os.path.join(_base_dir, 'test_instance')
    os.makedirs(app.instance_path, exist_ok=True)
else:
    app.instance_path = os.path.join(_base_dir, 'instance')
app.config['SECRET_KEY'] = 'hj1262-2022-odor-test-secret-key-v2'

_db_path = os.environ.get('ODOR_DB_PATH', os.path.join(app.instance_path, 'experiment.db'))
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{_db_path}'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['JSON_AS_ASCII'] = False

CORS(app)



try:
    from logger_config import get_logger
    _app_log = get_logger('app')
except Exception:
    import logging as _fallback_logging
    _app_log = _fallback_logging.getLogger('app')
    _app_log.setLevel(_fallback_logging.DEBUG)



@app.before_request
def _log_request():
    _app_log.info(
        f'REQ {request.method} {request.path} '
        f'[{request.remote_addr}] '
        f'agent={request.headers.get("User-Agent", "?")[:80]}'
    )


@app.after_request
def add_cache_headers(response):

    if not request.path.startswith('/static/'):
        level = 'WARN' if response.status_code >= 400 else 'INFO'
        getattr(_app_log, level.lower(), _app_log.info)(
            f'RESP {request.method} {request.path} -> {response.status_code}'
        )

    if request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response


def _render_error_or_text(template_name, fallback_html, **context):
    try:
        return render_template(template_name, **context)
    except Exception:
        return fallback_html


@app.errorhandler(500)
def _handle_500(e):
    import traceback
    tb = traceback.format_exc()
    _app_log.critical(
        f'500 服务器内部错误: {request.method} {request.path}\n'
        f'异常类型: {type(e).__name__}\n'
        f'异常信息: {e}\n{tb}'
    )
    if request.is_json or request.headers.get('Content-Type') == 'application/json':
        return jsonify({'success': False, 'error': '服务器内部错误，请查看日志'}), 500
    return _render_error_or_text(
        'error.html',
        f'<h2>500 - 服务器内部错误</h2><p>{e}</p>',
        error=str(e)
    ), 500


@app.errorhandler(404)
def _handle_404(e):
    _app_log.warning(f'404 未找到: {request.method} {request.path}')
    if request.is_json or request.headers.get('Content-Type') == 'application/json':
        return jsonify({'success': False, 'error': '接口不存在'}), 404
    return _render_error_or_text(
        'error.html',
        '<h2>404 - 页面不存在</h2>',
        error='页面不存在'
    ), 404


@app.errorhandler(Exception)
def _handle_generic_error(e):
    import traceback
    tb = traceback.format_exc()
    _app_log.critical(
        f'未处理异常: {request.method} {request.path}\n'
        f'异常类型: {type(e).__name__}\n'
        f'异常信息: {e}\n{tb}'
    )
    if request.is_json or request.headers.get('Content-Type') == 'application/json':
        return jsonify({'success': False, 'error': f'服务器异常: {e}'}), 500
    return _render_error_or_text(
        'error.html',
        f'<h2>500 - 服务器异常</h2><p>{e}</p>',
        error=str(e)
    ), 500


db.init_app(app)




def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:

            if request.is_json or (request.method == 'POST' and request.headers.get('Content-Type') == 'application/json'):
                return jsonify({'success': False, 'error': '未登录或会话已过期，请重新登录'}), 401

            if request.args.get('format') == 'json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'error': '未登录或会话已过期，请重新登录'}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            session_roles = (session.get('roles', '') or '').split(',')
            session_roles = [r.strip() for r in session_roles if r.strip()]

            if not session_roles and session.get('role'):
                session_roles = [session.get('role')]

            if 'admin' in session_roles:
                return f(*args, **kwargs)

            active_role = session.get('role', '')
            if active_role not in roles:
                if request.is_json or (request.method == 'POST' and request.headers.get('Content-Type') == 'application/json'):
                    return jsonify({'error': '权限不足'}), 403
                return '权限不足', 403
            return f(*args, **kwargs)
        return decorated
    return decorator




def init_db():
    with app.app_context():
        _app_log.info('数据库: create_all 开始')
        db.create_all()
        _app_log.info('数据库: create_all 完成')


        from sqlalchemy import inspect, text
        inspector = inspect(db.engine)


        user_columns = [c['name'] for c in inspector.get_columns('users')]
        if 'signature' not in user_columns:
            _app_log.info('数据库迁移: users 表添加 signature 列')
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN signature TEXT DEFAULT ''"))
                conn.commit()

        exp_columns = [c['name'] for c in inspector.get_columns('experiments')]
        if 'preparer1_id' not in exp_columns:
            _app_log.info('数据库迁移: experiments 表添加 preparer1_id/preparer2_id 列')
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE experiments ADD COLUMN preparer1_id INTEGER REFERENCES users(id)"))
                conn.execute(text("ALTER TABLE experiments ADD COLUMN preparer2_id INTEGER REFERENCES users(id)"))
                conn.commit()


        if Experiment.query.first() is not None:
            _fix_sub_round_numbers()

        olfactory_cols = [c['name'] for c in inspector.get_columns('sniffer_olfactory_tests')]
        if 'age' not in olfactory_cols:
            _app_log.info('数据库迁移: sniffer_olfactory_tests 表添加 age/health_status/phase 列')
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE sniffer_olfactory_tests ADD COLUMN age INTEGER"))
                conn.execute(text("ALTER TABLE sniffer_olfactory_tests ADD COLUMN health_status VARCHAR(50)"))
                conn.execute(text("ALTER TABLE sniffer_olfactory_tests ADD COLUMN phase VARCHAR(20) DEFAULT 'config'"))
                conn.execute(text("ALTER TABLE sniffer_olfactory_tests ADD COLUMN correct_config_json TEXT"))
                conn.commit()
        if 'cert_prefs_json' not in olfactory_cols:
            _app_log.info('数据库迁移: sniffer_olfactory_tests 表添加 cert_prefs_json 列')
            with db.engine.connect() as conn:
                conn.execute(text("ALTER TABLE sniffer_olfactory_tests ADD COLUMN cert_prefs_json TEXT"))
                conn.commit()


        if User.query.filter_by(username='admin').first() is None:
            admin = User(
                username='admin',
                display_name='系统管理员',
                role='admin',
                is_active=True
            )
            admin.set_password('admin123')
            db.session.add(admin)
            db.session.commit()
            _app_log.info('种子数据: 创建默认管理员账号 admin')


        if not PACKAGED_MODE:
            _app_log.info('种子数据: 开发模式，创建测试账号...')




            if User.query.filter_by(username='pc_operator').first() is None:
                pc_user = User(
                    username='pc_operator',
                    display_name='配气师',
                    role='pc_operator',
                    is_active=True
                )
                pc_user.set_password('pc123')
                db.session.add(pc_user)
            if User.query.filter_by(username='pc_operator2').first() is None:
                pc_user2 = User(
                    username='pc_operator2',
                    display_name='配气师2',
                    role='pc_operator',
                    is_active=True
                )
                pc_user2.set_password('pc123')
                db.session.add(pc_user2)


            if User.query.filter_by(username='sniffer').first() is None:
                sniffer_user = User(
                    username='sniffer',
                    display_name='嗅辨师',
                    role='sniffer',
                    is_active=True
                )
                sniffer_user.set_password('sn123')
                db.session.add(sniffer_user)


            for i in range(1, 7):
                uname = f'test{i}'
                if User.query.filter_by(username=uname).first() is None:
                    test_user = User(
                        username=uname,
                        display_name=uname,
                        role='sniffer',
                        is_active=True
                    )
                    test_user.set_password('123')
                    db.session.add(test_user)

            db.session.commit()


            sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.id).all()
            for u in sniffer_users:
                if u.sniffer_id is None and not Sniffer.query.filter_by(name=u.display_name).first():
                    s = Sniffer(
                        name=u.display_name,
                        code=f'SN{u.id:04d}',
                        age=0
                    )
                    db.session.add(s)
                    db.session.flush()
                    u.sniffer_id = s.id

            db.session.commit()
            _app_log.info('种子数据: 测试账号创建完成')






        try:
            AccountDB.init_db(app.instance_path)
            AccountDB.sync_from_users(app.instance_path)
            _app_log.info('数据库: 账户管理初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 账户管理初始化警告 - {e}')
        try:
            PersonnelDB.init_db(app.instance_path)
            _app_log.info('数据库: 嗅辨资料库初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 嗅辨资料库初始化警告 - {e}')
        try:
            CertificationDB.init_db(app.instance_path)
            _app_log.info('数据库: 上岗证管理初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 上岗证管理初始化警告 - {e}')
        try:
            CertificationDB.init_threshold_tables(app.instance_path)
            _app_log.info('数据库: 阈值实验表初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 阈值实验表初始化警告 - {e}')
        try:
            SelectExperimentDB.init_db(app.instance_path)
            _app_log.info('数据库: 选取实验数据库初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 选取实验数据库初始化警告 - {e}')

        global _db_ready
        _db_ready = True
        _app_log.info('数据库: 全部初始化完成 (_db_ready=True)')






def _fix_sub_round_numbers():
    from sqlalchemy import text
    try:

        exps = db.session.query(DilutionRound.experiment_id).distinct().all()
        fixed_count = 0
        for (eid,) in exps:
            rounds = db.session.query(DilutionRound.round_number).filter(
                DilutionRound.experiment_id == eid
            ).distinct().order_by(DilutionRound.round_number).all()
            for (rn,) in rounds:
                subs = DilutionRound.query.filter_by(
                    experiment_id=eid, round_number=rn
                ).order_by(DilutionRound.id).all()
                for i, rd in enumerate(subs):
                    expected = i + 1
                    if rd.sub_round_number != expected:
                        rd.sub_round_number = expected
                        fixed_count += 1
        if fixed_count > 0:
            db.session.commit()
            _app_log.info(f'数据修复: 已修正 {fixed_count} 条子轮次编号')
    except Exception as e:
        db.session.rollback()
        _app_log.warning(f'数据修复: 子轮次编号修复跳过 - {e}')


def _create_seed_experiments():
    if Experiment.query.count() > 0:
        return              

    all_sniffers = Sniffer.query.order_by(Sniffer.id).all()
    if len(all_sniffers) < 6:
        return         


    exp1 = Experiment(
        commission_no='WT-2026-01',
        sample_code='FQ-20260601-001',
        sample_name='某化工厂排气筒废气',
        sample_type='stationary',
        sampling_date=date(2026, 6, 1),
        sampling_location='化工厂排气筒出口',
        sampling_method='真空瓶采样',
        analysis_date=date(2026, 6, 2),
        analysis_start_time=datetime(2026, 6, 2, 9, 0, 0),
        env_temperature=25.0,
        env_humidity=55.0,
        env_pressure=101.3,
        initial_dilution=10,
        bag_volume=3.0,
        status='completed',
        notes='内置测试数据-固定污染源有检出'
    )
    db.session.add(exp1)
    db.session.flush()


    for i in range(4):
        db.session.add(ExperimentSniffer(
            experiment_id=exp1.id,
            sniffer_id=all_sniffers[i].id,
            sniffer_order=i + 1
        ))



    stationary_rounds = [


        (1, 10,  1, 'A', [True,  True,  True,  True]),
        (1, 10,  2, 'B', [True,  True,  True,  True]),
        (2, 30,  1, 'C', [True,  True,  True,  True]),
        (2, 30,  2, 'A', [True,  True,  True,  True]),
        (3, 100, 1, 'B', [False, True,  False, True]),
        (3, 100, 2, 'C', [False, True,  False, True]),
    ]

    for rn, dil, sub, bag, flags in stationary_rounds:
        rd = DilutionRound(
            experiment_id=exp1.id,
            round_number=rn,
            sub_round_number=sub,
            expected_sub_rounds=2,                      
            dilution_factor=dil,
            sample_volume_ml=0,
            correct_bag=bag,
            bag_a_odorous=(bag == 'A'),
            bag_b_odorous=(bag == 'B'),
            bag_c_odorous=(bag == 'C'),
            status='completed'
        )
        db.session.add(rd)
        db.session.flush()

        for si, is_correct in enumerate(flags):
            db.session.add(SnifferResult(
                round_id=rd.id,
                sniffer_id=all_sniffers[si].id,
                experiment_id=exp1.id,
                repetition=1,
                selected_bag=bag if is_correct else
                    ('B' if bag == 'A' else 'A'),
                confidence='certain' if is_correct else 'certain',
                is_correct=is_correct
            ))
        db.session.commit()


    stat_result = _calc_stationary_result_direct(exp1)
    fr1 = FinalResult(
        experiment_id=exp1.id,
        odor_concentration=stat_result.get('odor_concentration'),
        result_type='quantitative',
        termination_round=stat_result.get('termination_round'),
        personal_thresholds_json=json.dumps(
            stat_result.get('personal_thresholds', []), ensure_ascii=False),
        calculation_detail=stat_result.get('calculation', '')
    )
    db.session.add(fr1)
    db.session.commit()


    exp2 = Experiment(
        commission_no='WT-2026-01',
        sample_code='HJ-20260601-001',
        sample_name='某小区环境空气',
        sample_type='ambient',
        sampling_date=date(2026, 6, 1),
        sampling_location='小区上风向1#点位',
        sampling_method='真空瓶采样',
        analysis_date=date(2026, 6, 2),
        analysis_start_time=datetime(2026, 6, 2, 14, 0, 0),
        env_temperature=23.0,
        env_humidity=60.0,
        env_pressure=101.2,
        initial_dilution=10,
        bag_volume=3.0,
        status='completed',
        notes='内置测试数据-环境空气未检出'
    )
    db.session.add(exp2)
    db.session.flush()


    for i in range(6):
        db.session.add(ExperimentSniffer(
            experiment_id=exp2.id,
            sniffer_id=all_sniffers[i].id,
            sniffer_order=i + 1
        ))



    ambient_rounds_data = [

        (1, 10, 1, 'A', [
            (True, 'certain'), (True, 'certain'), (True, 'uncertain'),
            (False, 'certain'), (True, 'uncertain'), (False, 'certain')
        ]),
        (1, 10, 2, 'B', [
            (True, 'certain'), (True, 'certain'), (False, 'certain'),
            (True, 'certain'), (False, 'certain'), (True, 'certain')
        ]),
        (1, 10, 3, 'C', [
            (True, 'certain'), (True, 'uncertain'), (False, 'certain'),
            (True, 'uncertain'), (False, 'certain'), (False, 'certain')
        ]),
    ]

    for rn, dil, sub, bag, sdata in ambient_rounds_data:
        rd = DilutionRound(
            experiment_id=exp2.id,
            round_number=rn,
            sub_round_number=sub,
            expected_sub_rounds=3,                     
            dilution_factor=dil,
            sample_volume_ml=0,
            correct_bag=bag,
            bag_a_odorous=(bag == 'A'),
            bag_b_odorous=(bag == 'B'),
            bag_c_odorous=(bag == 'C'),
            status='completed'
        )
        db.session.add(rd)
        db.session.flush()

        for si, (is_correct, conf) in enumerate(sdata):
            db.session.add(SnifferResult(
                round_id=rd.id,
                sniffer_id=all_sniffers[si].id,
                experiment_id=exp2.id,
                repetition=1,
                selected_bag=bag if is_correct else
                    ('B' if bag == 'A' else 'A'),
                confidence=conf,
                is_correct=is_correct
            ))
        db.session.commit()


    amb_result = _calc_ambient_result_direct(exp2)
    fr2 = FinalResult(
        experiment_id=exp2.id,
        odor_concentration=amb_result.get('odor_concentration'),
        result_type='below_detection',
        termination_round=amb_result.get('termination_round'),
        m_values_json=json.dumps(amb_result.get('m_values', []), ensure_ascii=False),
        alpha=amb_result.get('alpha'),
        beta=amb_result.get('beta'),
        calculation_detail=amb_result.get('calculation', '')
    )
    db.session.add(fr2)
    db.session.commit()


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




@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('login_page'))
    role = session.get('role')
    redirect_map = {
        'admin': 'admin_dashboard',
        'pc_operator': 'pc_dashboard',
        'sniffer': 'mobile_select',
        'verifier': 'pc_verification',
        'reviewer': 'pc_review',
    }
    target = redirect_map.get(role)
    if target:
        return redirect(url_for(target))
    return redirect(url_for('login_page'))



_db_ready = False

@app.route('/api/health')
def health_check():
    return {'status': 'ok', 'db_ready': _db_ready}, 200


@app.route('/login')
def login_page():
    resp = make_response(render_template('login.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


def _is_mobile():
    ua = request.headers.get('User-Agent', '').lower()
    mobile_keywords = ['mobile', 'android', 'iphone', 'ipad', 'ipod', 'webos', 'blackberry', 'windows phone']
    return any(kw in ua for kw in mobile_keywords)


def _setup_session(user, active_role=None):
    roles = user.get_roles()
    session['user_id'] = user.id
    session['username'] = user.username
    session['display_name'] = user.display_name
    session['roles'] = ','.join(roles)

    if active_role and active_role in roles:
        session['role'] = active_role
    else:
        session['role'] = user.primary_role

    if 'sniffer' in roles and user.sniffer_id:
        session['sniffer_id'] = user.sniffer_id
        sniffer = Sniffer.query.get(user.sniffer_id)
        if sniffer:
            session['sniffer_name'] = sniffer.name


@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.json
    username = data.get('username', '').strip()
    password = data.get('password', '')

    if not username or not password:
        return jsonify({'success': False, 'message': '请输入用户名和密码'})

    user = User.query.filter_by(username=username).first()
    if not user:
        return jsonify({'success': False, 'message': '用户名不存在'})

    if not user.is_active:
        return jsonify({'success': False, 'message': '账户已被禁用，请联系管理员'})

    if not user.check_password(password):
        return jsonify({'success': False, 'message': '密码错误'})


    user.last_login = datetime.now()
    db.session.commit()

    roles = user.get_roles()
    is_mobile = _is_mobile()


    if is_mobile:
        if 'sniffer' not in roles:
            return jsonify({'success': False, 'message': '该账户无嗅辨员权限，请在电脑端登录'})
        _setup_session(user, active_role='sniffer')
        record_audit('登录', target=user.username, detail=f'手机端登录，角色：嗅辨师')
        return jsonify({
            'success': True,
            'role': 'sniffer',
            'display_name': user.display_name,
            'redirect': '/mobile'
        })


    if len(roles) == 1:

        _setup_session(user, active_role=roles[0])
        redirect_url = {
            'admin': '/admin/dashboard',
            'pc_operator': '/pc/dashboard',
            'sniffer': '/mobile',
            'verifier': '/pc/verification',
            'reviewer': '/pc/review',
        }.get(roles[0], '/')
        record_audit('登录', target=user.username, detail=f'PC端登录，角色：{User.ROLE_NAMES.get(roles[0], roles[0])}')
        return jsonify({
            'success': True,
            'role': roles[0],
            'display_name': user.display_name,
            'redirect': redirect_url
        })
    else:

        role_labels = []
        for r in roles:
            label = User.ROLE_NAMES.get(r, r)

            if r == 'sniffer' and len(roles) > 1:
                continue
            role_labels.append({'value': r, 'label': label})

        if not role_labels:
            role_labels.append({'value': 'sniffer', 'label': '嗅辨师'})

        return jsonify({
            'success': True,
            'needs_role_selection': True,
            'username': user.username,
            'display_name': user.display_name,
            'available_roles': role_labels
        })


@app.route('/api/login/select-role', methods=['POST'])
def api_select_role():
    data = request.json
    username = data.get('username', '').strip()
    selected_role = data.get('role', '')

    if not username or not selected_role:
        return jsonify({'success': False, 'message': '参数错误'})

    user = User.query.filter_by(username=username).first()
    if not user:
        return jsonify({'success': False, 'message': '用户不存在'})

    roles = user.get_roles()
    if selected_role not in roles:
        return jsonify({'success': False, 'message': '无效的角色选择'})

    _setup_session(user, active_role=selected_role)
    user.last_login = datetime.now()
    db.session.commit()

    record_audit('登录', target=user.username, detail=f'PC端多角色选择登录，角色：{User.ROLE_NAMES.get(selected_role, selected_role)}')

    redirect_url = {
        'admin': '/admin/dashboard',
        'pc_operator': '/pc/dashboard',
        'sniffer': '/mobile',
        'verifier': '/pc/verification',
        'reviewer': '/pc/review',
    }.get(selected_role, '/')

    return jsonify({
        'success': True,
        'role': selected_role,
        'display_name': user.display_name,
        'redirect': redirect_url
    })


@app.route('/logout')
def logout():
    record_audit('退出登录')
    session.clear()
    return redirect(url_for('login_page'))




@app.route('/admin/dashboard')
@login_required
@role_required('admin')
def admin_dashboard():

    stats = {
        'experiment_count': Experiment.query.count(),
        'sniffing_count': Experiment.query.filter_by(status='sniffing').count(),
        'completed_count': Experiment.query.filter_by(status='completed').count(),
        'user_count': User.query.count(),
        'sniffer_count': User.query.filter(User.role_filter('sniffer'), User.is_active == True).count(),
        'active_experiments': Experiment.query.filter(
            Experiment.status.in_(['pairing', 'sniffing'])
        ).count(),
    }
    users = User.query.order_by(User.role, User.created_at.desc()).all()
    experiments = Experiment.query.order_by(Experiment.created_at.desc()).all()
    sniffers = Sniffer.query.order_by(Sniffer.is_active.desc(), Sniffer.code).all()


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
            s = sniffer_map[u.sniffer_id]
            sniffer_list.append({'id': s.id, 'name': u.display_name})
        else:
            code = _get_next_sniffer_code(u.id)
            s = Sniffer(name=u.display_name, code=code)
            db.session.add(s)
            db.session.flush()
            u.sniffer_id = s.id
            sniffer_list.append({'id': s.id, 'name': u.display_name})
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
        app.instance_path, sniffer_ids)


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

    preparer_list = User.query.filter(User.role_filter('pc_operator'), User.is_active == True).all()


    workflows = {}
    if all_exp_ids:
        for wf in ExperimentWorkflow.query.filter(ExperimentWorkflow.experiment_id.in_(all_exp_ids)).all():
            workflows[wf.experiment_id] = wf

    return render_template('admin_dashboard.html',
                           stats=stats,
                           users=users,
                           experiments=experiments,
                           sniffers=sniffers,
                           commission_groups=grouped_list,
                           ungrouped_experiments=ungrouped,
                           exp_round_display=exp_round_display,
                           exp_concentration=exp_concentration,
                           sniffer_list=sniffer_list,
                           preparer_list=preparer_list,
                           workflows=workflows,
                           today=date.today().isoformat())




@app.route('/admin/verification')
@login_required
@role_required('admin')
def admin_verification():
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
    return render_template('verification.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@app.route('/admin/verification/<int:exp_id>')
@login_required
@role_required('admin')
def admin_verification_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('verification_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@app.route('/admin/review')
@login_required
@role_required('admin')
def admin_review():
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
    return render_template('review.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@app.route('/admin/review/<int:exp_id>')
@login_required
@role_required('admin')
def admin_review_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('review_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@app.route('/admin/archive')
@login_required
@role_required('admin')
def admin_archive():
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
    return render_template('archive.html',
                           experiments=experiments, workflows=workflows,
                           exp_concentration=exp_concentration,
                           exp_round_display=exp_round_display,
                           is_admin=True)


@app.route('/admin/archive/<int:exp_id>')
@login_required
@role_required('admin')
def admin_archive_detail(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    rounds = exp.rounds.order_by(DilutionRound.round_number, DilutionRound.sub_round_number).all()
    sniffers = Sniffer.query.join(ExperimentSniffer).filter(ExperimentSniffer.experiment_id == exp_id).all()
    final_result = FinalResult.query.filter_by(experiment_id=exp_id).first()
    workflow = ExperimentWorkflow.query.filter_by(experiment_id=exp_id).first()
    t_test_data = HJ1262Calculator.calc_stationary_t_test(rounds, sniffers) if exp.sample_type == 'stationary' else None
    return render_template('archive_detail.html',
                           experiment=exp, rounds=rounds, sniffers=sniffers,
                           final_result=final_result, workflow=workflow,
                           t_test_data=t_test_data, is_admin=True)


@app.route('/admin/certification')
@login_required
@role_required('admin')
def admin_certification():
    certifications = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()

    valid_cert_sniffer_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.sniffer_id).filter(SnifferCertification.status == 'valid').all()]

    sniffer_users = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True,
        ~User.sniffer_id.in_(valid_cert_sniffer_ids) if valid_cert_sniffer_ids else True
    ).all()

    certified_rows = SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.status == 'valid'
    ).all()
    certified_test_ids = [row[0] for row in certified_rows if row[0] is not None]
    tests = SnifferOlfactoryTest.query.filter(
        ~SnifferOlfactoryTest.id.in_(certified_test_ids) if certified_test_ids else True
    ).order_by(SnifferOlfactoryTest.created_at.desc()).limit(50).all()

    sniffer_test_status = {}
    sniffer_ids_needed = [u.sniffer_id for u in sniffer_users if u.sniffer_id]
    if sniffer_ids_needed:
        from sqlalchemy import func
        latest_tests = db.session.query(
            SnifferOlfactoryTest.sniffer_id,
            func.max(SnifferOlfactoryTest.id).label('max_id')
        ).filter(
            SnifferOlfactoryTest.sniffer_id.in_(sniffer_ids_needed)
        ).group_by(SnifferOlfactoryTest.sniffer_id).all()
        latest_test_ids = [row[1] for row in latest_tests]
        if latest_test_ids:
            for t in SnifferOlfactoryTest.query.filter(SnifferOlfactoryTest.id.in_(latest_test_ids)).all():
                sniffer_test_status[t.sniffer_id] = {
                    'test_id': t.id,
                    'phase': t.phase,
                    'passed': t.passed,
                    'test_round': t.test_round
                }


    test_records = []
    manual_test_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.source == 'manual'
    ).all() if row[0] is not None]

    all_active_sniffers = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True
    ).all()
    all_active_sniffer_ids = [u.sniffer_id for u in all_active_sniffers if u.sniffer_id]
    if all_active_sniffer_ids:
        query = SnifferOlfactoryTest.query.filter(
            SnifferOlfactoryTest.sniffer_id.in_(all_active_sniffer_ids)
        )
        if manual_test_ids:
            query = query.filter(~SnifferOlfactoryTest.id.in_(manual_test_ids))
        all_tests = query.order_by(SnifferOlfactoryTest.created_at.desc()).limit(100).all()
        for t in all_tests:
            sniffer = Sniffer.query.get(t.sniffer_id)
            sniffer_name = sniffer.name if sniffer else '未知'
            test_records.append({
                'id': t.id,
                'sniffer_name': sniffer_name,
                'phase': t.phase,
                'passed': t.passed,
                'test_round': t.test_round,
                'created_at': str(t.created_at)[:16] if t.created_at else ''
            })
    return render_template('certification.html',
                           certifications=certifications,
                           sniffer_users=sniffer_users,
                           sniffer_test_status=sniffer_test_status,
                           test_records=test_records,
                           tests=tests,
                           odorants=ODORANTS,
                           today=str(date.today()),
                           is_admin=True)




@app.route('/api/admin/users', methods=['GET'])
@login_required
@role_required('admin')
def admin_get_users():
    users = User.query.order_by(User.role, User.created_at.desc()).all()
    return jsonify([u.to_dict() for u in users])


@app.route('/api/admin/users', methods=['POST'])
@login_required
@role_required('admin')
def admin_create_user():
    data = request.json
    username = data.get('username', '').strip()
    password = data.get('password', '')
    display_name = data.get('display_name', '')
    role = data.get('role', 'sniffer')
    signature = data.get('signature', '')


    if isinstance(role, list):
        role = ','.join(role)

    if not role:
        role = 'sniffer'

    if not username or not password or not display_name:
        return jsonify({'success': False, 'message': '用户名、密码和显示名称不能为空'})

    if User.query.filter_by(username=username).first():
        return jsonify({'success': False, 'message': '用户名已存在'})

    user = User(
        username=username,
        display_name=display_name,
        role=role,
        signature=signature,
        is_active=True
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    record_audit('创建用户', target=username, detail=f'角色：{role}，显示名：{display_name}')
    return jsonify({'success': True, 'id': user.id, 'message': '用户创建成功'})


@app.route('/api/admin/users/<int:user_id>', methods=['PUT'])
@login_required
@role_required('admin')
def admin_update_user(user_id):
    user = User.query.get_or_404(user_id)
    data = request.json

    if 'display_name' in data:
        user.display_name = data['display_name']
    if 'signature' in data:
        user.signature = data['signature']
    if 'role' in data:
        role_val = data['role']
        if isinstance(role_val, list):
            role_val = ','.join(role_val)
        if role_val:
            user.role = role_val
    if 'is_active' in data:
        user.is_active = data['is_active']
    if 'password' in data and data['password']:
        user.set_password(data['password'])

    user.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': '用户信息已更新'})


@app.route('/api/admin/users/<int:user_id>', methods=['DELETE'])
@login_required
@role_required('admin')
def admin_delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == 'admin':
        return jsonify({'success': False, 'message': '不能删除默认管理员账户'})
    record_audit('删除用户', target=user.username, detail=f'显示名：{user.display_name}，角色：{user.role}')
    db.session.delete(user)
    db.session.commit()
    return jsonify({'success': True, 'message': '用户已删除'})


@app.route('/api/admin/users/<int:user_id>/toggle-status', methods=['POST'])
@login_required
@role_required('admin')
def admin_toggle_user_status(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == 'admin':
        return jsonify({'success': False, 'message': '不能禁用默认管理员账户'})
    user.is_active = not user.is_active
    user.updated_at = datetime.now()
    db.session.commit()
    status_text = '启用' if user.is_active else '禁用'
    record_audit(f'{status_text}用户', target=user.username, detail=f'显示名：{user.display_name}')
    return jsonify({'success': True, 'is_active': user.is_active})


@app.route('/api/admin/users/<int:user_id>/signature', methods=['POST'])
@login_required
@role_required('admin')
def admin_upload_signature(user_id):
    user = User.query.get_or_404(user_id)
    data = request.json
    signature_b64 = data.get('signature', '')
    if not signature_b64:
        return jsonify({'success': False, 'message': '无签名数据'})

    if len(signature_b64) > 140000:
        return jsonify({'success': False, 'message': '签名图片过大，请压缩后上传'})
    user.signature = signature_b64
    user.updated_at = datetime.now()
    db.session.commit()
    record_audit('上传签名', target=user.username, detail=f'显示名：{user.display_name}')
    return jsonify({'success': True, 'message': '签名上传成功'})


@app.route('/api/admin/users/<int:user_id>/signature', methods=['GET'])
@login_required
@role_required('admin', 'pc_operator', 'verifier', 'reviewer')
def admin_get_signature(user_id):
    user = User.query.get_or_404(user_id)
    return jsonify({'success': True, 'signature': user.signature or ''})




@app.route('/api/admin/experiments/<int:exp_id>', methods=['DELETE'])
@login_required
@role_required('admin')
def admin_delete_experiment(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    db.session.delete(exp)                 
    db.session.commit()
    record_audit('删除实验', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}，样品类型：{exp.sample_type}')
    return jsonify({'success': True, 'message': '实验已删除'})


@app.route('/api/admin/experiments/<int:exp_id>/reset', methods=['POST'])
@login_required
@role_required('admin')
def admin_reset_experiment(exp_id):
    exp = Experiment.query.get_or_404(exp_id)

    for rd in exp.rounds.all():
        db.session.delete(rd)
    existing_fr = FinalResult.query.filter_by(experiment_id=exp_id).first()
    if existing_fr:
        db.session.delete(existing_fr)
    exp.status = 'draft'
    exp.updated_at = datetime.now()
    db.session.commit()
    record_audit('重置实验', target=f'实验#{exp_id}', detail=f'委托单号：{exp.commission_no}')
    return jsonify({'success': True, 'message': '实验已重置'})


@app.route('/api/admin/stats', methods=['GET'])
@login_required
@role_required('admin')
def admin_get_stats():
    total_exps = Experiment.query.count()
    completed = Experiment.query.filter_by(status='completed').count()
    sniffing = Experiment.query.filter_by(status='sniffing').count()
    total_sniffers = User.query.filter(User.role_filter('sniffer'), User.is_active == True).count()
    total_users = User.query.count()
    recent_exps = Experiment.query.order_by(
        Experiment.created_at.desc()).limit(5).all()

    return jsonify({
        'total_experiments': total_exps,
        'completed_experiments': completed,
        'sniffing_experiments': sniffing,
        'total_sniffers': total_sniffers,
        'total_users': total_users,
        'recent_experiments': [{
            'id': exp.id,
            'sample_code': exp.sample_code,
            'sample_name': exp.sample_name,
            'status': exp.status,
            'sample_type': exp.sample_type,
            'created_at': exp.created_at.strftime('%Y-%m-%d %H:%M') if exp.created_at else ''
        } for exp in recent_exps]
    })






def _get_control_number(sample_type):
    if sample_type == 'stationary':
        return AppSetting.get('stationary_control_number', '')
    else:
        return AppSetting.get('ambient_control_number', '')


@app.route('/admin/control_number')
@login_required
@role_required('admin')
def admin_control_number():
    return render_template('control_number.html',
                         is_admin=session.get('role') == 'admin',
                         user_role=session.get('role', ''),
                         stationary_cn=AppSetting.get('stationary_control_number', ''),
                         ambient_cn=AppSetting.get('ambient_control_number', ''))


@app.route('/api/admin/settings', methods=['GET'])
@login_required
@role_required('admin')
def api_get_settings():
    return jsonify({
        'stationary_control_number': AppSetting.get('stationary_control_number', ''),
        'ambient_control_number': AppSetting.get('ambient_control_number', ''),
    })


@app.route('/api/admin/settings', methods=['POST'])
@login_required
@role_required('admin')
def api_save_settings():
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': '无效请求'}), 400
    if 'stationary_control_number' in data:
        AppSetting.set('stationary_control_number', data['stationary_control_number'])
    if 'ambient_control_number' in data:
        AppSetting.set('ambient_control_number', data['ambient_control_number'])
    record_audit('修改文件受控号', detail=f"固定污染源：{data.get('stationary_control_number', '')}，环境空气：{data.get('ambient_control_number', '')}")
    return jsonify({'success': True, 'message': '设置已保存'})


@app.route('/pc/dashboard')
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
        app.instance_path, sniffer_ids)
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


@app.route('/pc/experiment/create', methods=['POST'])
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
        return redirect(url_for('pc_dashboard'))
    for i, sid in enumerate(sniffer_ids):
        es = ExperimentSniffer(
            experiment_id=exp.id,
            sniffer_id=int(sid),
            sniffer_order=i + 1
        )
        db.session.add(es)
    db.session.commit()


    record_audit('创建实验', target=f'实验#{exp.id}', detail=f'委托单号：{commission_no}，样品类型：{sample_type}，嗅辨员：{actual_count}名')
    return redirect(url_for('pc_experiment_detail', exp_id=exp.id))


@app.route('/pc/experiment/<int:exp_id>')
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


@app.route('/api/experiment/<int:exp_id>/set_sample_code', methods=['POST'])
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


@app.route('/api/experiment/<int:exp_id>/round/create', methods=['POST'])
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


@app.route('/api/experiment/<int:exp_id>/round/<int:round_number>/next_sub', methods=['POST'])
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


@app.route('/api/experiment/<int:exp_id>/start', methods=['POST'])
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


@app.route('/api/experiment/<int:exp_id>/calculate', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_calculate(exp_id):
    exp = Experiment.query.get_or_404(exp_id)
    result = _try_auto_calculate(exp)
    return jsonify(result)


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


@app.route('/api/experiment/<int:exp_id>/analysis', methods=['GET'])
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




@app.route('/mobile')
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

        cert_exps = CertificationDB.get_sniffer_threshold_experiments(app.instance_path, sniffer_id)
        select_exps = SelectExperimentDB.get_sniffer_threshold_experiments(app.instance_path, sniffer_id)

    return render_template('mobile_select.html',
                           experiments=experiments,
                           pending_tests=pending_tests,
                           cert_exps=cert_exps,
                           select_exps=select_exps)


@app.route('/mobile/experiment/<int:exp_id>')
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


@app.route('/api/mobile/set_sniffer', methods=['POST'])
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


@app.route('/api/mobile/submit', methods=['POST'])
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


@app.route('/api/mobile/round/<int:round_id>/status')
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




@app.route('/api/experiment/<int:exp_id>/export/pdf')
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




@app.route('/api/qrcode')
def api_qrcode():
    import socket
    import qrcode


    custom_url = request.args.get('url', '')
    if custom_url:
        url = custom_url
    else:

        from network_manager import get_primary_ip
        lan_ip = get_primary_ip()
        port = request.host.split(':')[1] if ':' in request.host else '5000'
        url = f'http://{lan_ip}:{port}/login'


    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white')

    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)

    return send_file(buf, mimetype='image/png')


@app.route('/api/server-info')
def api_server_info():
    import socket

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('10.255.255.255', 1))
        lan_ip = s.getsockname()[0]
        s.close()
    except Exception:
        lan_ip = request.host.split(':')[0] if request.host else '127.0.0.1'

    port = request.host.split(':')[1] if ':' in request.host else '5000'
    url = f'http://{lan_ip}:{port}/login'

    return jsonify({
        'ip': lan_ip,
        'port': port,
        'url': url
    })




@app.route('/api/network/status')
def api_network_status():
    try:
        summary = get_network_summary()
        return jsonify(summary)
    except Exception as e:
        import traceback
        _app_log.error(f'网络状态API异常: {e}\n{traceback.format_exc()}')

        try:
            fallback_ip = get_primary_ip()
        except Exception:
            fallback_ip = '127.0.0.1'
        try:
            all_ips = get_local_ips()
        except Exception:
            all_ips = []
        return jsonify({
            'mode': 'lan',
            'lan_ip': fallback_ip,
            'all_ips': all_ips,
            'port': 5000,
            'hotspot': {'available': False, 'active': False, 'message': str(e)},
            'error': str(e)
        })


@app.route('/api/network/mode/switch', methods=['POST'])
@login_required
def api_network_mode_switch():
    data = request.get_json() or {}
    mode = data.get('mode', 'lan')

    if mode not in ('lan', 'ap'):
        return jsonify({'success': False, 'error': '无效的模式，仅支持 lan 或 ap'}), 400

    set_current_mode(mode)

    messages = {
        'lan': '已切换到 LAN 局域网模式，手机与电脑需连接同一 WiFi',
        'ap': '已切换到 AP 热点模式，手机可直接连接电脑热点'
    }

    return jsonify({
        'success': True,
        'mode': mode,
        'message': messages.get(mode, '模式切换成功')
    })


@app.route('/api/network/hotspot/start', methods=['POST'])
@login_required
def api_hotspot_start():
    data = request.get_json() or {}
    ssid = data.get('ssid', 'OdorTest-AP')
    password = data.get('password', 'odor123456')

    success, message = start_hotspot()
    if not success:

        cfg_ok, cfg_msg = configure_hotspot(ssid, password)
        if not cfg_ok:
            return jsonify({'success': False, 'error': cfg_msg})
        success, message = start_hotspot()

    if success:

        set_current_mode('ap')

        status = get_hotspot_status()
        hotspot_ip = status.get('ip', '192.168.137.1')
        return jsonify({
            'success': True,
            'message': message,
            'hotspot_ip': hotspot_ip,
            'ssid': ssid,
            'url': f'http://{hotspot_ip}:5000/login'
        })
    else:
        return jsonify({'success': False, 'error': message})


@app.route('/api/network/hotspot/stop', methods=['POST'])
@login_required
def api_hotspot_stop():
    success, message = stop_hotspot()
    return jsonify({
        'success': success,
        'message': message
    })




@app.route('/api/sniffers', methods=['GET'])
@login_required
def api_get_sniffers():
    sniffers = Sniffer.query.filter_by(is_active=True).all()
    return jsonify([{
        'id': s.id, 'name': s.name, 'code': s.code,
        'age': s.age, 'department': s.department
    } for s in sniffers])


@app.route('/api/sniffers', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_add_sniffer():
    data = request.json
    sniffer = Sniffer(
        name=data['name'],
        code=data.get('code', f'XB{Sniffer.query.count()+1:03d}'),
        age=data.get('age'),
        department=data.get('department', ''),
        phone=data.get('phone', ''),
        qualification_date=datetime.strptime(data['qualification_date'], '%Y-%m-%d').date()
        if data.get('qualification_date') else None
    )
    db.session.add(sniffer)
    db.session.commit()
    return jsonify({'success': True, 'id': sniffer.id})


@app.route('/api/sniffers/<int:sniffer_id>', methods=['PUT'])
@login_required
@role_required('admin', 'pc_operator')
def api_update_sniffer(sniffer_id):
    data = request.json
    sniffer = Sniffer.query.get_or_404(sniffer_id)
    if 'is_active' in data:
        sniffer.is_active = data['is_active']
    if 'name' in data:
        sniffer.name = data['name']
    if 'code' in data:
        sniffer.code = data['code']
    if 'department' in data:
        sniffer.department = data['department']
    if 'phone' in data:
        sniffer.phone = data['phone']
    db.session.commit()
    return jsonify({'success': True})




@app.route('/api/get_user_info')
@login_required
def get_user_info():
    return jsonify({
        'user_id': session.get('user_id'),
        'username': session.get('username'),
        'display_name': session.get('display_name'),
        'role': session.get('role'),
    })




@app.route('/pc/verification')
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


@app.route('/pc/verification/<int:exp_id>')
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


@app.route('/api/experiment/submit_for_verification', methods=['POST'])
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


@app.route('/api/experiment/batch_submit_for_verification', methods=['POST'])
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


@app.route('/api/verification/submit', methods=['POST'])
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


@app.route('/api/verification/reject', methods=['POST'])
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




@app.route('/pc/review')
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


@app.route('/pc/review/<int:exp_id>')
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


@app.route('/api/review/submit', methods=['POST'])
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


@app.route('/api/review/reject', methods=['POST'])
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


@app.route('/api/review/archive', methods=['POST'])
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




@app.route('/api/archive/reject', methods=['POST'])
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

@app.route('/pc/archive')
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


@app.route('/pc/archive/<int:exp_id>')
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




@app.route('/admin/personnel')
@login_required
@role_required('admin')
def admin_personnel():
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    tests = SnifferOlfactoryTest.query.order_by(SnifferOlfactoryTest.created_at.desc()).all()
    sniffer_status = {}
    for u in sniffer_users:
        latest = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id).order_by(
            SnifferOlfactoryTest.created_at.desc()).first()
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        sniffer_status[u.id] = {'user': u, 'latest_test': latest, 'certification': cert}
    return render_template('admin_personnel.html', sniffer_status=sniffer_status, tests=tests, odorants=ODORANTS)

@app.route('/threshold/sniff/<int:experiment_id>')
@login_required
def threshold_sniff(experiment_id):
    exp_type = request.args.get('type', '')
    if exp_type == 'select':

        exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, experiment_id)
        if not exp:
            exp = CertificationDB.get_threshold_experiment(app.instance_path, experiment_id)
    else:
        exp = CertificationDB.get_threshold_experiment(app.instance_path, experiment_id)
        if not exp:
            exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, experiment_id)
    if not exp:
        flash('实验不存在', 'error')
        target = 'admin_personnel' if session.get('role') == 'admin' else 'pc_personnel'
        return redirect(url_for(target))
    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    personnel_url = '/admin/personnel' if is_admin else '/pc/personnel'
    return render_template('threshold_sniff.html', experiment_id=experiment_id, exp_type=exp_type,
                           personnel_url=personnel_url, is_admin=is_admin,
                           user_role=user_role)






@app.route('/pc/personnel')
@login_required
@role_required('pc_operator', 'admin')
def pc_personnel():
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    tests = SnifferOlfactoryTest.query.order_by(SnifferOlfactoryTest.created_at.desc()).all()


    sniffer_status = {}
    for u in sniffer_users:
        latest = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id).order_by(
            SnifferOlfactoryTest.created_at.desc()).first()
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        sniffer_status[u.id] = {
            'user': u,
            'latest_test': latest,
            'certification': cert,
        }

    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('personnel.html',
                           sniffer_status=sniffer_status,
                           tests=tests,
                           odorants=ODORANTS,
                           is_admin=is_admin, user_role=user_role)


@app.route('/api/personnel/create_test', methods=['POST'])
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


@app.route('/api/personnel/submit_result', methods=['POST'])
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


@app.route('/api/personnel/issue_cert', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_issue_certification():
    data = request.json
    sniffer_id = data.get('sniffer_id')
    test_id = data.get('test_id')
    issue_date_str = data.get('issue_date')
    expiry_date_str = data.get('expiry_date')
    cert_number = data.get('cert_number', '')

    sniffer = Sniffer.query.get_or_404(sniffer_id)


    if issue_date_str:
        issue_date_val = datetime.strptime(issue_date_str, '%Y-%m-%d').date()
    else:
        issue_date_val = date.today()

    if expiry_date_str:
        expiry_date_val = datetime.strptime(expiry_date_str, '%Y-%m-%d').date()
    else:
        validity_days = data.get('validity_days', 365)
        expiry_date_val = date.today().replace(year=date.today().year + (validity_days // 365))


    existing = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    if not cert_number:
        cert_number = f'CERT-{sniffer.code}-{datetime.now().strftime("%Y%m%d%H%M")}'

    if existing:

        existing.cert_number = cert_number
        existing.issue_date = issue_date_val
        existing.expiry_date = expiry_date_val
        existing.status = 'valid'
        existing.issue_by = data.get('issue_by', '内部考核')
        existing.latest_test_id = test_id
        existing.source = 'test'
        existing.notes = data.get('notes', '')
        existing.updated_at = datetime.now()
        cert_id = existing.id
    else:
        cert = SnifferCertification(
            sniffer_id=sniffer_id,
            cert_number=cert_number,
            issue_date=issue_date_val,
            expiry_date=expiry_date_val,
            status='valid',
            issue_by=data.get('issue_by', '内部考核'),
            latest_test_id=test_id,
            source='test',
            notes=data.get('notes', '')
        )
        db.session.add(cert)
        db.session.flush()
        cert_id = cert.id


    sniffer.qualification_date = date.today()
    db.session.commit()

    return jsonify({'success': True, 'cert_number': cert_number, 'cert_id': cert_id})




def generate_cert_pdf(cert, test):
    from flask import current_app
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.platypus.flowables import HRFlowable
    import os


    font_dir = os.path.join(os.path.dirname(__file__), 'fonts')
    font_regular = os.path.join(font_dir, 'NotoSerifSC-Regular.ttf')
    font_bold = os.path.join(font_dir, 'NotoSerifSC-Bold.ttf')
    pdfmetrics.registerFont(TTFont('CNRegular', font_regular))
    pdfmetrics.registerFont(TTFont('CNBold', font_bold))

    sniffer = cert.sniffer
    cert_number = cert.cert_number
    issue_date_str = str(cert.issue_date)
    expiry_date_str = str(cert.expiry_date)
    issue_by = cert.issue_by or '内部考核'
    age = str(test.age) if test.age else '-'
    health = test.health_status or '-'
    test_date_str = str(test.test_date) if test.test_date else '-'


    odor_results = {}
    for key, name in ODORANTS.items():
        result = getattr(test, key, None)
        odor_results[name] = '通过' if result == 'pass' else ('未通过' if result == 'fail' else '-')


    upload_dir = os.path.join(current_app.instance_path, 'cert_pdfs')
    os.makedirs(upload_dir, exist_ok=True)
    filename = f'cert_{cert.id}_{cert_number}.pdf'
    filepath = os.path.join(upload_dir, filename)


    page_w, page_h = A4
    doc = SimpleDocTemplate(filepath, pagesize=A4,
                            leftMargin=25*mm, rightMargin=25*mm,
                            topMargin=20*mm, bottomMargin=20*mm)

    elements = []


    style_title = ParagraphStyle('CNTitle', fontName='CNBold', fontSize=22,
                                 alignment=TA_CENTER, spaceAfter=6*mm, textColor=HexColor('#2196f3'))
    elements.append(Paragraph('嗅辨员上岗证', style_title))


    elements.append(HRFlowable(width="100%", thickness=1, color=HexColor('#2196f3'), spaceAfter=6*mm))


    info_data = [
        [Paragraph('<b>姓名</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(sniffer.name, ParagraphStyle('V', fontName='CNRegular', fontSize=11)),
         Paragraph('<b>上岗证编号</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(cert_number, ParagraphStyle('V', fontName='CNRegular', fontSize=11))],
        [Paragraph('<b>年龄</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(age, ParagraphStyle('V', fontName='CNRegular', fontSize=11)),
         Paragraph('<b>健康状况</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(health, ParagraphStyle('V', fontName='CNRegular', fontSize=11))],
        [Paragraph('<b>发证单位</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(issue_by, ParagraphStyle('V', fontName='CNRegular', fontSize=11)),
         Paragraph('<b>考核时间</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(test_date_str, ParagraphStyle('V', fontName='CNRegular', fontSize=11))],
        [Paragraph('<b>发证日期</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(issue_date_str, ParagraphStyle('V', fontName='CNRegular', fontSize=11)),
         Paragraph('<b>有效期至</b>', ParagraphStyle('L', fontName='CNRegular', fontSize=11)),
         Paragraph(expiry_date_str, ParagraphStyle('V', fontName='CNRegular', fontSize=11))],
    ]
    info_table = Table(info_data, colWidths=[32*mm, 48*mm, 32*mm, 48*mm])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, HexColor('#cccccc')),
        ('BACKGROUND', (0, 0), (0, -1), HexColor('#f5f5f5')),
        ('BACKGROUND', (2, 0), (2, -1), HexColor('#f5f5f5')),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 8*mm))


    elements.append(Paragraph('<b>考核结果（HJ 1262-2022 附录B.2 五种标准臭液）</b>',
                              ParagraphStyle('SubTitle', fontName='CNBold', fontSize=13,
                                             spaceAfter=4*mm)))

    result_data = [[Paragraph('<b>序号</b>', ParagraphStyle('H', fontName='CNBold', fontSize=10, alignment=TA_CENTER)),
                    Paragraph('<b>标准臭液</b>', ParagraphStyle('H', fontName='CNBold', fontSize=10, alignment=TA_CENTER)),
                    Paragraph('<b>考核结果</b>', ParagraphStyle('H', fontName='CNBold', fontSize=10, alignment=TA_CENTER))]]
    idx = 1
    for name, result in odor_results.items():
        result_color = '#10893E' if result == '通过' else ('#C42B1C' if result == '未通过' else '#A19F9D')
        result_data.append([
            Paragraph(str(idx), ParagraphStyle('C', fontName='CNRegular', fontSize=10, alignment=TA_CENTER)),
            Paragraph(name, ParagraphStyle('C', fontName='CNRegular', fontSize=10, alignment=TA_CENTER)),
            Paragraph(f'<font color="{result_color}">{result}</font>',
                      ParagraphStyle('R', fontName='CNRegular', fontSize=10, alignment=TA_CENTER)),
        ])
        idx += 1

    result_table = Table(result_data, colWidths=[20*mm, 80*mm, 60*mm])
    result_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, HexColor('#cccccc')),
        ('BACKGROUND', (0, 0), (-1, 0), HexColor('#2196f3')),
        ('TEXTCOLOR', (0, 0), (-1, 0), HexColor('#ffffff')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [HexColor('#ffffff'), HexColor('#f9f9f9')]),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    elements.append(result_table)
    elements.append(Spacer(1, 12*mm))


    elements.append(HRFlowable(width="100%", thickness=0.5, color=HexColor('#cccccc'), spaceAfter=4*mm))
    style_note = ParagraphStyle('Note', fontName='CNRegular', fontSize=9,
                                textColor=HexColor('#A19F9D'), alignment=TA_CENTER)
    elements.append(Paragraph('依据 HJ 1262-2022《环境空气 臭气浓度的测定 动态稀释嗅辨法》附录B.2 考核并授权', style_note))
    elements.append(Paragraph(f'本证书由系统自动生成 · 生成时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}', style_note))

    doc.build(elements)
    return filename




@app.route('/api/certification/start_test', methods=['POST'])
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


@app.route('/api/certification/submit_mobile_answers', methods=['POST'])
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


@app.route('/api/certification/get_test_mobile/<int:test_id>')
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


@app.route('/api/certification/test/<int:test_id>/reset', methods=['POST'])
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


@app.route('/api/certification/manual_record', methods=['POST'])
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


@app.route('/api/certification/update_cert/<int:cert_id>', methods=['PUT'])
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




@app.route('/pc/certification')
@login_required
@role_required('pc_operator', 'admin')
def pc_certification():
    certifications = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()

    valid_cert_sniffer_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.sniffer_id).filter(SnifferCertification.status == 'valid').all()]

    sniffer_users = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True,
        ~User.sniffer_id.in_(valid_cert_sniffer_ids) if valid_cert_sniffer_ids else True
    ).all()

    certified_rows = SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.status == 'valid'
    ).all()
    certified_test_ids = [row[0] for row in certified_rows if row[0] is not None]
    tests = SnifferOlfactoryTest.query.filter(
        ~SnifferOlfactoryTest.id.in_(certified_test_ids) if certified_test_ids else True
    ).order_by(SnifferOlfactoryTest.created_at.desc()).limit(50).all()

    sniffer_test_status = {}
    sniffer_ids_needed = [u.sniffer_id for u in sniffer_users if u.sniffer_id]
    if sniffer_ids_needed:
        from sqlalchemy import func

        latest_tests = db.session.query(
            SnifferOlfactoryTest.sniffer_id,
            func.max(SnifferOlfactoryTest.id).label('max_id')
        ).filter(
            SnifferOlfactoryTest.sniffer_id.in_(sniffer_ids_needed)
        ).group_by(SnifferOlfactoryTest.sniffer_id).all()
        latest_test_ids = [row[1] for row in latest_tests]
        if latest_test_ids:
            for t in SnifferOlfactoryTest.query.filter(SnifferOlfactoryTest.id.in_(latest_test_ids)).all():
                sniffer_test_status[t.sniffer_id] = {
                    'test_id': t.id,
                    'phase': t.phase,
                    'passed': t.passed,
                    'test_round': t.test_round
                }


    test_records = []
    manual_test_ids = [row[0] for row in SnifferCertification.query.with_entities(
        SnifferCertification.latest_test_id).filter(
        SnifferCertification.latest_test_id.isnot(None),
        SnifferCertification.source == 'manual'
    ).all() if row[0] is not None]

    all_active_sniffers = User.query.filter(
        User.role == 'sniffer',
        User.is_active == True
    ).all()
    all_active_sniffer_ids = [u.sniffer_id for u in all_active_sniffers if u.sniffer_id]
    if all_active_sniffer_ids:
        query = SnifferOlfactoryTest.query.filter(
            SnifferOlfactoryTest.sniffer_id.in_(all_active_sniffer_ids)
        )
        if manual_test_ids:
            query = query.filter(~SnifferOlfactoryTest.id.in_(manual_test_ids))
        all_tests = query.order_by(SnifferOlfactoryTest.created_at.desc()).limit(100).all()
        for t in all_tests:
            sniffer = Sniffer.query.get(t.sniffer_id)
            sniffer_name = sniffer.name if sniffer else '未知'
            test_records.append({
                'id': t.id,
                'sniffer_name': sniffer_name,
                'phase': t.phase,
                'passed': t.passed,
                'test_round': t.test_round,
                'created_at': str(t.created_at)[:16] if t.created_at else ''
            })
    is_admin = session.get('role') == 'admin'
    user_role = session.get('role', '')
    return render_template('certification.html',
                           certifications=certifications,
                           sniffer_users=sniffer_users,
                           sniffer_test_status=sniffer_test_status,
                           test_records=test_records,
                           tests=tests,
                           odorants=ODORANTS,
                           today=str(date.today()),
                           is_admin=is_admin, user_role=user_role)






@app.route('/api/certification/list_all')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_list_all():
    certs = SnifferCertification.query.order_by(SnifferCertification.issue_date.desc()).all()
    return jsonify({
        'success': True,
        'certs': [{
            'id': c.id, 'sniffer_id': c.sniffer_id,
            'cert_number': c.cert_number,
            'issue_date': str(c.issue_date), 'expiry_date': str(c.expiry_date),
            'status': c.status, 'issue_by': c.issue_by or '',
        } for c in certs]
    })


@app.route('/api/certification/list_by_sniffer/<int:sniffer_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_list_by_sniffer(sniffer_id):
    cert = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    return jsonify({'success': True, 'cert_id': cert.id if cert else None})

@app.route('/api/certification/manual_issue', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_manual_issue():
    import uuid, os
    data = request.json
    sniffer_id = data.get('sniffer_id')
    user_id = data.get('user_id')
    age = data.get('age')
    health_status = data.get('health_status', '')
    notes = data.get('notes', '')
    correct_config = data.get('correct_config', {})
    answers = data.get('answers', {})                    
    results = data.get('results', {})                             
    issue_date_str = data.get('issue_date')
    expiry_date_str = data.get('expiry_date')
    issue_by = data.get('issue_by', '内部考核')
    cert_number = data.get('cert_number', '')

    if not sniffer_id or not user_id:
        return jsonify({'success': False, 'message': '请选择嗅辨员'})
    if not age or int(age) < 18 or int(age) > 45:
        return jsonify({'success': False, 'message': '年龄需在18-45之间'})
    if not issue_date_str or not expiry_date_str:
        return jsonify({'success': False, 'message': '请填写发证日期和有效期'})


    last_tests = SnifferOlfactoryTest.query.filter_by(test_user_id=user_id).count()
    test_round = last_tests + 1
    test = SnifferOlfactoryTest(
        sniffer_id=sniffer_id,
        test_user_id=user_id,
        test_date=date.today(),
        test_round=test_round,
        operator_id=session['user_id'],
        age=int(age),
        health_status=health_status,
        phase='completed',
        correct_config_json=json.dumps(correct_config, ensure_ascii=False),
        notes=notes
    )

    all_passed = True
    for key in ODORANTS:
        r = results.get(key, 'fail')
        setattr(test, key, r)
        if r != 'pass':
            all_passed = False
    test.passed = all_passed
    db.session.add(test)
    db.session.flush()


    selected_strs = {}
    for key in ODORANTS:
        ans = answers.get(key, '')
        selected_strs[key] = ans if ans else ''
    attempt = SnifferTestAttempt(
        test_id=test.id, attempt_number=1,
        answers_json=json.dumps(answers, ensure_ascii=False),
        methyl_cyclopentanone_selected=selected_strs.get('methyl_cyclopentanone', ''),
        beta_phenylethanol_selected=selected_strs.get('beta_phenylethanol', ''),
        gamma_undecalactone_selected=selected_strs.get('gamma_undecalactone', ''),
        beta_methylindole_selected=selected_strs.get('beta_methylindole', ''),
        isovaleric_acid_selected=selected_strs.get('isovaleric_acid', ''),
        methyl_cyclopentanone_result=results.get('methyl_cyclopentanone'),
        beta_phenylethanol_result=results.get('beta_phenylethanol'),
        gamma_undecalactone_result=results.get('gamma_undecalactone'),
        beta_methylindole_result=results.get('beta_methylindole'),
        isovaleric_acid_result=results.get('isovaleric_acid'),
        passed=all_passed
    )
    db.session.add(attempt)


    sniffer = Sniffer.query.get(sniffer_id)
    existing = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    if existing:
        existing.issue_date = datetime.strptime(issue_date_str, '%Y-%m-%d').date()
        existing.expiry_date = datetime.strptime(expiry_date_str, '%Y-%m-%d').date()
        existing.status = 'valid'
        existing.issue_by = issue_by
        existing.latest_test_id = test.id
        existing.source = 'manual'
        existing.notes = notes
        existing.updated_at = datetime.now()
        cert_id = existing.id
    else:
        if not cert_number:
            cert_number = f'CERT-{date.today().strftime("%Y%m%d")}-{uuid.uuid4().hex[:6].upper()}'
        cert = SnifferCertification(
            sniffer_id=sniffer_id,
            cert_number=cert_number,
            issue_date=datetime.strptime(issue_date_str, '%Y-%m-%d').date(),
            expiry_date=datetime.strptime(expiry_date_str, '%Y-%m-%d').date(),
            status='valid',
            issue_by=issue_by,
            latest_test_id=test.id,
            source='manual',
            notes=notes
        )
        db.session.add(cert)
        db.session.flush()
        cert_id = cert.id

    sniffer.qualification_date = date.today()
    db.session.commit()
    return jsonify({'success': True, 'message': '上岗证已发放', 'cert_id': cert_id})

@app.route('/api/certification/upload_pdf/<int:cert_id>', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_cert_upload_pdf(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未选择文件'})
    file = request.files['file']
    if file.filename == '':
        return jsonify({'success': False, 'message': '文件名为空'})
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'message': '仅支持PDF文件'})

    upload_dir = os.path.join(app.instance_path, 'cert_pdfs')
    os.makedirs(upload_dir, exist_ok=True)
    filename = f'cert_{cert_id}_{uuid.uuid4().hex[:8]}.pdf'
    filepath = os.path.join(upload_dir, filename)
    file.save(filepath)

    cert.pdf_path = filename
    cert.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True, 'message': 'PDF上传成功', 'filename': filename})

@app.route('/api/certification/view_pdf/<int:cert_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_view_pdf(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    if not cert.pdf_path:
        return '暂无PDF文件', 404
    upload_dir = os.path.join(app.instance_path, 'cert_pdfs')
    filepath = os.path.join(upload_dir, cert.pdf_path)
    if not os.path.exists(filepath):
        return 'PDF文件不存在', 404
    return send_file(filepath, mimetype='application/pdf')

@app.route('/api/certification/detail/<int:cert_id>')
@login_required
@role_required('pc_operator', 'admin')
def api_cert_detail(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    sniffer = cert.sniffer
    test = cert.latest_test
    attempts = []
    if test:
        for a in test.attempts.all():
            attempts.append({
                'attempt_number': a.attempt_number,
                'passed': a.passed,
                'selected_dict': a.selected_dict,
                'result_dict': a.result_dict,
                'submitted_at': a.submitted_at.strftime('%Y-%m-%d %H:%M') if a.submitted_at else ''
            })

    return jsonify({
        'success': True,
        'cert': {
            'id': cert.id, 'cert_number': cert.cert_number,
            'issue_date': str(cert.issue_date), 'expiry_date': str(cert.expiry_date),
            'status': cert.status, 'issue_by': cert.issue_by or '',
            'source': cert.source or 'test', 'notes': cert.notes or '',
            'has_pdf': bool(cert.pdf_path), 'pdf_url': f'/api/certification/view_pdf/{cert.id}' if cert.pdf_path else '',
        },
        'sniffer': {
            'id': sniffer.id, 'name': sniffer.name,
            'qualification_date': str(sniffer.qualification_date) if sniffer.qualification_date else '',
        },
        'test': {
            'id': test.id if test else None, 'test_round': test.test_round if test else None,
            'test_date': str(test.test_date) if test else '', 'age': test.age if test else '',
            'health_status': test.health_status if test else '', 'passed': test.passed if test else False,
            'correct_config': test.correct_config if test else {},
        } if test else None,
        'attempts': attempts,
        'odorants': ODORANTS
    })

@app.route('/api/certification/<int:cert_id>/revoke', methods=['POST'])
@login_required
@role_required('pc_operator', 'admin')
def api_revoke_cert(cert_id):
    cert = SnifferCertification.query.get_or_404(cert_id)
    cert.status = 'revoked'
    cert.updated_at = datetime.now()
    db.session.commit()
    return jsonify({'success': True})




@app.route('/mobile/test/<int:test_id>')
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


@app.route('/api/mobile/submit_olfactory_answer', methods=['POST'])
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




@app.route('/api/personnel_db/list')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_db_list():
    rows = PersonnelDB.list_all(app.instance_path)
    return jsonify({'success': True, 'data': rows})


@app.route('/api/personnel_db/detail/<int:pid>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_db_detail(pid):
    row = PersonnelDB.get_by_id(app.instance_path, pid)
    if not row:
        return jsonify({'success': False, 'error': '人员不存在'}), 404
    return jsonify({'success': True, 'data': row})


@app.route('/api/personnel_db/create', methods=['POST'])
@login_required
@role_required('admin')
def api_personnel_db_create():
    data = request.get_json() or {}
    if not data.get('name') or not data.get('code'):
        return jsonify({'success': False, 'error': '姓名和编号为必填项'}), 400
    try:
        pid = PersonnelDB.create(app.instance_path, data)
        return jsonify({'success': True, 'id': pid, 'message': '人员添加成功'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400


@app.route('/api/personnel_db/update/<int:pid>', methods=['PUT'])
@login_required
@role_required('admin')
def api_personnel_db_update(pid):
    data = request.get_json() or {}
    affected = PersonnelDB.update(app.instance_path, pid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '人员不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '人员信息已更新'})


@app.route('/api/personnel_db/delete/<int:pid>', methods=['DELETE'])
@login_required
@role_required('admin')
def api_personnel_db_delete(pid):
    affected = PersonnelDB.delete(app.instance_path, pid)
    if affected == 0:
        return jsonify({'success': False, 'error': '人员不存在'}), 404
    return jsonify({'success': True, 'message': '人员已删除'})




@app.route('/api/personnel/nbutanol/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_list(sniffer_id):
    rows = CertificationDB.list_nbutanol(app.instance_path, sniffer_id=sniffer_id)
    stats = CertificationDB.get_nbutanol_stats(app.instance_path, sniffer_id)
    return jsonify({'success': True, 'data': rows, 'stats': stats})


@app.route('/api/personnel/nbutanol/create', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_create():
    data = request.get_json() or {}
    if not data.get('sniffer_id'):
        return jsonify({'success': False, 'error': '缺少嗅辨员ID'}), 400
    nid = CertificationDB.create_nbutanol(app.instance_path, data)
    return jsonify({'success': True, 'id': nid, 'message': '正丁醇记录已添加'})


@app.route('/api/personnel/nbutanol/update/<int:nbid>', methods=['PUT'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_update(nbid):
    data = request.get_json() or {}
    affected = CertificationDB.update_nbutanol(app.instance_path, nbid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '记录不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '记录已更新'})


@app.route('/api/personnel/nbutanol/delete/<int:nbid>', methods=['DELETE'])
@login_required
@role_required('admin')
def api_personnel_nbutanol_delete(nbid):
    affected = CertificationDB.delete_nbutanol(app.instance_path, nbid)
    if affected == 0:
        return jsonify({'success': False, 'error': '记录不存在'}), 404
    return jsonify({'success': True, 'message': '记录已删除'})


@app.route('/api/personnel/nbutanol/batch_init', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_nbutanol_batch_init():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少嗅辨员ID'}), 400

    results = data.get('results', [])                                                    
    if len(results) != 9:
        return jsonify({'success': False, 'error': '初始化需要9次测试结果（3天3次）'}), 400

    created = []
    for r in results:
        r['sniffer_id'] = sniffer_id
        r['test_type'] = 'init'
        nid = CertificationDB.create_nbutanol(app.instance_path, r)
        created.append(nid)

    return jsonify({'success': True, 'ids': created, 'message': f'成功录入{len(created)}次初始化数据'})




@app.route('/api/personnel/sniffer_status')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_sniffer_status():
    from models import User, SnifferOlfactoryTest, SnifferCertification, NButanolThreshold
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    result = []
    for u in sniffer_users:

        latest_test = SnifferOlfactoryTest.query.filter_by(test_user_id=u.id)\
            .order_by(SnifferOlfactoryTest.created_at.desc()).first()

        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None

        nb_stats = CertificationDB.get_nbutanol_stats(app.instance_path, u.sniffer_id) if u.sniffer_id else None

        personnel = PersonnelDB.get_by_id(app.instance_path, u.sniffer_id) if u.sniffer_id else None

        result.append({
            'user_id': u.id,
            'sniffer_id': u.sniffer_id,
            'display_name': u.display_name,
            'username': u.username,
            'is_active': u.is_active if hasattr(u, 'is_active') else True,

            'latest_test': {
                'id': latest_test.id, 'passed': latest_test.passed,
                'test_date': latest_test.created_at.strftime('%Y-%m-%d') if latest_test and latest_test.created_at else None,
                'test_round': latest_test.test_round,
            } if latest_test else None,

            'certification': {
                'id': cert.id, 'cert_number': cert.cert_number,
                'status': cert.status, 'expiry_date': cert.expiry_date.strftime('%Y-%m-%d') if cert and cert.expiry_date else None,
            } if cert else None,

            'nbutanol_stats': nb_stats,

            'personnel': {
                'name': personnel.get('name'), 'code': personnel.get('code'),
                'age': personnel.get('age'), 'department': personnel.get('department'),
                'phone': personnel.get('phone'), 'qualification_date': personnel.get('qualification_date'),
            } if personnel else None,
        })
    return jsonify({'success': True, 'data': result})


@app.route('/api/personnel/sniffer_detail/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_personnel_sniffer_detail(sniffer_id):
    from models import User, SnifferOlfactoryTest, SnifferCertification, NButanolThreshold

    personnel = PersonnelDB.get_by_id(app.instance_path, sniffer_id)
    if not personnel:
        return jsonify({'success': False, 'error': '人员不存在'}), 404

    user = User.query.filter_by(sniffer_id=sniffer_id).first()

    cert = SnifferCertification.query.filter_by(sniffer_id=sniffer_id).first()
    cert_db = CertificationDB.get_cert_by_sniffer(app.instance_path, sniffer_id)

    tests = SnifferOlfactoryTest.query.filter_by(
        sniffer_id=sniffer_id).order_by(SnifferOlfactoryTest.created_at.desc()).all()

    nb_rows = CertificationDB.list_nbutanol(app.instance_path, sniffer_id=sniffer_id)
    nb_stats = CertificationDB.get_nbutanol_stats(app.instance_path, sniffer_id)

    if user:
        db_tests = CertificationDB.list_tests_by_sniffer(app.instance_path, sniffer_id, limit=50) if hasattr(CertificationDB, 'list_tests_by_sniffer') else []
    else:
        db_tests = []

    return jsonify({
        'success': True,
        'data': {
            'personnel': personnel,
            'user': {'id': user.id, 'display_name': user.display_name, 'username': user.username} if user else None,
            'certification': {'id': cert.id, 'cert_number': cert.cert_number, 'issue_date': str(cert.issue_date),
                               'expiry_date': str(cert.expiry_date), 'status': cert.status} if cert else None,
            'certification_db': cert_db,
            'tests': [{'id': t.id, 'test_date': str(t.created_at.date()) if t.created_at else None,
                       'passed': t.passed, 'test_round': t.test_round,
                       'phase': t.phase if hasattr(t, 'phase') else None} for t in tests],
            'db_tests': db_tests,
            'nbutanol_records': nb_rows,
            'nbutanol_stats': nb_stats,
        }
    })




@app.route('/api/cert_db/list')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_list():
    status = request.args.get('status')
    rows = CertificationDB.list_certs(app.instance_path, status=status)
    return jsonify({'success': True, 'data': rows})


@app.route('/api/cert_db/detail/<int:cid>')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_detail(cid):
    row = CertificationDB.get_cert_by_id(app.instance_path, cid)
    if not row:
        return jsonify({'success': False, 'error': '证书不存在'}), 404
    return jsonify({'success': True, 'data': row})


@app.route('/api/cert_db/create', methods=['POST'])
@login_required
@role_required('admin')
def api_cert_db_create():
    data = request.get_json() or {}
    if not data.get('sniffer_id') or not data.get('cert_number'):
        return jsonify({'success': False, 'error': '人员ID和证书编号为必填项'}), 400
    try:
        cid = CertificationDB.create_cert(app.instance_path, data)
        return jsonify({'success': True, 'id': cid, 'message': '证书创建成功'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400


@app.route('/api/cert_db/update/<int:cid>', methods=['PUT'])
@login_required
@role_required('admin')
def api_cert_db_update(cid):
    data = request.get_json() or {}
    affected = CertificationDB.update_cert(app.instance_path, cid, data)
    if affected == 0:
        return jsonify({'success': False, 'error': '证书不存在或无变更'}), 404
    return jsonify({'success': True, 'message': '证书已更新'})


@app.route('/api/cert_db/revoke/<int:cid>', methods=['POST'])
@login_required
@role_required('admin')
def api_cert_db_revoke(cid):
    affected = CertificationDB.revoke_cert(app.instance_path, cid)
    if affected == 0:
        return jsonify({'success': False, 'error': '证书不存在'}), 404
    return jsonify({'success': True, 'message': '证书已吊销'})


@app.route('/api/cert_db/nbutanol/list')
@login_required
@role_required('admin', 'pc_operator')
def api_cert_db_nbutanol_list():
    sniffer_id = request.args.get('sniffer_id', type=int)
    rows = CertificationDB.list_nbutanol(app.instance_path, sniffer_id=sniffer_id)
    return jsonify({'success': True, 'data': rows})


@app.route('/api/cert_db/sniffer/<int:sniffer_id>')
@login_required
def api_cert_db_by_sniffer(sniffer_id):
    row = CertificationDB.get_cert_by_sniffer(app.instance_path, sniffer_id)
    if not row:
        return jsonify({'success': False, 'error': '该人员暂无上岗证'}), 404
    return jsonify({'success': True, 'data': row})




THRESHOLD_DILUTION_SEQUENCE = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]          


@app.route('/api/threshold/all_status')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_all_status():
    from models import User, SnifferCertification
    sniffer_users = User.query.filter(User.role_filter('sniffer')).order_by(User.display_name).all()
    certified = []
    for u in sniffer_users:
        cert = SnifferCertification.query.filter_by(sniffer_id=u.sniffer_id).first() if u.sniffer_id else None
        if cert and cert.status == 'valid':
            personnel = PersonnelDB.get_by_id(app.instance_path, u.sniffer_id) if u.sniffer_id else None
            certified.append({
                'user_id': u.id, 'sniffer_id': u.sniffer_id, 'display_name': u.display_name,
                'cert_number': cert.cert_number,
                'expiry_date': str(cert.expiry_date) if cert.expiry_date else None,
                'personnel': {'name': personnel.get('name'), 'code': personnel.get('code'),
                              'department': personnel.get('department')} if personnel else None,
            })
    try:
        result = CertificationDB.get_all_sniffers_threshold_status(app.instance_path, certified)
        return jsonify({'success': True, 'data': result, 'dilution_sequence': THRESHOLD_DILUTION_SEQUENCE})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/certified_sniffers')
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
        personnel = PersonnelDB.get_by_id(app.instance_path, u.sniffer_id) if u.sniffer_id else None
        

        today_select_status = 'none'                          
        try:
            sel_conn = _get_conn(SelectExperimentDB.get_path(app.instance_path))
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
            cert_status = CertificationDB.get_threshold_status(app.instance_path, u.sniffer_id)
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


@app.route('/api/threshold/status/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_status(sniffer_id):
    try:
        status = CertificationDB.get_threshold_status(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': status})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/create', methods=['POST'])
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
            app.instance_path, sniffer_id, operator_id, bag_config,
            day_number=day_number, experiment_number=experiment_number)
        if result['success']:
            CertificationDB.push_threshold_experiment(app.instance_path, result['experiment_id'])
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/create_step', methods=['POST'])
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
            app.instance_path, sniffer_id, operator_id,
            day_number=day_number, experiment_number=experiment_number,
            experiment_type=experiment_type)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/void_maintain', methods=['POST'])
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_void_maintain():
    data = request.get_json() or {}
    sniffer_id = data.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': False, 'error': '缺少sniffer_id'}), 400
    try:
        result = CertificationDB.void_maintain_experiments(app.instance_path, int(sniffer_id))
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/configure_next', methods=['POST'])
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
            app.instance_path, int(exp_id), int(dilution_factor), correct_bag)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/config_status/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_config_status(exp_id):
    try:
        result = CertificationDB.get_threshold_config_status(app.instance_path, exp_id)
        if not result:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        return jsonify({'success': True, 'data': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/operator/list')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_operator_list():
    operator_id = session.get('user_id')
    try:
        exps = CertificationDB.get_operator_threshold_experiments(app.instance_path, operator_id)
        return jsonify({'success': True, 'data': exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/mobile/exps')
@login_required
@role_required('sniffer', 'admin')
def api_threshold_mobile_exps():
    sniffer_id = session.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': True, 'data': []})
    try:

        exps = CertificationDB.get_sniffer_threshold_experiments(app.instance_path, sniffer_id)

        select_exps = SelectExperimentDB.get_sniffer_threshold_experiments(app.instance_path, sniffer_id)
        all_exps = exps + select_exps
        return jsonify({'success': True, 'data': all_exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/experiment/<int:exp_id>')
@login_required
def api_threshold_experiment(exp_id):
    try:
        exp_type = request.args.get('type', '')
        if exp_type == 'select':

            exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
            if exp:
                db_cls = SelectExperimentDB
            else:
                exp = CertificationDB.get_threshold_experiment(app.instance_path, exp_id)
                db_cls = CertificationDB
        else:
            exp = CertificationDB.get_threshold_experiment(app.instance_path, exp_id)
            if exp:
                db_cls = CertificationDB
            else:
                exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
                db_cls = SelectExperimentDB

        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = db_cls.get_threshold_answers(app.instance_path, exp_id)
        answered_dilutions = {a['dilution_factor'] for a in answers}


        bag_config = db_cls.get_threshold_bag_config(app.instance_path, exp_id)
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


@app.route('/api/threshold/submit', methods=['POST'])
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
            exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, int(exp_id))
            if exp:
                db_cls = SelectExperimentDB
            else:
                exp = CertificationDB.get_threshold_experiment(app.instance_path, int(exp_id))
                db_cls = CertificationDB
        else:
            exp = CertificationDB.get_threshold_experiment(app.instance_path, int(exp_id))
            if exp:
                db_cls = CertificationDB
            else:
                exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, int(exp_id))
                db_cls = SelectExperimentDB

        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404

        result = db_cls.submit_threshold_answer(
            app.instance_path, int(exp_id), int(dilution_factor), selected_bag)
        if not result['success']:
            return jsonify(result), 400
        exp = db_cls.get_threshold_experiment(app.instance_path, int(exp_id))
        answers = db_cls.get_threshold_answers(app.instance_path, int(exp_id))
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


@app.route('/api/threshold/finish/<int:exp_id>', methods=['POST'])
@login_required
def api_threshold_finish(exp_id):
    try:
        exp_type = request.args.get('type', '')
        if exp_type == 'select':

            exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
            if exp:
                result = SelectExperimentDB.finish_threshold_experiment(app.instance_path, exp_id)
            else:
                result = CertificationDB.finish_threshold_experiment(app.instance_path, exp_id)
        else:
            exp = CertificationDB.get_threshold_experiment(app.instance_path, exp_id)
            if exp:
                result = CertificationDB.finish_threshold_experiment(app.instance_path, exp_id)
            else:
                result = SelectExperimentDB.finish_threshold_experiment(app.instance_path, exp_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/summary/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_summary(sniffer_id):
    try:
        summary = CertificationDB.get_threshold_summary(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': summary})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500




@app.route('/api/threshold/select/create_step', methods=['POST'])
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
            app.instance_path, int(sniffer_id), operator_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/configure_next', methods=['POST'])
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
            app.instance_path, int(exp_id), int(dilution_factor), correct_bag)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/config_status/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_config_status(exp_id):
    try:
        result = SelectExperimentDB.get_threshold_config_status(app.instance_path, exp_id)
        if not result:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        return jsonify({'success': True, 'data': result})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/status/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_status(sniffer_id):
    try:
        status = SelectExperimentDB.get_threshold_status(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': status})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/submit', methods=['POST'])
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
            app.instance_path, int(exp_id), int(dilution_factor), selected_bag)
        if not result['success']:
            return jsonify(result), 400
        exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, int(exp_id))
        answers = SelectExperimentDB.get_threshold_answers(app.instance_path, int(exp_id))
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


@app.route('/api/threshold/select/finish/<int:exp_id>', methods=['POST'])
@login_required
def api_threshold_select_finish(exp_id):
    try:
        result = SelectExperimentDB.finish_threshold_experiment(app.instance_path, exp_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/experiment/<int:exp_id>/detail')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_experiment_detail(exp_id):
    try:
        exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = SelectExperimentDB.get_threshold_answers(app.instance_path, exp_id)
        bag_config = SelectExperimentDB.get_threshold_bag_config(app.instance_path, exp_id)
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


@app.route('/api/threshold/select/mobile/exps')
@login_required
@role_required('sniffer', 'admin')
def api_threshold_select_mobile_exps():
    sniffer_id = session.get('sniffer_id')
    if not sniffer_id:
        return jsonify({'success': True, 'data': []})
    try:
        exps = SelectExperimentDB.get_sniffer_threshold_experiments(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': exps})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/experiment/<int:exp_id>')
@login_required
def api_threshold_select_experiment(exp_id):
    try:
        exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = SelectExperimentDB.get_threshold_answers(app.instance_path, exp_id)
        answered_dilutions = {a['dilution_factor'] for a in answers}
        bag_config = SelectExperimentDB.get_threshold_bag_config(app.instance_path, exp_id)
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




@app.route('/api/threshold/b4_evaluate/<int:sniffer_id>/<int:exp_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_evaluate(sniffer_id, exp_id):
    try:
        from calculator import HJ1262Calculator


        current_exp = SelectExperimentDB.get_threshold_experiment(app.instance_path, exp_id)
        if not current_exp:
            return jsonify({'success': False, 'error': '选取实验不存在'}), 404
        if current_exp.get('status') != 'completed':
            return jsonify({'success': False, 'error': '实验尚未完成'}), 400

        current_xi = current_exp.get('personal_threshold')
        if current_xi is None:
            return jsonify({'success': False, 'error': '当前实验无嗅辨阈值Xi'}), 400


        conn = _get_conn(CertificationDB.get_path(app.instance_path))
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


@app.route('/api/threshold/b4_save', methods=['POST'])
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
            app.instance_path, sniffer_id, select_exp_id,
            xi_values, xi_count or len(xi_values),
            mean_val, std_dev, antilog_std, bool(qualified), criterion, detail)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/b4_records/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_records(sniffer_id):
    try:
        records = SelectExperimentDB.get_b4_evaluation_records(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': records})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/b4_detail/<int:record_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_b4_detail(record_id):
    try:
        detail = SelectExperimentDB.get_b4_detail_with_answers(app.instance_path, record_id)
        if not detail:
            return jsonify({'success': False, 'error': '记录不存在'}), 404
        return jsonify({'success': True, 'data': detail})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/select/today_count/<int:sniffer_id>')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_select_today_count(sniffer_id):
    try:
        cnt = SelectExperimentDB.get_today_completed_count(app.instance_path, sniffer_id)
        return jsonify({'success': True, 'data': {'sniffer_id': sniffer_id, 'today_completed': cnt}})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/threshold/experiment/<int:exp_id>/detail')
@login_required
@role_required('admin', 'pc_operator')
def api_threshold_experiment_detail(exp_id):
    try:
        exp = CertificationDB.get_threshold_experiment(app.instance_path, exp_id)
        if not exp:
            return jsonify({'success': False, 'error': '实验不存在'}), 404
        answers = CertificationDB.get_threshold_answers(app.instance_path, exp_id)
        bag_config = CertificationDB.get_threshold_bag_config(app.instance_path, exp_id)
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




@app.route('/admin/audit_log')
@login_required
@role_required('admin')
def admin_audit_log():
    return render_template('audit_log.html',
                         is_admin=True,
                         user_role=session.get('role', ''),
                         api_url='/api/audit_log/list')


@app.route('/pc/audit_log')
@login_required
@role_required('pc_operator', 'verifier', 'reviewer', 'admin')
def pc_audit_log():
    return render_template('audit_log.html',
                         is_admin=session.get('role') == 'admin',
                         user_role=session.get('role', ''),
                         api_url='/api/audit_log/list')


@app.route('/api/audit_log/list')
@login_required
def api_audit_log_list():
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 50, type=int)
    action_filter = request.args.get('action', '')
    username_filter = request.args.get('username', '')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')

    query = AuditLog.query

    if action_filter:
        query = query.filter(AuditLog.action == action_filter)
    if username_filter:
        query = query.filter(AuditLog.username.like(f'%{username_filter}%'))
    if date_from:
        query = query.filter(AuditLog.created_at >= datetime.strptime(date_from, '%Y-%m-%d'))
    if date_to:
        query = query.filter(AuditLog.created_at <= datetime.strptime(date_to + ' 23:59:59', '%Y-%m-%d %H:%M:%S'))

    pagination = query.order_by(AuditLog.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return jsonify({
        'logs': [log.to_dict() for log in pagination.items],
        'total': pagination.total,
        'pages': pagination.pages,
        'page': page,
        'per_page': per_page
    })


@app.route('/api/audit_log/actions')
@login_required
def api_audit_log_actions():
    from sqlalchemy import func, distinct
    actions = db.session.query(distinct(AuditLog.action)).order_by(AuditLog.action).all()
    return jsonify({'actions': [a[0] for a in actions]})




if __name__ == '__main__':
    import sys
    import socket

    init_db()
    print("\n" + "=" * 60)
    print("  HJ 1262-2022 三点比较式臭袋法 - 三点比较式臭袋法臭气测定实验软件")
    print("=" * 60)
    print("  管理员端: http://localhost:5000/login  (admin/admin123)")
    print("  配气师(PC): http://localhost:5000/login (pc_operator/pc123)")
    print("  嗅辨师(手机): http://localhost:5000/login (sniffer/sn123)")
    print("=" * 60 + "\n")

    debug_mode = '--debug' in sys.argv

    try:
        from werkzeug.serving import run_simple
        app.run(debug=debug_mode, host='0.0.0.0', port=5000, threaded=True)
    except socket.error as e:
        if e.errno == 10048 or 'already in use' in str(e).lower():
            print(f"[ERROR] 端口 5000 已被占用，请先运行 stop.bat 再重新启动")
        else:
            raise
