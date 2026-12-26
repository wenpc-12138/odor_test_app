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

bp = Blueprint('network', __name__)


@bp.route('/api/qrcode')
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


@bp.route('/api/server-info')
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


@bp.route('/api/network/status')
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


@bp.route('/api/network/mode/switch', methods=['POST'])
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


@bp.route('/api/network/hotspot/start', methods=['POST'])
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


@bp.route('/api/network/hotspot/stop', methods=['POST'])
@login_required
def api_hotspot_stop():
    success, message = stop_hotspot()
    return jsonify({
        'success': success,
        'message': message
    })
