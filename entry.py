# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import os
import sys
import time
import threading
import subprocess
import logging
import atexit


logging.getLogger('werkzeug').setLevel(logging.ERROR)



from logger_config import setup_logging, get_logger, log_shutdown

_logdir = os.path.join(
    os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
    else os.path.dirname(os.path.abspath(__file__)),
    'data'
)
os.makedirs(_logdir, exist_ok=True)
setup_logging(_logdir)
_log = get_logger('entry')
atexit.register(log_shutdown)


def _ensure_admin():
    if os.environ.get('ODOR_ADMIN_RESTARTED') == '1':
        _log.info('UAC: 已通过提权重启，跳过重复检测')
        return
    try:
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            _log.info('UAC: 当前以管理员权限运行')
            return
        _log.warning('UAC: 非管理员权限，尝试提权重启...')
        os.environ['ODOR_ADMIN_RESTARTED'] = '1'
        if getattr(sys, 'frozen', False):
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, None, None, 1
            )
        else:
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, __file__, None, 1
            )
        _log.info('UAC: 提权重启已发起，当前进程退出')
        sys.exit(0)
    except Exception as e:
        _log.error(f'UAC: 提权检测异常: {e}')

_ensure_admin()


def _ensure_firewall_rule(port=5000):
    _log.info(f'防火墙: 开始检查端口 {port} 规则...')
    errors = []
    _fw_messages = []                                 



    try:
        for profile in ['domain', 'private', 'public']:
            rule_name = f'OdorSystem_TCP{port}_{profile}'
            check = subprocess.run(
                f'netsh advfirewall firewall show rule name="{rule_name}"',
                shell=True, capture_output=True,
                encoding='gbk', errors='replace'
            )
            if ('No rules match' in check.stdout or
                '没有与指定标准相匹配的规则' in check.stdout):
                _log.info(f'防火墙: netsh 添加规则 {rule_name}')
                _fw_messages.append(f'  [ADD] netsh {profile} 规则 {rule_name}')
                r = subprocess.run(
                    f'netsh advfirewall firewall add rule name="{rule_name}" '
                    f'dir=in action=allow protocol=TCP localport={port} '
                    f'profile={profile}',
                    shell=True, capture_output=True,
                    encoding='gbk', errors='replace'
                )
                if r.returncode != 0:
                    err = f'netsh {profile}: {r.stderr.strip()}'
                    _log.warning(f'防火墙: {err}')
                    errors.append(err)
                    _fw_messages.append(f'  [ERROR] {err}')
                else:
                    _fw_messages.append(f'  [OK] netsh {profile} 添加成功')
            else:
                _fw_messages.append(f'  [SKIP] netsh {profile} 规则已存在')

        any_rule = f'OdorSystem_TCP{port}_any'
        check_any = subprocess.run(
            f'netsh advfirewall firewall show rule name="{any_rule}"',
            shell=True, capture_output=True,
            encoding='gbk', errors='replace'
        )
        if ('No rules match' in check_any.stdout or
            '没有与指定标准相匹配的规则' in check_any.stdout):
            _log.info(f'防火墙: netsh 添加兜底规则 {any_rule}')
            _fw_messages.append(f'  [ADD] netsh any 兜底规则 {any_rule}')
            r = subprocess.run(
                f'netsh advfirewall firewall add rule name="{any_rule}" '
                f'dir=in action=allow protocol=TCP localport={port} '
                f'profile=any',
                shell=True, capture_output=True,
                encoding='gbk', errors='replace'
            )
            if r.returncode != 0:
                err = f'netsh any: {r.stderr.strip()}'
                _log.warning(f'防火墙: {err}')
                errors.append(err)
                _fw_messages.append(f'  [ERROR] {err}')
            else:
                _fw_messages.append(f'  [OK] netsh any 兜底添加成功')
        else:
            _fw_messages.append(f'  [SKIP] netsh any 兜底规则已存在')
    except Exception as e:
        err = f'netsh exception: {e}'
        _log.warning(f'防火墙: {err}')
        errors.append(err)
        _fw_messages.append(f'  [ERROR] {err}')



    try:
        ps_cmd = (
            f'New-NetFirewallRule -DisplayName "OdorSystem_TCP{port}_PS" '
            f'-Direction Inbound -Action Allow -Protocol TCP -LocalPort {port} '
            f'-Profile Private -ErrorAction SilentlyContinue'
        )
        _log.info(f'防火墙: PowerShell 添加规则')
        _fw_messages.append(f'  [ADD] PowerShell New-NetFirewallRule (Private)')
        r = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', ps_cmd],
            capture_output=True,
            encoding='utf-8', errors='replace', timeout=15
        )
        if r.returncode != 0 and r.stderr.strip():
            err = f'PowerShell: {r.stderr.strip()[:200]}'
            _log.warning(f'防火墙: {err}')
            errors.append(err)
            _fw_messages.append(f'  [ERROR] {err}')
        else:
            _fw_messages.append(f'  [OK] PowerShell 规则添加成功')
    except Exception as e:
        err = f'PowerShell exception: {e}'
        _log.warning(f'防火墙: {err}')
        errors.append(err)
        _fw_messages.append(f'  [ERROR] {err}')


    try:
        _fw_log_path = os.path.join(_logdir, 'firewall.log')
        with open(_fw_log_path, 'a', encoding='utf-8') as _fwf:
            _fwf.write(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] 防火墙检查 端口={port}\n')
            for msg in _fw_messages:
                _fwf.write(f'{msg}\n')
            status = f'共 {len(errors)} 个错误' if errors else '全部通过'
            _fwf.write(f'  结果: {status}\n\n')
    except Exception:
        pass

    if errors:
        _log.warning(f'防火墙: 全部 {len(errors)} 个错误已记录')
    else:
        _log.info(f'防火墙: 端口 {port} 规则检查/添加完成，无错误')

_ensure_firewall_rule(5000)


def _kill_port(port=5000):
    try:
        output = subprocess.check_output(
            ['netstat', '-ano'], shell=True,
            encoding='gbk', errors='replace',
            stderr=subprocess.DEVNULL
        )
        for line in output.split('\n'):
            if f':{port}' in line and 'LISTENING' in line:
                parts = line.strip().split()
                pid = parts[-1]
                if pid.isdigit():
                    _log.info(f'端口清理: 发现占用进程 PID={pid}，强制终止')
                    subprocess.run(
                        ['taskkill', '/F', '/PID', pid],
                        capture_output=True,
                        shell=True
                    )
                    time.sleep(0.5)
        _log.info(f'端口清理: 端口 {port} 清理完成')
    except Exception as e:
        _log.debug(f'端口清理: 无占用或清理异常 ({e})')

_kill_port(5000)

def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)

_FROZEN = getattr(sys, 'frozen', False)
if _FROZEN:
    _APP_DIR = os.path.dirname(sys.executable)
    os.chdir(_APP_DIR)
else:
    _APP_DIR = os.path.dirname(os.path.abspath(__file__))
    os.chdir(_APP_DIR)

os.environ['ODOR_PACKAGED'] = '1'

if _FROZEN:
    data_dir = os.path.join(_APP_DIR, 'data')
    os.makedirs(data_dir, exist_ok=True)
    db_path = os.path.join(data_dir, 'experiment.db')
    os.environ['ODOR_DB_PATH'] = db_path
else:
    data_dir = os.path.join(_APP_DIR, 'instance')

sys.path.insert(0, resource_path('.'))

from app import app as flask_app, db, init_db
from jinja2 import FileSystemLoader

flask_app.template_folder = resource_path('templates')
flask_app.static_folder = resource_path('static')
flask_app.root_path = resource_path('.')
flask_app.jinja_loader = FileSystemLoader(resource_path('templates'))
flask_app.__dict__.pop('jinja_env', None)
flask_app.instance_path = data_dir

PORT = 5000
WINDOW_W = 1600
WINDOW_H = 900

SPLASH_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body {
        font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif;
        display: flex; align-items: center; justify-content: center;
        height: 100vh; overflow: hidden;
        background: linear-gradient(160deg, #0c4a6e 0%, #0369a1 25%, #0ea5e9 50%, #14b8a6 100%);
    }
    .bg-circle {
        position: absolute; border-radius: 50%;
        background: rgba(255,255,255,0.05);
    }
    .bg-circle.c1 { width: 400px; height: 400px; top: -150px; right: -100px; }
    .bg-circle.c2 { width: 300px; height: 300px; bottom: -80px; left: -80px; }
    .bg-circle.c3 { width: 150px; height: 150px; top: 60%; left: 60%; }
    .splash-container {
        position: relative; z-index: 10;
        display: flex; flex-direction: column;
        align-items: center; text-align: center;
        animation: fadeInUp 0.4s ease-out;
    }
    @keyframes fadeInUp {
        from { opacity: 0; transform: translateY(20px); }
        to   { opacity: 1; transform: translateY(0); }
    }
    .icon-area {
        width: 100px; height: 100px;
        background: rgba(255,255,255,0.15);
        border-radius: 24px;
        display: flex; align-items: center; justify-content: center;
        margin-bottom: 28px;
        backdrop-filter: blur(10px);
        border: 1px solid rgba(255,255,255,0.2);
    }
    .icon-area svg { width: 56px; height: 56px; }
    .title {
        font-size: 28px; font-weight: 700;
        color: #fff; letter-spacing: 2px;
        margin-bottom: 8px;
    }
    .subtitle {
        font-size: 14px; color: rgba(255,255,255,0.7);
        margin-bottom: 36px; letter-spacing: 1px;
    }
    .loader-track {
        width: 260px; height: 4px;
        background: rgba(255,255,255,0.15);
        border-radius: 2px; overflow: hidden;
        margin-bottom: 20px;
    }
    .loader-fill {
        height: 100%; width: 0%;
        background: linear-gradient(90deg, #38bdf8, #22d3ee, #2dd4bf);
        border-radius: 2px;
        animation: loadProgress 1.0s ease-in-out infinite;
    }
    @keyframes loadProgress {
        0%   { width: 0%; }
        40%  { width: 50%; }
        70%  { width: 80%; }
        100% { width: 95%; }
    }
    .status-text {
        font-size: 13px; color: rgba(255,255,255,0.65);
        letter-spacing: 1px;
        transition: all 0.3s;
    }
    .dots { display: inline-block; }
    .dots span {
        display: inline-block; width: 5px; height: 5px;
        background: rgba(255,255,255,0.7); border-radius: 50%;
        margin: 0 2px;
        animation: dotBounce 1.4s infinite ease-in-out both;
    }
    .dots span:nth-child(1) { animation-delay: 0s; }
    .dots span:nth-child(2) { animation-delay: 0.2s; }
    .dots span:nth-child(3) { animation-delay: 0.4s; }
    @keyframes dotBounce {
        0%, 80%, 100% { transform: scale(0.6); opacity: 0.4; }
        40% { transform: scale(1); opacity: 1; }
    }
    .complete-badge {
        display: none;
        width: 48px; height: 48px;
        background: rgba(255,255,255,0.15);
        border-radius: 50%;
        align-items: center; justify-content: center;
        margin-bottom: 20px;
    }
    .complete-badge.show { display: flex; animation: popIn 0.4s ease-out; }
    @keyframes popIn {
        from { transform: scale(0); }
        to   { transform: scale(1); }
    }
    .complete-badge svg { width: 28px; height: 28px; }
    .retry-btn {
        display: none;
        margin-top: 18px;
        padding: 10px 36px;
        background: rgba(255,255,255,0.16);
        border: 1px solid rgba(255,255,255,0.3);
        border-radius: 8px;
        color: #fff;
        font-size: 14px;
        cursor: pointer;
        letter-spacing: 1px;
        transition: background 0.2s;
        font-family: inherit;
    }
    .retry-btn:hover { background: rgba(255,255,255,0.28); }
    .retry-btn:active { background: rgba(255,255,255,0.35); }
    .retry-btn.show { display: inline-block; }
    .lan-info {
        margin-top: 24px; padding: 10px 20px;
        background: rgba(255,255,255,0.1); border-radius: 8px;
        font-size: 12px; color: rgba(255,255,255,0.6);
        letter-spacing: 0.5px;
    }
    .lan-info a {
        color: #22d3ee; text-decoration: none;
    }
    .lan-warning {
        display: none;
        margin-top: 14px; padding: 10px 18px;
        background: rgba(255,180,80,0.15);
        border: 1px solid rgba(255,180,80,0.35);
        border-radius: 8px;
        font-size: 12px; color: rgba(255,220,160,0.85);
        line-height: 1.5; max-width: 360px;
        letter-spacing: 0.5px;
    }
    .copyright {
        position: absolute; bottom: 24px; left: 0; right: 0;
        text-align: center; font-size: 12px;
        color: rgba(255,255,255,0.35); letter-spacing: 0.5px;
    }

</style>
</head>
<body>
<div class="bg-circle c1"></div>
<div class="bg-circle c2"></div>
<div class="bg-circle c3"></div>

<div class="splash-container">
    <div class="icon-area">
        <svg viewBox="0 0 64 64" fill="none">
            <rect x="14" y="8" width="36" height="48" rx="8" fill="rgba(255,255,255,0.3)" stroke="rgba(255,255,255,0.5)" stroke-width="1.5"/>
            <rect x="22" y="16" width="20" height="32" rx="4" fill="rgba(255,255,255,0.15)"/>
            <circle cx="32" cy="32" r="8" fill="rgba(255,255,255,0.5)"/>
            <circle cx="28" cy="28" r="3" fill="rgba(255,255,255,0.8)"/>
            <circle cx="36" cy="36" r="2" fill="rgba(255,255,255,0.8)"/>
        </svg>
    </div>

    <div class="title">三点比较式臭袋法臭气测定实验软件</div>
    <div class="subtitle">HJ 1262-2022 &nbsp;·&nbsp; 环境空气和废气 臭气的测定</div>

    <div class="complete-badge" id="completeBadge">
        <svg viewBox="0 0 24 24" fill="none" stroke="rgba(255,255,255,0.9)" stroke-width="2.5">
            <polyline points="4,12 10,18 20,6"/>
        </svg>
    </div>

    <div class="loader-track" id="loaderTrack">
        <div class="loader-fill" id="loaderFill"></div>
    </div>

    <div class="status-text" id="statusText">
        正在初始化服务
        <span class="dots"><span></span><span></span><span></span></span>
    </div>

    <button class="retry-btn" id="retryBtn" onclick="doRetry()">点击重试</button>
    <div class="lan-info" id="lanInfo" style="display:none;">
        手机访问：<a id="lanUrl" href="#"></a>
    </div>
    <div class="lan-warning" id="lanWarning">
        [!] 局域网连通性自检未通过<br>
        请检查 Windows 防火墙是否放行 5000 端口，<br>
        或路由器是否开启了 AP/客户端隔离
    </div>
    <div class="copyright">环境检测实验员 版权所有</div>
</div>
<script>
    function doRetry() {
        window.location.reload();
    }
</script>
</html>"""

def start_flask():
    import traceback
    try:
        _log.info(f'Flask: 开始启动, host=0.0.0.0, port={PORT}')
        flask_app.run(
            host='0.0.0.0',
            port=PORT,
            debug=False,
            threaded=True,
            use_reloader=False,
        )
    except Exception as e:
        _log.critical(f'Flask: 启动失败 - {e}\n{traceback.format_exc()}')
        raise

def get_lan_ip():
    import socket
    import struct

    def _is_private_ip(ip):
        try:
            packed = socket.inet_aton(ip)
            b = struct.unpack('!B', packed[:1])[0]

            if b == 10:
                return True

            if b == 172:
                b2 = struct.unpack('!B', packed[1:2])[0]
                if 16 <= b2 <= 31:
                    return True

            if b == 192:
                b2 = struct.unpack('!B', packed[1:2])[0]
                if b2 == 168:
                    return True
        except Exception:
            pass
        return False


    candidates = ['8.8.8.8', '1.1.1.1', '114.114.114.114', '10.254.254.254']
    for target in candidates:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1)
            s.connect((target, 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and ip != '127.0.0.1':
                _log.info(f'IP检测(策略1-UDP): {ip}')
                return ip
        except Exception:
            continue
    _log.debug('IP检测: 策略1(UDP connect) 失败，尝试策略2')


    try:
        hostname = socket.gethostname()
        addrs = socket.getaddrinfo(hostname, None, socket.AF_INET)
        for addr in addrs:
            ip = addr[4][0]
            if ip and ip != '127.0.0.1' and not ip.startswith('127.'):
                _log.info(f'IP检测(策略2-getaddrinfo): {ip}')
                return ip
    except Exception as e:
        _log.debug(f'IP检测: 策略2(getaddrinfo) 失败: {e}')


    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.5)
        s.connect(('255.255.255.255', 1))
        ip = s.getsockname()[0]
        s.close()
        if ip and ip != '127.0.0.1' and not ip.startswith('0.'):
            _log.info(f'IP检测(策略3-广播): {ip}')
            return ip
    except Exception as e:
        _log.debug(f'IP检测: 策略3(广播) 失败: {e}')


    try:
        import re as _re_ipcfg
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        result = subprocess.run(
            ['ipconfig'], capture_output=True,
            encoding='gbk', errors='replace', timeout=8,
            startupinfo=startupinfo
        )
        output = result.stdout
        ipv4_pattern = _re_ipcfg.compile(r'IPv4[^\d]*:\s*(\d+\.\d+\.\d+\.\d+)', _re_ipcfg.IGNORECASE)
        matches = ipv4_pattern.findall(output)
        virtual_prefixes = ('192.168.56.', '192.168.220.', '192.168.118.')
        for ip in matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254'):
                if not any(ip.startswith(p) for p in virtual_prefixes):
                    _log.info(f'IP检测(策略4-ipconfig): {ip}')
                    return ip
        for ip in matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254'):
                _log.info(f'IP检测(策略4-ipconfig兜底): {ip}')
                return ip
    except Exception as e:
        _log.debug(f'IP检测: 策略4(ipconfig) 失败: {e}')



    try:
        import re as _re_netsh_ip
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        result = subprocess.run(
            ['netsh', 'interface', 'ip', 'show', 'addresses'],
            capture_output=True,
            encoding='gbk', errors='replace', timeout=10,
            startupinfo=startupinfo
        )
        output = result.stdout

        ip_matches = _re_netsh_ip.findall(
            r'\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b', output
        )
        virtual_prefixes = ('192.168.56.', '192.168.220.', '192.168.118.')
        seen = set()
        for ip in ip_matches:
            if ip in seen:
                continue
            seen.add(ip)
            if ip == '127.0.0.1':
                continue
            if ip.startswith('169.254'):
                continue
            if ip.startswith('0.'):
                continue

            if ip.startswith('255.'):
                continue
            if not any(ip.startswith(p) for p in virtual_prefixes):
                _log.info(f'IP检测(策略5-netsh): {ip}')
                return ip

        for ip in ip_matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254') and not ip.startswith('255.'):
                _log.info(f'IP检测(策略5-netsh兜底): {ip}')
                return ip
    except Exception as e:
        _log.debug(f'IP检测: 策略5(netsh) 失败: {e}')

    _log.warning('IP检测: 所有策略失败，兜底返回 127.0.0.1')
    return '127.0.0.1'
def main():
    import urllib.request
    import urllib.error
    import traceback
    import webview

    _log.info('=' * 60)
    _log.info('主流程启动: Flask线程 + DB线程 + WebView窗口')
    _log.info(f'工作目录: {os.getcwd()}')
    _log.info(f'数据目录: {data_dir}')
    _log.info(f'数据库路径: {os.environ.get("ODOR_DB_PATH", "默认")}')
    _log.info(f'窗口尺寸: {WINDOW_W}x{WINDOW_H}, 最小: 1024x680')

    threading.Thread(target=start_flask, daemon=True).start()
    _log.info('Flask 后台线程已启动')

    def _safe_init_db():
        try:
            time.sleep(0.5)
            with flask_app.app_context():
                _log.info('数据库: 开始初始化...')
                init_db()
                _log.info('数据库: 初始化完成')
        except Exception:
            import traceback
            tb = traceback.format_exc()
            _log.critical(f'数据库: 初始化失败\n{tb}')

    threading.Thread(target=_safe_init_db, daemon=True).start()
    _log.info('数据库初始化线程已启动')

    try:
        window = webview.create_window(
            title='三点比较式臭袋法臭气测定实验软件',
            html=SPLASH_HTML,
            width=WINDOW_W,
            height=WINDOW_H,
            resizable=True,
            maximized=False,
            min_size=(1024, 680),
            confirm_close=False,
            text_select=False,
        )
        _log.info('WebView2 窗口创建成功')
    except Exception as e:
        _log.critical(f'WebView2 窗口创建失败: {e}\n{traceback.format_exc()}')
        import tkinter.messagebox as msgbox
        msgbox.showerror(
            '启动失败',
            f'无法创建桌面窗口:\n{e}\n\n'
            '请确认系统已安装 Microsoft Edge WebView2 运行时:\n'
            '  Win10/Win11 下载 Evergreen 版:\n'
            '  https://go.microsoft.com/fwlink/p/?LinkId=2124703\n\n'
            '  Win7 请下载固定版本 (Fixed Version):\n'
            '  https://developer.microsoft.com/microsoft-edge/webview2/'
        )
        sys.exit(1)

    HEALTH_URL = f'http://127.0.0.1:{PORT}/api/health'
    LOGIN_URL = f'http://127.0.0.1:{PORT}/login'
    poll_done = threading.Event()
    timeout_shown = [False]

    def _safe_eval(js):
        for _ in range(5):
            try:
                window.evaluate_js(js)
                return
            except Exception:
                time.sleep(0.2)

    def poll_health():
        time.sleep(0.3)
        _log.info('健康检查: 开始轮询 Flask 服务...')

        flask_ok = False
        for i in range(60):
            try:
                urllib.request.urlopen(HEALTH_URL, timeout=1)
                flask_ok = True
                _log.info(f'健康检查: Flask 在第 {i+1} 次轮询后就绪')
                break
            except Exception:
                time.sleep(0.2)
        if not flask_ok:
            _log.error('健康检查: Flask 启动超时（60次轮询）')
            _safe_eval("""
                var s = document.getElementById('statusText');
                if(s) s.innerHTML = '启动超时，请点击重试';
                var l = document.getElementById('loaderFill');
                if(l){l.style.animation='none';l.style.width='100%';l.style.background='rgba(255,150,100,0.5)';}
                var b = document.getElementById('retryBtn');
                if(b) b.classList.add('show');
            """)
            timeout_shown[0] = True
            poll_done.set()
            return

        lan_ip = get_lan_ip()
        _log.info(f'健康检查: LAN IP = {lan_ip}')


        lan_ok = True
        if lan_ip != '127.0.0.1':
            try:
                test_url = f'http://{lan_ip}:{PORT}/api/health'
                urllib.request.urlopen(test_url, timeout=2)
                _log.info(f'健康检查: LAN 连通性自检通过 ({lan_ip})')
            except Exception as e:
                _log.warning(f'健康检查: LAN 连通性自检失败 ({lan_ip}): {e}')
                lan_ok = False

        _safe_eval(f"""
            var s = document.getElementById('statusText');
            if(s) s.innerHTML = '正在准备数据库<span class="dots"><span></span><span></span><span></span></span>';
            var li = document.getElementById('lanInfo');
            var lu = document.getElementById('lanUrl');
            if(li && lu) {{
                lu.textContent = 'http://{lan_ip}:{PORT}/login';
                lu.href = 'http://{lan_ip}:{PORT}/login';
                li.style.display = 'block';
            }}
            var lw = document.getElementById('lanWarning');
            if(lw) {{ lw.style.display = '{ "block" if not lan_ok else "none" }'; }}
        """)

        _log.info('健康检查: 开始等待数据库就绪...')
        for i in range(180):
            try:
                resp = urllib.request.urlopen(HEALTH_URL, timeout=1)
                import json as _j
                data = _j.loads(resp.read().decode())
                if data.get('db_ready'):
                    _log.info(f'健康检查: 数据库在第 {i+1} 次轮询后就绪，即将跳转登录页')
                    _safe_eval("""
                        var l = document.getElementById('loaderFill');
                        if(l){l.style.animation='none';l.style.width='100%';l.style.background='linear-gradient(90deg, #22d3ee, #2dd4bf)';}
                        var s = document.getElementById('statusText');
                        if(s) s.innerHTML = '加载完成，正在进入系统...';
                        var b = document.getElementById('completeBadge');
                        if(b) b.classList.add('show');
                        var r = document.getElementById('retryBtn');
                        if(r) r.classList.remove('show');
                        setTimeout(function(){ window.location.href = '""" + LOGIN_URL + """'; }, 200);
                    """)
                    poll_done.set()
                    return
            except Exception:
                pass
            time.sleep(0.5)

        _log.error('健康检查: 数据库就绪超时（180次轮询）')
        _safe_eval("""
            var s = document.getElementById('statusText');
            if(s) s.innerHTML = '启动超时，请点击重试';
            var l = document.getElementById('loaderFill');
            if(l){l.style.animation='none';l.style.width='100%';l.style.background='rgba(255,150,100,0.5)';}
            var b = document.getElementById('retryBtn');
            if(b) b.classList.add('show');
        """)
        timeout_shown[0] = True
        poll_done.set()

    threading.Thread(target=poll_health, daemon=True).start()
    _log.info('健康检查线程已启动，即将进入 WebView 事件循环')


    webview.start(private_mode=True, gui='edgechromium')
    _log.info('WebView 事件循环结束，准备退出')
    os._exit(0)

if __name__ == '__main__':
    main()
