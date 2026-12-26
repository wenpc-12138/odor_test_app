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
from calculator import HJ1262Calculator
from db_manager import CertificationDB
from common.paths import data_dir
from logger_config import get_logger

_app_log = get_logger('app')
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


    upload_dir = os.path.join(data_dir(), 'cert_pdfs')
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
