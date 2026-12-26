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

from config import PACKAGED_MODE
from services.experiment_service import (
    _calc_stationary_result_direct, _calc_ambient_result_direct,
)
from logger_config import get_logger

_app_log = get_logger('app')

_db_ready = False


def set_db_ready(value):
    global _db_ready
    _db_ready = bool(value)


def is_db_ready():
    return _db_ready


def _resolve_app(_app=None):
    if _app is not None:
        return _app
    from flask import current_app, has_app_context
    if has_app_context():
        return current_app._get_current_object()
    from app import app as module_app
    return module_app


def init_db(_app=None):
    _app = _resolve_app(_app)
    with _app.app_context():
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
            AccountDB.init_db(_app.instance_path)
            AccountDB.sync_from_users(_app.instance_path)
            _app_log.info('数据库: 账户管理初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 账户管理初始化警告 - {e}')
        try:
            PersonnelDB.init_db(_app.instance_path)
            _app_log.info('数据库: 嗅辨资料库初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 嗅辨资料库初始化警告 - {e}')
        try:
            CertificationDB.init_db(_app.instance_path)
            _app_log.info('数据库: 上岗证管理初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 上岗证管理初始化警告 - {e}')
        try:
            CertificationDB.init_threshold_tables(_app.instance_path)
            _app_log.info('数据库: 阈值实验表初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 阈值实验表初始化警告 - {e}')
        try:
            SelectExperimentDB.init_db(_app.instance_path)
            _app_log.info('数据库: 选取实验数据库初始化成功')
        except Exception as e:
            _app_log.warning(f'数据库: 选取实验数据库初始化警告 - {e}')

        set_db_ready(True)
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
