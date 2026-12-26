# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import io
import base64
import logging
from datetime import datetime
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm, cm
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame,
                                NextPageTemplate, Table, TableStyle, Paragraph,
                                Spacer, Image, PageBreak, KeepTogether)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus.flowables import HRFlowable
from reportlab.lib.utils import ImageReader
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas as rl_canvas
import json
from gb_round import gb_round


FULL_DILUTION_SEQ = [10, 100, 1000, 10000]

STATIONARY_DILUTION_SEQ = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]



def _sample_type_name(stype):
    mapping = {
        'ambient': '环境空气',
        'fugitive': '无组织排放',
        'stationary': '固定污染源'
    }
    return mapping.get(stype, stype)




def _decode_signature_buf(b64_str):
    if not b64_str:
        return None
    try:
        if ',' in b64_str:
            b64_str = b64_str.split(',', 1)[1]
        data = base64.b64decode(b64_str)
        return io.BytesIO(data)
    except Exception as e:
        _log.warning('签名Base64解码失败: %s', e)
        return None



_log = logging.getLogger(__name__)


def _draw_sig_on_canvas(canvas, x, y, sig_buf, name_text, font_name, font_size, max_w=50*mm, max_h=14*mm):
    if sig_buf:
        try:
            sig_buf.seek(0)
            reader = ImageReader(sig_buf)
            canvas.drawImage(reader, x, y, width=max_w, height=max_h,
                           preserveAspectRatio=True, anchor='sw')
        except Exception as e:
            _log.warning('PDF签名绘制失败: %s', e)


class _SigContext:
    def __init__(self):

        self.preparer1_name = ''
        self.preparer2_name = ''
        self.preparer1_sig = None
        self.preparer2_sig = None

        self.sniffer_names = []                                 
        self.sniffer_sigs = []                                  
        self.sniffer_start_page = 2                       

        self.verifier_name = ''
        self.verifier_sig = None
        self.reviewer_name = ''
        self.reviewer_sig = None

        self.analysis_list = []                          




def _init_cn_fonts():
    import os as _os

    def _find_font(fname):
        _paths = []
        try:
            _paths.append(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'fonts', fname))
        except:
            pass
        _paths.append(_os.path.join(_os.getcwd(), 'fonts', fname))
        _paths.append(f'C:/Windows/Fonts/{fname}')
        for _p in _paths:
            if _os.path.exists(_p):
                return _p
        return None


    _sans_bold_path = _find_font('NotoSansSC-Bold.ttf')

    _serif_reg_path = _find_font('NotoSerifSC-Regular.ttf')

    _serif_bold_path = _find_font('NotoSerifSC-Bold.ttf')

    _sans_bold_name = 'Helvetica-Bold'
    _serif_name = 'Helvetica'
    _serif_bold_name = 'Helvetica-Bold'

    if _sans_bold_path:
        try:
            pdfmetrics.registerFont(TTFont('NotoSansSC-Bold', _sans_bold_path))
            _sans_bold_name = 'NotoSansSC-Bold'
        except Exception:
            pass

    if _serif_reg_path:
        try:
            pdfmetrics.registerFont(TTFont('NotoSerifSC', _serif_reg_path))
            _serif_name = 'NotoSerifSC'
        except Exception:
            pass

    if _serif_bold_path:
        try:
            pdfmetrics.registerFont(TTFont('NotoSerifSC-Bold', _serif_bold_path))
            _serif_bold_name = 'NotoSerifSC-Bold'
        except Exception:
            pass


    if _serif_name == 'Helvetica' and _sans_bold_name != 'Helvetica-Bold':
        _serif_name = _sans_bold_name
        _serif_bold_name = _sans_bold_name


    return _sans_bold_name, _sans_bold_name, _serif_name, _serif_bold_name



def _make_numbered_canvas(font_name, control_number=''):
    class _NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            rl_canvas.Canvas.__init__(self, *args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            num_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self.setFont(font_name, 7)
                self.setFillColor(HexColor('#666666'))
                self.drawRightString(277*mm, 10*mm, f'第 {self._pageNumber} 页   共 {num_pages} 页')

                if control_number:
                    self.drawString(20*mm, 10*mm, control_number)
                rl_canvas.Canvas.showPage(self)
            rl_canvas.Canvas.save(self)
    return _NumberedCanvas



def _draw_value_text(canvas, text, cx, cy, max_width, font_name, font_size):
    if not text:
        return
    canvas.setFont(font_name, font_size)

    tw = canvas.stringWidth(text)
    if tw <= max_width:
        canvas.drawCentredString(cx, cy, text)
        return

    words = text.split()
    lines = []
    cur = ''
    for w in words:
        test = cur + (' ' if cur else '') + w
        if canvas.stringWidth(test) <= max_width:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if not lines:
        lines = [text]
    lines = lines[:2]        
    line_h = font_size * 1.3
    total_h = line_h * len(lines)
    start_y = cy + total_h / 2 - line_h * 0.4
    for i, ln in enumerate(lines):
        canvas.drawCentredString(cx, start_y - i * line_h, ln)



def _draw_page_header(canvas, doc, exp, cn, cnb):
    canvas.saveState()

    stype_name = _sample_type_name(exp.sample_type)
    if exp.sample_type in ('ambient', 'fugitive'):
        title = f'{stype_name} 臭气浓度测定 三点比较法 原始记录表'
    else:
        title = '固定污染源 臭气浓度测定 原始记录表'


    canvas.setFont(cn, 14)
    canvas.setFillColor(HexColor('#000000'))
    canvas.drawCentredString(148.5*mm, 210*mm - 17*mm, title)


    method = exp.method_standard or 'HJ 1262-2022'
    p1_name = exp.preparer1.display_name if exp.preparer1_id and exp.preparer1 else ''
    p2_name = exp.preparer2.display_name if exp.preparer2_id and exp.preparer2 else ''

    info_data = [
        [('任务单号', exp.commission_no or ''),  ('样品编号', exp.sample_code or ''),
         ('样品类型', stype_name),               ('分析方法', method)],
        [('分析日期', str(exp.analysis_date) if exp.analysis_date else ''),
         ('环境温度(℃)', str(exp.env_temperature) if exp.env_temperature else ''),
         ('环境湿度(%RH)', str(exp.env_humidity) if exp.env_humidity else ''),
         ('嗅辨袋体积(L)', str(exp.bag_volume))],
        [('配气师1', p1_name),                  ('配气师2', p2_name),
         ('采样日期', str(exp.sampling_date) if exp.sampling_date else ''),
         ('采样方法', exp.sampling_method or '')],
    ]

    lw = 22*mm            
    vw = (257*mm - 4*lw) / 4       
    row_h = 8*mm          
    table_left = 20*mm
    table_top = 210*mm - 25*mm                          
    label_fs = 7.5         
    value_fs = 7.5        

    canvas.setLineWidth(0.4)
    canvas.setStrokeColor(HexColor('#000000'))

    for row_idx in range(3):
        y0 = table_top - row_idx * row_h
        for col_idx in range(4):
            label, value = info_data[row_idx][col_idx]
            x0 = table_left + col_idx * (lw + vw)


            canvas.setFillColor(HexColor('#D6E4F0'))
            canvas.rect(x0, y0 - row_h, lw, row_h, fill=1, stroke=1)
            canvas.setFillColor(HexColor('#000000'))
            _draw_value_text(canvas, label, x0 + lw/2, y0 - row_h/2 - 2,
                           lw - 2, cn, label_fs)


            canvas.setFillColor(HexColor('#FFFFFF'))
            canvas.rect(x0 + lw, y0 - row_h, vw, row_h, fill=1, stroke=1)
            canvas.setFillColor(HexColor('#000000'))
            _draw_value_text(canvas, value, x0 + lw + vw/2, y0 - row_h/2 - 2,
                           vw - 2, cnb, value_fs)

    canvas.restoreState()




FOOTER_LABEL_X = 24*mm
FOOTER_MID_X = 128.5*mm
FOOTER_RIGHT_X = 225*mm
FOOTER_Y = 21*mm
SIG_Y_OFFSET = 8*mm                        
FOOTER_FS = 8                 
FOOTER_NAME_FS = 6.5          


def _draw_footer_common(canvas, cnb, left_label, sig_ctx, left_sig_x, left_type='sniffer', page_num=None):
    canvas.saveState()
    sig_y = FOOTER_Y - SIG_Y_OFFSET              


    canvas.setFont(cnb, FOOTER_FS)
    canvas.setFillColor(HexColor('#000000'))
    canvas.drawString(FOOTER_LABEL_X, FOOTER_Y, left_label)
    sig_start_x = FOOTER_LABEL_X + canvas.stringWidth(left_label) + 2*mm

    if left_type == 'sniffer':

        name = ''; sig = None
        if page_num is not None and sig_ctx.sniffer_names:
            idx = page_num - sig_ctx.sniffer_start_page
            if 0 <= idx < len(sig_ctx.sniffer_names):
                name = sig_ctx.sniffer_names[idx]
                sig = sig_ctx.sniffer_sigs[idx] if idx < len(sig_ctx.sniffer_sigs) else None
        _draw_sig_on_canvas(canvas, sig_start_x, sig_y, sig, name, cnb, FOOTER_NAME_FS)
    elif left_type == 'gas_prep':

        _draw_sig_on_canvas(canvas, sig_start_x, sig_y, sig_ctx.preparer1_sig,
                           sig_ctx.preparer1_name, cnb, FOOTER_NAME_FS)
        _draw_sig_on_canvas(canvas, sig_start_x + 37*mm, sig_y, sig_ctx.preparer2_sig,
                           sig_ctx.preparer2_name, cnb, FOOTER_NAME_FS)
    elif left_type == 'analysis':

        n = len(sig_ctx.analysis_list)
        if n == 0:
            pass
        elif n == 1:
            _draw_sig_on_canvas(canvas, sig_start_x, sig_y,
                               sig_ctx.analysis_list[0][1],
                               sig_ctx.analysis_list[0][0], cnb, FOOTER_NAME_FS)
        else:
            mid = (n + 1) // 2
            row_spacing = 6*mm
            row1_y = sig_y + row_spacing
            row2_y = sig_y - row_spacing
            item_w = 38*mm

            ax = sig_start_x
            for i in range(mid):
                name, sig = sig_ctx.analysis_list[i]
                _draw_sig_on_canvas(canvas, ax, row1_y, sig, name, cnb, FOOTER_NAME_FS)
                ax += item_w

            ax = sig_start_x
            for i in range(mid, n):
                name, sig = sig_ctx.analysis_list[i]
                _draw_sig_on_canvas(canvas, ax, row2_y, sig, name, cnb, FOOTER_NAME_FS)
                ax += item_w


    canvas.setFont(cnb, FOOTER_FS)
    canvas.setFillColor(HexColor('#000000'))
    canvas.drawString(FOOTER_MID_X, FOOTER_Y, '校核人员：')
    midsig_x = FOOTER_MID_X + canvas.stringWidth('校核人员：') + 2*mm
    _draw_sig_on_canvas(canvas, midsig_x, sig_y, sig_ctx.verifier_sig,
                       sig_ctx.verifier_name, cnb, FOOTER_NAME_FS)


    canvas.drawString(FOOTER_RIGHT_X, FOOTER_Y, '复核人员：')
    rsig_x = FOOTER_RIGHT_X + canvas.stringWidth('复核人员：') + 2*mm
    _draw_sig_on_canvas(canvas, rsig_x, sig_y, sig_ctx.reviewer_sig,
                       sig_ctx.reviewer_name, cnb, FOOTER_NAME_FS)

    canvas.restoreState()


def _draw_gas_prep_footer(canvas, cnb, sig_ctx):
    _draw_footer_common(canvas, cnb, '分析人员：', sig_ctx, None, left_type='gas_prep')


def _draw_sniffer_footer(canvas, cnb, sig_ctx, page_num=None):
    _draw_footer_common(canvas, cnb, '分析人员：', sig_ctx, None, left_type='sniffer', page_num=page_num)


def _draw_results_footer(canvas, cnb, sig_ctx):
    _draw_footer_common(canvas, cnb, '分析人员：', sig_ctx, None, left_type='gas_prep')






AMBIENT_HEADER_H = 45*mm
AMBIENT_FOOTER_H = 14*mm                                  


STATIONARY_HEADER_H = 45*mm
STATIONARY_FOOTER_H = 14*mm                                  


def _make_ambient_page_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, AMBIENT_FOOTER_H, 257*mm, 210*mm - AMBIENT_HEADER_H - AMBIENT_FOOTER_H, id='body')
    return PageTemplate(
        id='Main',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_sniffer_footer(c, cnb, sig_ctx, c.getPageNumber())),
    )

def _make_ambient_gas_prep_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, AMBIENT_FOOTER_H, 257*mm, 210*mm - AMBIENT_HEADER_H - AMBIENT_FOOTER_H, id='body')
    return PageTemplate(
        id='GasPrep',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_gas_prep_footer(c, cnb, sig_ctx)),
    )

def _make_ambient_sniffer_page_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, AMBIENT_FOOTER_H, 257*mm, 210*mm - AMBIENT_HEADER_H - AMBIENT_FOOTER_H, id='body')
    return PageTemplate(
        id='Sniffer',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_sniffer_footer(c, cnb, sig_ctx, c.getPageNumber())),
    )

def _make_ambient_results_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, AMBIENT_FOOTER_H, 257*mm, 210*mm - AMBIENT_HEADER_H - AMBIENT_FOOTER_H, id='body')
    return PageTemplate(
        id='Results',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_results_footer(c, cnb, sig_ctx)),
    )


def _make_stationary_page_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, STATIONARY_FOOTER_H, 257*mm, 210*mm - STATIONARY_HEADER_H - STATIONARY_FOOTER_H, id='body')
    return PageTemplate(
        id='Main',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_sniffer_footer(c, cnb, sig_ctx, c.getPageNumber())),
    )

def _make_stationary_gas_prep_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, STATIONARY_FOOTER_H, 257*mm, 210*mm - STATIONARY_HEADER_H - STATIONARY_FOOTER_H, id='body')
    return PageTemplate(
        id='GasPrep',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_gas_prep_footer(c, cnb, sig_ctx)),
    )

def _make_stationary_sniffer_page_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, STATIONARY_FOOTER_H, 257*mm, 210*mm - STATIONARY_HEADER_H - STATIONARY_FOOTER_H, id='body')
    return PageTemplate(
        id='Sniffer',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_sniffer_footer(c, cnb, sig_ctx, c.getPageNumber())),
    )

def _make_stationary_results_template(exp, cn, cnb, sig_ctx):
    frame = Frame(20*mm, STATIONARY_FOOTER_H, 257*mm, 210*mm - STATIONARY_HEADER_H - STATIONARY_FOOTER_H, id='body')
    return PageTemplate(
        id='Results',
        frames=[frame],
        onPage=lambda c, d: (_draw_page_header(c, d, exp, cn, cnb), _draw_results_footer(c, cnb, sig_ctx)),
    )


P = Paragraph; TS = TableStyle


def export_pdf(exp, rounds, sniffers, final_result, effective_sub_rounds=None,
               control_number='', sig_data=None, sniffer_users=None):
    if exp.sample_type in ('ambient', 'fugitive'):
        return _build_ambient_pdf(exp, rounds, sniffers, final_result,
                                  control_number=control_number,
                                  sig_data=sig_data,
                                  sniffer_users=sniffer_users)
    else:
        return _build_stationary_pdf(exp, rounds, sniffers, final_result,
                                     effective_sub_rounds=effective_sub_rounds,
                                     control_number=control_number,
                                     sig_data=sig_data,
                                     sniffer_users=sniffer_users)



def _build_ambient_pdf(exp, rounds, sniffers, final_result, control_number='',
                        sig_data=None, sniffer_users=None):
    sig_data = sig_data or {}
    sniffer_users = sniffer_users or []


    sig_ctx = _SigContext()
    sig_ctx.preparer1_name = sig_data.get('preparer1_name', '')
    sig_ctx.preparer2_name = sig_data.get('preparer2_name', '')
    sig_ctx.preparer1_sig = _decode_signature_buf(sig_data.get('preparer1_sig', ''))
    sig_ctx.preparer2_sig = _decode_signature_buf(sig_data.get('preparer2_sig', ''))
    sig_ctx.verifier_name = sig_data.get('verifier_name', '')
    sig_ctx.verifier_sig = _decode_signature_buf(sig_data.get('verifier_sig', ''))
    sig_ctx.reviewer_name = sig_data.get('reviewer_name', '')
    sig_ctx.reviewer_sig = _decode_signature_buf(sig_data.get('reviewer_sig', ''))

    buf = io.BytesIO()
    sans_bold, _, serif_reg, serif_bold = _init_cn_fonts()
    NumberedCanvas = _make_numbered_canvas(serif_reg, control_number=control_number)

    doc = BaseDocTemplate(buf, pagesize=landscape(A4),
        topMargin=15*mm, bottomMargin=10*mm,
        leftMargin=20*mm, rightMargin=20*mm)
    doc.addPageTemplates([
        _make_ambient_gas_prep_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_ambient_page_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_ambient_sniffer_page_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_ambient_results_template(exp, sans_bold, serif_reg, sig_ctx),
    ])

    stl_s = ParagraphStyle('S', fontName=serif_reg, fontSize=7.5, leading=10, alignment=TA_CENTER)
    stl_sb = ParagraphStyle('SB', fontName=sans_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)
    stl_n = ParagraphStyle('N', fontName=serif_reg, fontSize=9, leading=13, alignment=TA_CENTER)
    stl_xs = ParagraphStyle('XS', fontName=serif_reg, fontSize=6.5, leading=8, alignment=TA_CENTER)
    stl_bi = ParagraphStyle('BI', fontName=serif_reg, fontSize=7.5, leading=9, alignment=TA_CENTER)
    stl_bi_b = ParagraphStyle('BIB', fontName=sans_bold, fontSize=7.5, leading=9, alignment=TA_CENTER)
    stl_r = ParagraphStyle('R', fontName=serif_reg, fontSize=8, leading=10, alignment=TA_RIGHT)
    stl_sbf = ParagraphStyle('SBF', fontName=serif_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)

    elements = []


    _pdf_gas_prep_record(elements, exp, rounds, sniffers, stl_s, stl_sb, stl_xs, stl_bi, serif_reg, sans_bold)

    elements.append(NextPageTemplate('Main'))
    elements.append(PageBreak())



    sig_ctx.sniffer_names = []
    sig_ctx.sniffer_sigs = []
    for i, s in enumerate(sniffers):
        s_user = sniffer_users[i] if i < len(sniffer_users) else None
        sig_ctx.sniffer_names.append(s.name)
        sig_ctx.sniffer_sigs.append(_decode_signature_buf(s_user.signature) if s_user else None)
    sig_ctx.sniffer_start_page = 2                    

    for i, s in enumerate(sniffers):
        if i > 0:
            elements.append(PageBreak())
        _pdf_sniffer_individual_page(elements, exp, rounds, s, i + 1,
                                     stl_s, stl_sb, stl_xs, stl_n, serif_reg, serif_bold, stl_sbf)


    elements.append(NextPageTemplate('Results'))

    sig_ctx.analysis_list = []
    for i, s in enumerate(sniffers):
        s_user = sniffer_users[i] if i < len(sniffer_users) else None
        s_sig = _decode_signature_buf(s_user.signature) if s_user else None
        sig_ctx.analysis_list.append((s.name, s_sig))
    elements.append(PageBreak())
    _pdf_ambient_results(elements, exp, rounds, sniffers, final_result,
                         stl_s, stl_sb, stl_xs, stl_bi, serif_reg, serif_bold, stl_sbf)

    doc.build(elements, canvasmaker=NumberedCanvas)
    buf.seek(0)
    return buf.read()



def _build_stationary_pdf(exp, rounds, sniffers, final_result, effective_sub_rounds=None,
                           control_number='', sig_data=None, sniffer_users=None):
    sig_data = sig_data or {}
    sniffer_users = sniffer_users or []

    sig_ctx = _SigContext()
    sig_ctx.preparer1_name = sig_data.get('preparer1_name', '')
    sig_ctx.preparer2_name = sig_data.get('preparer2_name', '')
    sig_ctx.preparer1_sig = _decode_signature_buf(sig_data.get('preparer1_sig', ''))
    sig_ctx.preparer2_sig = _decode_signature_buf(sig_data.get('preparer2_sig', ''))
    sig_ctx.verifier_name = sig_data.get('verifier_name', '')
    sig_ctx.verifier_sig = _decode_signature_buf(sig_data.get('verifier_sig', ''))
    sig_ctx.reviewer_name = sig_data.get('reviewer_name', '')
    sig_ctx.reviewer_sig = _decode_signature_buf(sig_data.get('reviewer_sig', ''))

    if effective_sub_rounds is None:
        effective_sub_rounds = [1, 2]
    buf = io.BytesIO()
    sans_bold, _, serif_reg, serif_bold = _init_cn_fonts()
    NumberedCanvas = _make_numbered_canvas(serif_reg, control_number=control_number)

    doc = BaseDocTemplate(buf, pagesize=landscape(A4),
        topMargin=15*mm, bottomMargin=10*mm,
        leftMargin=20*mm, rightMargin=20*mm)
    doc.addPageTemplates([
        _make_stationary_gas_prep_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_stationary_page_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_stationary_sniffer_page_template(exp, sans_bold, serif_reg, sig_ctx),
        _make_stationary_results_template(exp, sans_bold, serif_reg, sig_ctx),
    ])

    stl_s = ParagraphStyle('S', fontName=serif_reg, fontSize=7.5, leading=10, alignment=TA_CENTER)
    stl_sb = ParagraphStyle('SB', fontName=sans_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)
    stl_n = ParagraphStyle('N', fontName=serif_reg, fontSize=9, leading=13, alignment=TA_CENTER)
    stl_xs = ParagraphStyle('XS', fontName=serif_reg, fontSize=6.5, leading=8, alignment=TA_CENTER)
    stl_bi = ParagraphStyle('BI', fontName=serif_reg, fontSize=7.5, leading=9, alignment=TA_CENTER)
    stl_bi_b = ParagraphStyle('BIB', fontName=sans_bold, fontSize=7.5, leading=9, alignment=TA_CENTER)
    stl_r = ParagraphStyle('R', fontName=serif_reg, fontSize=8, leading=10, alignment=TA_RIGHT)
    stl_sbf = ParagraphStyle('SBF', fontName=serif_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)

    elements = []


    _pdf_gas_prep_record_orig(elements, exp, rounds, sniffers, stl_s, stl_sb, stl_xs, serif_reg, sans_bold,
                              effective_sub_rounds=effective_sub_rounds)

    elements.append(NextPageTemplate('Main'))
    elements.append(PageBreak())



    sig_ctx.sniffer_names = []
    sig_ctx.sniffer_sigs = []
    sniffer_subset = sniffers[:4]
    for i, s in enumerate(sniffer_subset):
        s_user = sniffer_users[i] if i < len(sniffer_users) else None
        sig_ctx.sniffer_names.append(s.name)
        sig_ctx.sniffer_sigs.append(_decode_signature_buf(s_user.signature) if s_user else None)
    sig_ctx.sniffer_start_page = 2                    

    for i, s in enumerate(sniffer_subset):
        if i > 0:
            elements.append(PageBreak())
        _pdf_sniffer_individual_page_stationary(elements, exp, rounds, s, i + 1,
                                     stl_s, stl_sb, stl_xs, stl_n, serif_reg, serif_bold,
                                     effective_sub_rounds=effective_sub_rounds)


    elements.append(NextPageTemplate('Results'))
    sig_ctx.analysis_list = []
    for i, s in enumerate(sniffers):
        s_user = sniffer_users[i] if i < len(sniffer_users) else None
        s_sig = _decode_signature_buf(s_user.signature) if s_user else None
        sig_ctx.analysis_list.append((s.name, s_sig))
    elements.append(PageBreak())
    _pdf_stationary_results(elements, exp, rounds, sniffers, final_result,
                            stl_s, stl_sb, serif_reg, serif_bold,
                            effective_sub_rounds=effective_sub_rounds)

    doc.build(elements, canvasmaker=NumberedCanvas)
    buf.seek(0)
    return buf.read()


def _pdf_basic_info(elements, exp, stl_bi, stl_bi_b, cn, cnb):
    stype = _sample_type_name(exp.sample_type)
    method = exp.method_standard or 'HJ 1262-2022'
    p1_name = exp.preparer1.display_name if exp.preparer1_id and exp.preparer1 else ''
    p2_name = exp.preparer2.display_name if exp.preparer2_id and exp.preparer2 else ''

    info = [
        [P('<b>任务单号</b>', stl_bi_b), P(exp.commission_no or '', stl_bi),
         P('<b>样品编号</b>', stl_bi_b), P(exp.sample_code or '', stl_bi),
         P('<b>样品类型</b>', stl_bi_b), P(stype, stl_bi),
         P('<b>分析方法</b>', stl_bi_b), P(method, stl_bi)],
        [P('<b>分析日期</b>', stl_bi_b), P(str(exp.analysis_date) if exp.analysis_date else '', stl_bi),
         P('<b>环境温度(℃)</b>', stl_bi_b), P(str(exp.env_temperature) if exp.env_temperature else '', stl_bi),
         P('<b>环境湿度(%RH)</b>', stl_bi_b), P(str(exp.env_humidity) if exp.env_humidity else '', stl_bi),
         P('<b>嗅辨袋体积(L)</b>', stl_bi_b), P(str(exp.bag_volume), stl_bi)],
        [P('<b>配气师1</b>', stl_bi_b), P(p1_name, stl_bi),
         P('<b>配气师2</b>', stl_bi_b), P(p2_name, stl_bi),
         P('<b>采样日期</b>', stl_bi_b), P(str(exp.sampling_date) if exp.sampling_date else '', stl_bi),
         P('<b>采样方法</b>', stl_bi_b), P(exp.sampling_method or '', stl_bi)],
    ]
    page_w = 257*mm
    LW = 22*mm
    VW = (page_w - 4*LW) / 4
    it = Table(info, colWidths=[LW, VW, LW, VW, LW, VW, LW, VW])
    it.setStyle(TS([
        ('GRID', (0,0),(-1,-1), 0.4, (0,0,0)),
        ('VALIGN', (0,0),(-1,-1), 'MIDDLE'),
    ]))
    for row in range(3):
        for ci in range(0, 8, 2):
            it.setStyle(TS([('BACKGROUND', (ci, row), (ci, row), (0.85,0.92,0.98))]))
    elements.append(it)


def _pdf_gas_prep_record(elements, exp, rounds, sniffers, stl_s, stl_sb, stl_xs, stl_bi, cn, cnb):
    from models import SnifferRoundAssignment


    elements.append(Spacer(1, 5*mm))
    elements.append(P('<b>配气原始记录</b>', ParagraphStyle('GH', fontName=cnb, fontSize=10, alignment=TA_CENTER)))

    elements.append(Spacer(1, 5*mm))


    assign_map = {}                                         
    for rd in rounds:
        assigns = SnifferRoundAssignment.query.filter_by(round_id=rd.id).all()
        for a in assigns:
            assign_map[(rd.id, a.sniffer_id)] = a.correct_bag


    dil_data = {}                                                     
    for rd in rounds:
        dil = rd.dilution_factor
        if dil not in dil_data:
            dil_data[dil] = []
        dil_data[dil].append(rd)
    for dil in dil_data:
        dil_data[dil] = sorted(dil_data[dil], key=lambda x: x.sub_round_number)


    rp = exp.repetition_count          
    nd = len(FULL_DILUTION_SEQ)
    page_w = 257*mm                          
    cw_label = 22*mm
    n_data_cols = nd * rp * 3
    cw_bag = (page_w - cw_label) / n_data_cols

    tbl = []


    r0 = [P('<b>稀释倍数</b>', stl_s)]
    for dil in FULL_DILUTION_SEQ:
        r0.append(P(f'<b>{dil}</b>', stl_sb))
        for _ in range(rp * 3 - 1):
            r0.append(P('', stl_s))
    tbl.append(r0)


    r1 = [P('<b>注入体积\n(mL)</b>', stl_xs)]
    for dil in FULL_DILUTION_SEQ:
        rd_list = dil_data.get(dil, [])
        vol = str(rd_list[0].sample_volume_ml or 0) if rd_list else '/'
        r1.append(P(vol, stl_s))
        for _ in range(rp * 3 - 1):
            r1.append(P('', stl_s))
    tbl.append(r1)


    r2 = [P('<b>实验次数</b>', stl_s)]
    for dil in FULL_DILUTION_SEQ:
        for rep_num in range(1, rp + 1):
            r2.append(P(str(rep_num), stl_s))
            r2.append(P('', stl_s))
            r2.append(P('', stl_s))
    tbl.append(r2)


    r3 = [P('<b>嗅辨袋编码</b>', stl_s)]
    for dil in FULL_DILUTION_SEQ:
        for rep_num in range(1, rp + 1):
            for bag in ['A', 'B', 'C']:
                r3.append(P(bag, stl_xs))
    tbl.append(r3)


    for s in sniffers:
        sr = [P(s.name, stl_s)]
        for dil in FULL_DILUTION_SEQ:
            rd_list = dil_data.get(dil, [])
            if rd_list:
                for rd in rd_list:
                    cb = assign_map.get((rd.id, s.id))
                    if cb:
                        bgs = {b: (b == cb) for b in ['A', 'B', 'C']}
                    else:
                        bgs = {'A': rd.bag_a_odorous, 'B': rd.bag_b_odorous, 'C': rd.bag_c_odorous}
                    for bag in ['A', 'B', 'C']:
                        mk = 'O' if bgs[bag] else '×'
                        sr.append(P(mk, stl_s))

                remaining = rp - len(rd_list)
                for _ in range(remaining * 3):
                    sr.append(P('/', stl_s))
            else:
                for _ in range(rp * 3):
                    sr.append(P('/', stl_s))
        tbl.append(sr)


    nr = [P('<b>注</b>', stl_s)]
    nr.append(P('O代表注入样品（有臭气）， ×代表仅注入清洁空气， /代表没有进行实验。', stl_s))
    tbl.append(nr)


    cws = [cw_label] + [cw_bag] * n_data_cols

    scmds = [
        ('GRID', (0,0), (-1,-1), 0.3, (0,0,0)),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('BACKGROUND', (0,0), (0,-1), (0.9,0.95,1)),
        ('BACKGROUND', (0,0), (-1,0), (0.85,0.92,0.83)),
        ('BACKGROUND', (0,1), (-1,1), (0.95,0.95,0.95)),
        ('BACKGROUND', (0,2), (-1,2), (0.95,0.95,0.95)),
        ('BACKGROUND', (0,3), (-1,3), (0.95,0.95,0.95)),
    ]

    col = 1
    for dil in FULL_DILUTION_SEQ:
        ec = col + rp * 3 - 1
        scmds.append(('SPAN', (col, 0), (ec, 0)))
        scmds.append(('SPAN', (col, 1), (ec, 1)))
        col = ec + 1

    col = 1
    for dil in FULL_DILUTION_SEQ:
        for rep_num in range(1, rp + 1):
            ec = col + 2
            scmds.append(('SPAN', (col, 2), (ec, 2)))
            col = ec + 1

    note_row = len(tbl) - 1
    scmds.append(('SPAN', (1, note_row), (n_data_cols, note_row)))
    scmds.append(('BACKGROUND', (0, note_row), (-1, note_row), (0.95,0.95,0.95)))


    rh_list = [None] * len(tbl)
    rh_list[0] = 8*mm
    rh_list[1] = 8*mm
    rh_list[2] = 8*mm
    t = Table(tbl, colWidths=cws, repeatRows=4, rowHeights=rh_list)
    t.setStyle(TS(scmds))
    elements.append(t)










def _pdf_gas_prep_record_orig(elements, exp, rounds, sniffers, stl_s, stl_sb, stl_xs, cn, cnb, effective_sub_rounds=None):
    if effective_sub_rounds is None:
        effective_sub_rounds = [1, 2]
    from models import SnifferResult, SnifferRoundAssignment
    elements.append(Spacer(1, 5*mm))
    elements.append(P('<b>配气原始记录</b>', ParagraphStyle('GH', fontName=cnb, fontSize=10, alignment=TA_CENTER)))
    elements.append(Spacer(1, 5*mm))

    if not rounds:
        elements.append(P('暂无配气数据', stl_s))
        return


    dil_map = {}
    for rd in rounds:
        dil = rd.dilution_factor
        if dil not in dil_map:
            dil_map[dil] = []
        dil_map[dil].append(rd)
    for dil in dil_map:
        dil_map[dil] = sorted(dil_map[dil], key=lambda x: x.sub_round_number)

    rp = exp.repetition_count           
    nd = len(STATIONARY_DILUTION_SEQ)
    per_dil = rp * 3                  


    page_w = 257*mm
    cw_label = 18*mm
    n_data_cols = nd * per_dil      
    total_cols = 1 + n_data_cols      
    cw_bag = (page_w - cw_label) / n_data_cols


    tbl = []


    r0 = [P('<b>稀释倍数</b>', stl_s)]
    for dil in STATIONARY_DILUTION_SEQ:
        r0.append(P(f'<b>{dil}</b>', stl_sb))
        for _ in range(per_dil - 1):
            r0.append(P('', stl_sb))
    tbl.append(r0)


    r1 = [P('<b>注入体积(mL)</b>', stl_xs)]
    for dil in STATIONARY_DILUTION_SEQ:
        subs = dil_map.get(dil, [])
        val = str(subs[0].sample_volume_ml or 0) if subs else '/'
        r1.append(P(val, stl_s))
        for _ in range(per_dil - 1):
            r1.append(P('', stl_s))
    tbl.append(r1)


    r2 = [P('<b>清洁空气(L)</b>', stl_xs)]
    for dil in STATIONARY_DILUTION_SEQ:
        subs = dil_map.get(dil, [])
        if subs:
            inj = subs[0].sample_volume_ml or 0
            val = str(gb_round(exp.bag_volume - inj / 1000.0, 3))
        else:
            val = '/'
        r2.append(P(val, stl_s))
        for _ in range(per_dil - 1):
            r2.append(P('', stl_s))
    tbl.append(r2)



    r3 = [P('<b>实验次数</b>', stl_s)]
    for dil in STATIONARY_DILUTION_SEQ:
        for display_idx in range(1, len(effective_sub_rounds) + 1):
            r3.append(P(f'{display_idx}', stl_s))
            for _ in range(2):                  
                r3.append(P('', stl_s))
    tbl.append(r3)


    r4 = [P('<b>嗅辨袋编码</b>', stl_xs)]
    for dil in STATIONARY_DILUTION_SEQ:
        for _ in effective_sub_rounds:
            for bag in ['A', 'B', 'C']:
                r4.append(P(bag, stl_xs))
    tbl.append(r4)


    for s in sniffers:
        sr = [P(s.name, stl_s)]
        for dil in STATIONARY_DILUTION_SEQ:
            subs = dil_map.get(dil, [])
            if subs:

                filtered_subs = [srd for srd in subs if srd.sub_round_number in effective_sub_rounds]
                for srd in filtered_subs:
                    assigns = SnifferRoundAssignment.query.filter_by(round_id=srd.id).all()
                    amap = {a.sniffer_id: a.correct_bag for a in assigns}
                    if s.id in amap:
                        od = amap[s.id]
                        bgs = {b: (b == od) for b in ['A', 'B', 'C']}
                    else:
                        bgs = {'A': srd.bag_a_odorous, 'B': srd.bag_b_odorous, 'C': srd.bag_c_odorous}
                    for bag in ['A', 'B', 'C']:
                        mk = 'O' if bgs[bag] else '×'
                        sr.append(P(mk, stl_s))
            else:
                for _ in range(per_dil):
                    sr.append(P('/', stl_s))
        tbl.append(sr)


    note_df = P('O代表注入样品（有臭气）  ×代表仅注入清洁空气  /代表没有进行实验', stl_s)
    nr = [P('<b>注</b>', stl_s), note_df] + [P('', stl_s)] * (total_cols - 2)
    tbl.append(nr)


    cws = [cw_label] + [cw_bag] * n_data_cols


    scmds = [
        ('GRID', (0, 0), (-1, -1), 0.3, (0, 0, 0)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 0), (0, -1), (0.9, 0.95, 1)),
        ('BACKGROUND', (0, 0), (-1, 0), (0.85, 0.92, 0.83)),
        ('BACKGROUND', (0, 1), (-1, 1), (0.95, 0.95, 0.95)),
        ('BACKGROUND', (0, 2), (-1, 2), (0.95, 0.95, 0.95)),
        ('BACKGROUND', (0, 3), (-1, 3), (0.92, 0.96, 0.88)),
    ]

    col = 1
    for _ in STATIONARY_DILUTION_SEQ:
        ec = col + per_dil - 1
        scmds.append(('SPAN', (col, 0), (ec, 0)))        
        scmds.append(('SPAN', (col, 1), (ec, 1)))        
        scmds.append(('SPAN', (col, 2), (ec, 2)))        

        for si in range(rp):
            sc = col + si * 3
            sec = sc + 2
            scmds.append(('SPAN', (sc, 3), (sec, 3)))
        col = ec + 1

    note_row = len(tbl) - 1
    scmds.append(('SPAN', (1, note_row), (n_data_cols, note_row)))
    scmds.append(('BACKGROUND', (0, note_row), (-1, note_row), (0.95, 0.95, 0.95)))

    t = Table(tbl, colWidths=cws, repeatRows=5)
    t.setStyle(TS(scmds))
    elements.append(t)










def _pdf_ambient_results(elements, exp, rounds, sniffers, final_result,
                          stl_s, stl_sb, stl_xs, stl_bi, cn, cnb, stl_sbf=None):
    from models import SnifferResult
    if stl_sbf is None:
        stl_sbf = stl_s           


    elements.append(Spacer(1, 12*mm))
    elements.append(P('<b>嗅辨结果记录表</b>', ParagraphStyle('SH2', fontName=cnb, fontSize=10, alignment=TA_CENTER)))

    elements.append(Spacer(1, 5*mm))

    ns = len(sniffers)
    rp = exp.repetition_count
    nd = len(FULL_DILUTION_SEQ)


    dil_rounds = {}                                                                
    for rd in rounds:
        dil = rd.dilution_factor
        if dil not in dil_rounds:
            dil_rounds[dil] = []
        dil_rounds[dil].append(rd)
    for dil in dil_rounds:
        dil_rounds[dil].sort(key=lambda r: r.sub_round_number)


    result_cache = {}
    for rd in rounds:
        for res in SnifferResult.query.filter_by(round_id=rd.id).all():
            result_cache[(rd.id, res.sniffer_id)] = res

    tbl = []


    r0 = [P('<b>稀释倍数</b>', stl_sbf), P('<b>实验次数</b>', stl_sbf)]
    for s in sniffers:
        r0.append(P(f'<b>{s.name}</b>', stl_sbf))
    tbl.append(r0)


    for dil in FULL_DILUTION_SEQ:
        dil_rd_list = dil_rounds.get(dil, [])
        for rep_idx in range(rp):
            rd = dil_rd_list[rep_idx] if rep_idx < len(dil_rd_list) else None

            if rep_idx == 0:
                row = [P(f'{dil}', stl_s), P(str(rep_idx + 1), stl_s)]
            else:
                row = [P('', stl_s), P(str(rep_idx + 1), stl_s)]
            for sniffer in sniffers:
                if rd:
                    res = result_cache.get((rd.id, sniffer.id))
                    if res and res.selected_bag:
                        if res.confidence == 'uncertain':
                            mk = 'Δ'
                        elif res.is_correct:
                            mk = 'O'
                        else:
                            mk = '×'
                    else:
                        mk = '/'
                else:
                    mk = '/'
                row.append(P(mk, stl_s))
            tbl.append(row)


        a = b = c = 0
        for rd_ in dil_rd_list:
            for sniffer in sniffers:
                res = result_cache.get((rd_.id, sniffer.id))
                if not res:
                    continue
                if res.is_correct:
                    if res.confidence == 'uncertain':
                        b += 1
                    else:
                        a += 1
                else:
                    c += 1
        total_n = a + b + c
        if total_n > 0:
            m_val = gb_round((1.00 * a + 0.33 * b) / total_n, 4)
            abc_txt = f'<b>a={a}  b={b}  c={c}</b>'
            m_txt = f'<b>M=({a}1.00+{b}0.33)/{total_n}={m_val}</b>'

            inner_tbl = Table([
                [P(abc_txt, stl_xs), P('', stl_s), P(m_txt, stl_xs)]
            ], colWidths=[None, 10*mm, None])
            inner_tbl.setStyle(TS([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ]))
        else:

            inner_tbl = P('<b>/</b>', stl_xs)
        mr = [P('<b>小组正解平均率M</b>', stl_xs), P('', stl_s), inner_tbl]
        for _ in range(ns - 1):
            mr.append(P('', stl_s))
        tbl.append(mr)


    ocv = str(final_result.odor_concentration) if final_result else '-'
    ocr = [P('<b>臭气浓度</b>', stl_s), P('', stl_s), P(f'<b>{ocv}</b>', stl_sb)]
    for _ in range(ns - 1):
        ocr.append(P('', stl_s))
    tbl.append(ocr)


    ntr = [P('<b>注</b>', stl_s), P('', stl_s), P('O 正确  × 错误  Δ不明确    /未进行实验', stl_xs)]
    for _ in range(ns - 1):
        ntr.append(P('', stl_s))
    tbl.append(ntr)


    page_w = 257*mm
    dil_w = 18*mm
    rep_w = 15*mm
    sniffer_w = (page_w - dil_w - rep_w) / max(ns, 1)
    cws = [dil_w, rep_w] + [sniffer_w] * ns


    scmds = [
        ('GRID', (0, 0), (-1, -1), 0.3, (0, 0, 0)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 0), (-1, 0), (0.85, 0.92, 0.83)),        
    ]


    data_row = 1                
    for dil_idx, dil in enumerate(FULL_DILUTION_SEQ):
        if rp > 1:
            scmds.append(('SPAN', (0, data_row), (0, data_row + rp - 1)))           
        data_row += rp


        scmds.append(('SPAN', (0, data_row), (1, data_row)))
        scmds.append(('SPAN', (2, data_row), (1 + ns, data_row)))
        scmds.append(('BACKGROUND', (0, data_row), (-1, data_row), (1, 0.95, 0.8)))        
        data_row += 1


    oc_row = data_row
    scmds.append(('SPAN', (0, oc_row), (1, oc_row)))
    scmds.append(('SPAN', (2, oc_row), (1 + ns, oc_row)))
    scmds.append(('BACKGROUND', (0, oc_row), (-1, oc_row), (0.9, 0.95, 1)))
    data_row += 1


    nt_row = data_row
    scmds.append(('SPAN', (0, nt_row), (1, nt_row)))
    scmds.append(('SPAN', (2, nt_row), (1 + ns, nt_row)))
    scmds.append(('BACKGROUND', (0, nt_row), (-1, nt_row), (0.95, 0.95, 0.95)))

    t = Table(tbl, colWidths=cws, repeatRows=1)
    t.setStyle(TS(scmds))
    elements.append(t)




def _pdf_sniffer_individual_page(elements, exp, rounds, sniffer, idx, stl_s, stl_sb, stl_xs, stl_n, cn, cnb, stl_sbf=None):
    from models import SnifferResult, SnifferRoundAssignment
    if stl_sbf is None:
        stl_sbf = stl_s           


    correct_bag_map = {}                                         
    for rd in rounds:
        assigns = SnifferRoundAssignment.query.filter_by(round_id=rd.id).all()
        for a in assigns:
            correct_bag_map[(rd.id, a.sniffer_id)] = a.correct_bag


    elements.append(Spacer(1, 5*mm))
    elements.append(P(f'<b>嗅 辨 表</b>',
                      ParagraphStyle('SNH', fontName=cnb, fontSize=12, alignment=TA_CENTER, spaceAfter=3*mm)))

    elements.append(P(f'嗅辨员：{sniffer.name}',
                      ParagraphStyle('SNS', fontName=cn, fontSize=9, alignment=TA_CENTER, spaceAfter=5*mm)))

    rp = exp.repetition_count


    rd_index = {}                               
    for rd in rounds:
        rd_index[(rd.dilution_factor, rd.sub_round_number)] = rd


    headers = ['稀释\n倍数', '实验\n次数', '有臭气\n袋号', '嗅辨员\n选择', '自信度', '是否\n正确']
    tbl = [[P(h, stl_sbf) for h in headers]]

    for dil in FULL_DILUTION_SEQ:
        for sn in range(1, rp + 1):
            srd = rd_index.get((dil, sn))
            row = [f'{dil}', f'第{sn}次']
            if srd:
                cb = correct_bag_map.get((srd.id, sniffer.id), srd.correct_bag or '-')
                row.append(cb)
                res = SnifferResult.query.filter_by(round_id=srd.id, sniffer_id=sniffer.id).first()
                if res and res.selected_bag:
                    row.append(res.selected_bag)
                    row.append('猜测' if res.confidence == 'uncertain' else '肯定')
                    row.append('O' if res.is_correct else '×')
                else:
                    row.extend(['/', '/', '/'])
            else:
                row.extend(['/', '/', '/'])
            tbl.append([P(v, stl_sb if isinstance(v, str) and v in ('O', '×') else stl_s)
                         for v in row])


    page_w = 257*mm
    col_w = page_w / 6
    cws = [col_w] * 6
    scmds = [
        ('GRID', (0, 0), (-1, -1), 0.3, (0, 0, 0)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 0), (-1, 0), (0.85, 0.92, 0.83)),
    ]

    total_data_rows = len(FULL_DILUTION_SEQ) * rp
    for ri_start in range(0, total_data_rows, rp):
        if rp > 1:
            scmds.append(('SPAN', (0, 1 + ri_start), (0, 1 + ri_start + rp - 1)))

    note_row = len(tbl)
    tbl.append([P('<b>注</b>', stl_s), P('O 正确   × 错误   自信度：肯定/猜测    / 未进行实验',
               ParagraphStyle('NT', fontName=cn, fontSize=6.5, alignment=TA_LEFT))])
    scmds.append(('SPAN', (1, note_row), (-1, note_row)))
    scmds.append(('BACKGROUND', (0, note_row), (-1, note_row), (0.95, 0.95, 0.95)))


    rh_list = [None] * len(tbl)
    rh_list[0] = 10*mm
    for di in range(len(FULL_DILUTION_SEQ)):
        for ri in range(rp):
            rh_list[1 + di * rp + ri] = 7*mm

    t = Table(tbl, colWidths=cws, rowHeights=rh_list)
    t.setStyle(TS(scmds))
    elements.append(t)




def _pdf_sniffer_individual_page_stationary(elements, exp, rounds, sniffer, idx, stl_s, stl_sb, stl_xs, stl_n, cn, cnb, effective_sub_rounds=None):
    from models import SnifferResult, SnifferRoundAssignment


    correct_bag_map = {}                                         
    for rd in rounds:
        assigns = SnifferRoundAssignment.query.filter_by(round_id=rd.id).all()
        for a in assigns:
            correct_bag_map[(rd.id, a.sniffer_id)] = a.correct_bag


    elements.append(Spacer(1, 10*mm))
    sz = ParagraphStyle('SNHS', fontName=cnb, fontSize=12, alignment=TA_CENTER, spaceAfter=1*mm)
    elements.append(P('<b>嗅 辨 表</b>', sz))
    sz2 = ParagraphStyle('SNSS', fontName=cn, fontSize=9, alignment=TA_CENTER, spaceAfter=3*mm)
    elements.append(P(f'嗅辨员：{sniffer.name}', sz2))

    rp = exp.repetition_count           
    nd = len(STATIONARY_DILUTION_SEQ)     
    if effective_sub_rounds is None:
        effective_sub_rounds = [1, 2]


    rd_index = {}
    for rd in rounds:
        rd_index[(rd.dilution_factor, rd.sub_round_number)] = rd




    hdr_top = ParagraphStyle('HTS', fontName=cnb, fontSize=8, leading=10, alignment=TA_CENTER)
    hdr_sub = ParagraphStyle('HSS', fontName=cnb, fontSize=7, leading=9, alignment=TA_CENTER)


    r0 = [P('稀释\n倍数', hdr_top)]
    r0.append(P('第1次实验', hdr_top))
    for _ in range(2):
        r0.append(P('', hdr_top))
    r0.append(P('第2次实验', hdr_top))
    for _ in range(2):
        r0.append(P('', hdr_top))
    tbl = [r0]


    sub_headers = ['有臭气\n袋号', '嗅辨员\n选择', '是否\n正确']
    r1 = [P('', hdr_sub)]                
    for _ in effective_sub_rounds:
        for h in sub_headers:
            r1.append(P(h, hdr_sub))
    tbl.append(r1)


    data_font = ParagraphStyle('SDS', fontName=cn, fontSize=8, leading=11, alignment=TA_CENTER)

    for dil in STATIONARY_DILUTION_SEQ:
        row = [f'{dil}']
        for actual_sn in effective_sub_rounds:
            srd = rd_index.get((dil, actual_sn))
            if srd:
                cb = correct_bag_map.get((srd.id, sniffer.id), srd.correct_bag or '-')
                row.append(cb)
                res = SnifferResult.query.filter_by(round_id=srd.id, sniffer_id=sniffer.id).first()
                if res and res.selected_bag:
                    row.append(res.selected_bag)
                    row.append('O' if res.is_correct else '×')
                else:
                    row.extend(['/', '/'])
            else:
                row.extend(['-', '/', '/'])
        tbl.append([P(v, stl_sb if isinstance(v, str) and v in ('O', '×') else data_font)
                     for v in row])


    page_w = 257*mm
    cw_dil = 35*mm                
    cw_col = (page_w - cw_dil) / 6          
    cws = [cw_dil] + [cw_col] * 6


    scmds = [
        ('GRID', (0, 0), (-1, -1), 0.3, (0, 0, 0)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 0), (-1, 1), (0.85, 0.92, 0.83)),        
    ]

    scmds.append(('SPAN', (0, 0), (0, 1)))

    scmds.append(('SPAN', (1, 0), (3, 0)))

    scmds.append(('SPAN', (4, 0), (6, 0)))


    for di in range(nd):
        ri = 2 + di                 
        if di % 2 == 0:
            scmds.append(('BACKGROUND', (0, ri), (-1, ri), (0.97, 0.97, 0.97)))


    note_row = 2 + nd               
    note_font = ParagraphStyle('NTS', fontName=cn, fontSize=7, leading=8, alignment=TA_LEFT)
    tbl.append([P('<b>注</b>', stl_s),
                P('O 正确   × 错误    / 未进行实验', note_font)])
    scmds.append(('SPAN', (1, note_row), (-1, note_row)))
    scmds.append(('BACKGROUND', (0, note_row), (-1, note_row), (0.95, 0.95, 0.95)))


    rh_list = [None] * len(tbl)
    rh_list[0] = 7*mm         
    rh_list[1] = 7*mm        
    for di in range(nd):
        rh_list[2 + di] = 8*mm       

    t = Table(tbl, colWidths=cws, rowHeights=rh_list, repeatRows=2)
    t.setStyle(TS(scmds))
    elements.append(t)




def _pdf_stationary_results(elements, exp, rounds, sniffers, final_result,
                             style_tiny, style_tiny_bold, cn_font, cn_font_bold,
                             effective_sub_rounds=None):
    if effective_sub_rounds is None:
        effective_sub_rounds = [1, 2]
    from models import SnifferResult
    import math


    elements.append(Spacer(1, 15*mm))

    sh = ParagraphStyle('SHdr2', fontName=cn_font_bold, fontSize=12, alignment=TA_CENTER)
    elements.append(Paragraph('<b>嗅辨结果记录表</b>', sh))
    elements.append(Spacer(1, 10*mm))

    sniffer_list = list(sniffers)[:4]
    rp = exp.repetition_count     
    dil_seq = STATIONARY_DILUTION_SEQ                                                
    nd = len(dil_seq)

    def _dlab(d):
        if d >= 10000: return f'{d//10000}万'
        return str(d)


    rd_sniff = {}
    for rd in rounds:
        key = (rd.dilution_factor, rd.sub_round_number)
        if key not in rd_sniff:
            rd_sniff[key] = {}
        for sr in SnifferResult.query.filter_by(round_id=rd.id).all():
            rd_sniff[key][sr.sniffer_id] = sr


    personal_xi_by_round = {}                                            
    for s in sniffer_list:
        for actual_sn in effective_sub_rounds:
            cds, wd = [], None
            for dil in dil_seq:
                sr = rd_sniff.get((dil, actual_sn), {}).get(s.id)
                if sr and sr.selected_bag:
                    if sr.is_correct: cds.append(dil)
                    elif wd is None: wd = dil
            if cds:
                a1 = max(cds)
                a2 = a1 * 3 if wd is None else wd
                personal_xi_by_round[(s.id, actual_sn)] = gb_round((math.log10(a1) + math.log10(a2)) / 2, 4)
            else:
                personal_xi_by_round[(s.id, actual_sn)] = None


    rel_dev_by_round = {}
    for actual_sn in effective_sub_rounds:
        xi_vals = [personal_xi_by_round.get((s.id, actual_sn)) for s in sniffer_list]
        xi_vals = [v for v in xi_vals if v is not None]
        if len(xi_vals) >= 2:
            xmean = sum(xi_vals) / len(xi_vals)
            stdev = gb_round(math.sqrt(sum((x - xmean)**2 for x in xi_vals) / (len(xi_vals) - 1)), 4)
            rel_dev_by_round[actual_sn] = gb_round(stdev / xmean, 4) if xmean != 0 else None
        else:
            rel_dev_by_round[actual_sn] = None


    page_w = 257*mm
    ncol = 1 + nd + 2                           
    cw_label = 22*mm
    cw_xi = 28*mm
    cw_rd = 22*mm
    cw_dil = (page_w - cw_label - cw_xi - cw_rd) / nd
    col_widths = [cw_label] + [cw_dil] * nd + [cw_xi, cw_rd]


    hd_font = ParagraphStyle('RSH', fontName=cn_font_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)
    dl_font = ParagraphStyle('RSD', fontName=cn_font, fontSize=7.5, leading=10, alignment=TA_CENTER)
    mk_font = ParagraphStyle('RSM', fontName=cn_font_bold, fontSize=7.5, leading=10, alignment=TA_CENTER)
    grp_font = ParagraphStyle('RSG', fontName=cn_font_bold, fontSize=8, leading=11, alignment=TA_CENTER)



    r0 = [Paragraph('<b>稀释倍数</b>', hd_font)]
    for d in dil_seq:
        r0.append(Paragraph(f'<b>{_dlab(d)}</b>', hd_font))
    r0.append(Paragraph('<b>个人嗅觉<br/>阈值</b>', hd_font))
    r0.append(Paragraph('<b>相对偏差</b>', hd_font))
    tbl = [r0]


    r1 = [Paragraph('<b>对数值</b>', hd_font)]
    for d in dil_seq:
        r1.append(Paragraph(f'{math.log10(d):.2f}', dl_font))
    r1.append(Paragraph('', dl_font))
    r1.append(Paragraph('', dl_font))
    tbl.append(r1)


    for display_idx, actual_sn in enumerate(effective_sub_rounds, 1):

        grp = [Paragraph(f'<b>第{display_idx}次实验</b>', grp_font)]
        for _ in range(nd + 2):
            grp.append(Paragraph('', dl_font))
        tbl.append(grp)

        for s in sniffer_list:
            row = [Paragraph(s.name, dl_font)]
            for dil in dil_seq:
                sr = rd_sniff.get((dil, actual_sn), {}).get(s.id)
                if sr and sr.selected_bag:
                    mark = '○' if sr.is_correct else '×'
                    row.append(Paragraph(mark, mk_font))
                else:
                    row.append(Paragraph('/', dl_font))
            xi_val = personal_xi_by_round.get((s.id, actual_sn))
            row.append(Paragraph(f'{xi_val:.4f}' if xi_val is not None else '-', dl_font))
            rd = rel_dev_by_round.get(actual_sn)
            row.append(Paragraph(f'{rd:.4f}' if (rd is not None and s == sniffer_list[0]) else '', dl_font))
            tbl.append(row)


    sn_a, sn_b = effective_sub_rounds[0], effective_sub_rounds[1]
    xi_round1 = {s.id: personal_xi_by_round.get((s.id, sn_a)) for s in sniffer_list}
    xi_round2 = {s.id: personal_xi_by_round.get((s.id, sn_b)) for s in sniffer_list}

    t_text = ''
    sids = [s.id for s in sniffer_list]
    ids_both = [sid for sid in sids if xi_round1[sid] is not None and xi_round2[sid] is not None]
    if len(ids_both) >= 3:
        diffs = [xi_round1[sid] - xi_round2[sid] for sid in ids_both]
        n_t = len(diffs)
        md = sum(diffs) / n_t
        var_t = sum((d - md)**2 for d in diffs) / (n_t - 1) if n_t > 1 else 1e-10
        std_t = math.sqrt(var_t) if var_t > 0 else 1e-10
        t_stat = abs(md / (std_t / math.sqrt(n_t)))
        t_crit_map = {3: 3.182, 4: 2.776, 5: 2.571}
        t_crit = t_crit_map.get(n_t - 1, 2.447)
        passed = t_stat < t_crit
        p_hint = 'P>0.05' if passed else 'P≤0.05'
        conclusion = '两组实验结果间无显著性差异' if passed else '两组实验结果间存在显著性差异'
        t_text = f'|t|={t_stat:.4f}＜{t_crit}=t({n_t-1},0.05)，则{p_hint}，表明{conclusion}'
    else:
        t_text = '数据不足，无法进行t检验'

    t_row = [Paragraph('<b>t检验</b>', hd_font)]
    t_row.append(Paragraph(t_text, dl_font))
    for _ in range(ncol - 2):
        t_row.append(Paragraph('', dl_font))
    tbl.append(t_row)


    oc = str(final_result.odor_concentration) if final_result and final_result.odor_concentration else '-'
    oc_row = [Paragraph('<b>臭气浓度</b>', hd_font)]
    oc_row.append(Paragraph(f'<b>{oc}</b>', mk_font))
    for _ in range(ncol - 2):
        oc_row.append(Paragraph('', dl_font))
    tbl.append(oc_row)


    note_row = [Paragraph('<b>注</b>', hd_font)]
    note_row.append(Paragraph('○ 答案正确，× 答案错误，/ 未进行实验', dl_font))
    for _ in range(ncol - 2):
        note_row.append(Paragraph('', dl_font))
    tbl.append(note_row)


    nrows = len(tbl)

    group_rows = []
    for ri in range(2, nrows):
        cell = tbl[ri][0]
        if hasattr(cell, 'getPlainText') and '次实验' in cell.getPlainText():
            group_rows.append(ri)

    t_ri = nrows - 3
    oc_ri = nrows - 2
    note_ri = nrows - 1

    scmds = [
        ('GRID', (0, 0), (-1, -1), 0.3, (0, 0, 0)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),

        ('BACKGROUND', (0, 0), (-1, 1), (0.85, 0.92, 0.83)),
    ]

    for gr in group_rows:
        scmds.append(('BACKGROUND', (0, gr), (-1, gr), (0.88, 0.94, 0.86)))
    scmds += [
        ('BACKGROUND', (0, t_ri), (-1, t_ri), (0.98, 0.98, 0.88)),
        ('BACKGROUND', (0, oc_ri), (-1, oc_ri), (0.9, 0.95, 1)),
        ('BACKGROUND', (0, note_ri), (-1, note_ri), (0.95, 0.95, 0.95)),
    ]


    for gi, gr in enumerate(group_rows):
        start = gr + 1
        end = group_rows[gi + 1] if gi + 1 < len(group_rows) else t_ri
        for si, ri in enumerate(range(start, end)):
            if si % 2 == 0:
                scmds.append(('BACKGROUND', (0, ri), (ncol - 2, ri), (0.97, 0.97, 0.97)))

        scmds.append(('BACKGROUND', (ncol - 1, start), (ncol - 1, end - 1), (1, 1, 1)))


    scmds.append(('SPAN', (ncol - 2, 0), (ncol - 2, 1)))
    scmds.append(('SPAN', (ncol - 1, 0), (ncol - 1, 1)))

    for gr in group_rows:
        scmds.append(('SPAN', (0, gr), (ncol - 1, gr)))

    for gi, gr in enumerate(group_rows):
        start = gr + 1
        end = group_rows[gi + 1] if gi + 1 < len(group_rows) else t_ri
        scmds.append(('SPAN', (ncol - 1, start), (ncol - 1, end - 1)))

    scmds.append(('SPAN', (1, t_ri), (ncol - 1, t_ri)))
    scmds.append(('SPAN', (1, oc_ri), (ncol - 1, oc_ri)))
    scmds.append(('SPAN', (1, note_ri), (ncol - 1, note_ri)))


    rhs = [6*mm, 6*mm]         

    for ri in range(2, nrows - 3):
        cell = tbl[ri][0]
        is_group = hasattr(cell, 'getPlainText') and '次实验' in cell.getPlainText()
        rhs.append(5*mm if is_group else 7*mm)
    rhs += [9*mm, 7*mm, 6*mm]                   

    t = Table(tbl, colWidths=col_widths, rowHeights=rhs, repeatRows=2)
    t.setStyle(TableStyle(scmds))
    elements.append(t)


