# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import os
import io
import json

from flask import render_template, request, jsonify, current_app

from models import (db, User, Experiment, Sniffer, ExperimentSniffer,
                    DilutionRound, SnifferResult, SnifferRoundAssignment, FinalResult,
                    ExperimentWorkflow, SnifferOlfactoryTest, SnifferOlfactoryAnswer,
                    SnifferTestAttempt, SnifferCertification, AppSetting, ODORANTS, AuditLog)
from logger_config import get_logger

_app_log = get_logger('app')
def data_dir():
    return current_app.instance_path


def _render_error_or_text(template_name, fallback_html, **context):
    try:
        return render_template(template_name, **context)
    except Exception:
        return fallback_html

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

def _get_control_number(sample_type):
    if sample_type == 'stationary':
        return AppSetting.get('stationary_control_number', '')
    else:
        return AppSetting.get('ambient_control_number', '')
