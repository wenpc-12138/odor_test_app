# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import os

from flask import Flask, request, jsonify, make_response
from flask_cors import CORS

from models import db
from config import PACKAGED_MODE, SECRET_KEY

try:
    from logger_config import get_logger
    _app_log = get_logger('app')
except Exception:
    import logging as _fallback_logging
    _app_log = _fallback_logging.getLogger('app')
    _app_log.setLevel(_fallback_logging.DEBUG)

from common.paths import _render_error_or_text
from services.db_init import init_db


app = Flask(__name__)

_base_dir = os.path.dirname(os.path.abspath(__file__))
if not PACKAGED_MODE:
    app.instance_path = os.path.join(_base_dir, 'test_instance')
    os.makedirs(app.instance_path, exist_ok=True)
else:
    app.instance_path = os.path.join(_base_dir, 'instance')

app.config['SECRET_KEY'] = SECRET_KEY
_db_path = os.environ.get('ODOR_DB_PATH', os.path.join(app.instance_path, 'experiment.db'))
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{_db_path}'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['JSON_AS_ASCII'] = False

CORS(app)
db.init_app(app)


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


from blueprints import register_blueprints
register_blueprints(app)


if __name__ == '__main__':
    import sys
    import socket

    with app.app_context():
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
        app.run(debug=debug_mode, host='0.0.0.0', port=5000, threaded=True)
    except socket.error as e:
        if e.errno == 10048 or 'already in use' in str(e).lower():
            print(f"[ERROR] 端口 5000 已被占用，请先运行 stop.bat 再重新启动")
        else:
            raise
