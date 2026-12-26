# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import os
import re
import socket
import subprocess
import json
import threading


try:
    from logger_config import get_logger
    _net_log = get_logger('network')
except Exception:
    import logging as _fallback_logging
    _net_log = _fallback_logging.getLogger('network')
    _net_log.setLevel(_fallback_logging.DEBUG)


DEFAULT_SSID = "OdorTest-AP"
DEFAULT_PASSWORD = "odor123456"


CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'network_config.json')


def _load_config():
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_config(config):
    try:
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_current_mode():
    config = _load_config()
    return config.get('mode', 'lan')


def set_current_mode(mode):
    config = _load_config()
    config['mode'] = mode
    _save_config(config)




def get_local_ips():
    ips = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip != '127.0.0.1' and not ip.startswith('169.254'):
                ips.append(ip)
    except Exception:
        pass
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
            s.close()
            if ip != '127.0.0.1':
                ips.append(ip)
        except Exception:
            pass
    return list(dict.fromkeys(ips))


def _get_ip_via_ipconfig():
    try:
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        result = subprocess.run(
            ['ipconfig'], capture_output=True,
            encoding='gbk', errors='replace', timeout=8,
            startupinfo=startupinfo
        )
        output = result.stdout



        ipv4_pattern = re.compile(r'IPv4[^\d]*:\s*(\d+\.\d+\.\d+\.\d+)', re.IGNORECASE)
        matches = ipv4_pattern.findall(output)
        _net_log.debug(f'IP检测(ipconfig): 找到 {len(matches)} 个IPv4地址: {matches}')

        virtual_prefixes = ('192.168.56.', '192.168.220.', '192.168.118.')
        for ip in matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254'):
                if not any(ip.startswith(p) for p in virtual_prefixes):
                    _net_log.info(f'IP检测(ipconfig): 选中 {ip}')
                    return ip

        for ip in matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254'):
                _net_log.info(f'IP检测(ipconfig兜底): 选中 {ip}')
                return ip
    except Exception as e:
        _net_log.debug(f'IP检测(ipconfig): 异常 - {e}')
    return None


def _get_ip_via_netsh():
    try:
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        result = subprocess.run(
            ['netsh', 'interface', 'ip', 'show', 'addresses'],
            capture_output=True,
            encoding='gbk', errors='replace', timeout=10,
            startupinfo=startupinfo
        )
        output = result.stdout

        ip_matches = re.findall(r'\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b', output)
        _net_log.debug(f'IP检测(netsh): 找到 {len(ip_matches)} 个IP地址')
        virtual_prefixes = ('192.168.56.', '192.168.220.', '192.168.118.')
        seen = set()
        for ip in ip_matches:
            if ip in seen:
                continue
            seen.add(ip)
            if ip == '127.0.0.1':
                continue
            if ip.startswith('169.254') or ip.startswith('255.') or ip.startswith('0.'):
                continue
            if not any(ip.startswith(p) for p in virtual_prefixes):
                _net_log.info(f'IP检测(netsh): 选中 {ip}')
                return ip
        for ip in ip_matches:
            if ip != '127.0.0.1' and not ip.startswith('169.254') and not ip.startswith('255.'):
                _net_log.info(f'IP检测(netsh兜底): 选中 {ip}')
                return ip
    except Exception as e:
        _net_log.debug(f'IP检测(netsh): 异常 - {e}')
    return None


def get_primary_ip():

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        if ip != '127.0.0.1' and not ip.startswith('169.254'):
            _net_log.info(f'获取主IP(方法1-UDP): {ip}')
            return ip
    except Exception as e:
        _net_log.debug(f'获取主IP: 方法1(UDP) 失败: {e}')


    ips = get_local_ips()

    virtual_prefixes = ('192.168.56.', '192.168.220.', '192.168.118.')
    for ip in ips:
        if not any(ip.startswith(p) for p in virtual_prefixes):
            _net_log.info(f'获取主IP(方法2-get_local_ips): {ip}')
            return ip
    if ips:
        _net_log.info(f'获取主IP(方法2-兜底): {ips[0]}')
        return ips[0]


    ipconfig_ip = _get_ip_via_ipconfig()
    if ipconfig_ip:
        _net_log.info(f'获取主IP(方法3-ipconfig): {ipconfig_ip}')
        return ipconfig_ip


    netsh_ip = _get_ip_via_netsh()
    if netsh_ip:
        _net_log.info(f'获取主IP(方法4-netsh): {netsh_ip}')
        return netsh_ip

    _net_log.warning('获取主IP: 所有方法失败，兜底返回 127.0.0.1')
    return '127.0.0.1'




def _run_netsh(args):
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0           

        result = subprocess.run(
            ['netsh'] + args,
            capture_output=True,
            encoding='gbk', errors='replace',
            startupinfo=startupinfo,
            timeout=15
        )
        if result.returncode != 0:
            _net_log.debug(f'netsh 命令失败: netsh {" ".join(args)} -> {result.stderr.strip()[:200]}')
        return result.returncode == 0, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        _net_log.warning(f'netsh 命令超时: netsh {" ".join(args)}')
        return False, '', '命令执行超时'
    except Exception as e:
        _net_log.warning(f'netsh 命令异常: netsh {" ".join(args)} -> {e}')
        return False, '', str(e)


def get_hotspot_status():
    if os.name != 'nt':
        return {
            'available': False,
            'active': False,
            'ssid': '',
            'password': '',
            'max_clients': 0,
            'connected_clients': 0,
            'ip': '',
            'message': '热点功能仅支持Windows系统'
        }

    success, stdout, stderr = _run_netsh(['wlan', 'show', 'hostednetwork'])

    if not success:
        return {
            'available': False,
            'active': False,
            'ssid': '',
            'password': '',
            'max_clients': 0,
            'connected_clients': 0,
            'ip': '',
            'message': '无法获取热点状态，请检查无线网卡驱动'
        }

    status = {
        'available': False,
        'active': False,
        'ssid': '',
        'password': '',
        'max_clients': 0,
        'connected_clients': 0,
        'ip': '',
        'message': ''
    }


    if not stdout:
        return status


    settings_match = re.search(r'设置\s*:?\s*(已启用|未启用|是|否)', stdout, re.IGNORECASE)
    if not settings_match:
        settings_match = re.search(r'Mode\s*:\s*(Allowed|Not allowed)', stdout, re.IGNORECASE)
        if settings_match:
            status['available'] = 'allowed' in settings_match.group(1).lower()
    else:
        status['available'] = '已启用' in settings_match.group(1) or '是' in settings_match.group(1)


    state_match = re.search(r'状态\s*:?\s*(已启动|未启动|Started|Not started)', stdout, re.IGNORECASE)
    if state_match:
        status['active'] = '已启动' in state_match.group(1) or 'started' in state_match.group(1).lower()


    ssid_match = re.search(r'SSID\s*:\s*["\']?([^"\'\r\n]+)', stdout)
    if ssid_match:
        status['ssid'] = ssid_match.group(1).strip()



    clients_match = re.search(r'允许的最大客户端数\s*:\s*(\d+)', stdout)
    if clients_match:
        status['max_clients'] = int(clients_match.group(1))


    auth_match = re.search(r'(?:已通过身份验证的客户端数|Number of peers)\s*:\s*(\d+)', stdout)
    if auth_match:
        status['connected_clients'] = int(auth_match.group(1))


    if status['active']:

        all_ips = get_local_ips()
        hotspot_ips = [ip for ip in all_ips if ip.startswith('192.168.137.')]
        if hotspot_ips:
            status['ip'] = hotspot_ips[0]
        elif all_ips:
            status['ip'] = all_ips[0]


    if not status['available']:
        status['message'] = '热点功能未启用，请先进行配置'
    elif status['active']:
        status['message'] = f'热点已启动 - {status["ssid"]}'
    else:
        status['message'] = '热点已配置但未启动'

    return status


def configure_hotspot(ssid=None, password=None):
    if os.name != 'nt':
        return False, '热点功能仅支持Windows系统'

    ssid = ssid or DEFAULT_SSID
    password = password or DEFAULT_PASSWORD


    if len(password) < 8:
        _net_log.warning(f'热点配置: 密码长度不足 ({len(password)})')
        return False, '热点密码至少需要8位字符'

    _net_log.info(f'热点配置: SSID={ssid}')
    success, stdout, stderr = _run_netsh([
        'wlan', 'set', 'hostednetwork',
        'mode=allow',
        f'ssid={ssid}',
        f'key={password}'
    ])

    if success:

        config = _load_config()
        config['hotspot_ssid'] = ssid
        config['hotspot_password'] = password
        _save_config(config)
        _net_log.info(f'热点配置: 成功 - {ssid}')
        return True, f'热点 "{ssid}" 配置成功'
    else:
        _net_log.error(f'热点配置: 失败 - {stderr or stdout}')
        return False, f'配置失败: {stderr or stdout}'


def start_hotspot():
    if os.name != 'nt':
        return False, '热点功能仅支持Windows系统'

    _net_log.info('热点: 尝试启动...')


    status = get_hotspot_status()
    if not status['available']:

        config = _load_config()
        ssid = config.get('hotspot_ssid', DEFAULT_SSID)
        password = config.get('hotspot_password', DEFAULT_PASSWORD)
        _net_log.info(f'热点: 未配置，自动配置 SSID={ssid}')
        ok, msg = configure_hotspot(ssid, password)
        if not ok:
            return False, msg

    success, stdout, stderr = _run_netsh(['wlan', 'start', 'hostednetwork'])

    if success:
        _net_log.info('热点: 启动成功')
        return True, '热点启动成功，手机可搜索WiFi连接'
    else:

        if '已启动' in stdout or 'already' in stdout.lower():
            _net_log.info('热点: 已在运行中')
            return True, '热点已在运行中'
        error_msg = stderr or stdout
        _net_log.error(f'热点: 启动失败 - {error_msg}')
        if '无法启动' in error_msg or 'failed' in error_msg.lower():
            return False, f'热点启动失败，请确认无线网卡支持承载网络功能。\n可尝试以管理员身份运行程序。'
        return False, f'启动失败: {error_msg}'


def stop_hotspot():
    if os.name != 'nt':
        return False, '热点功能仅支持Windows系统'

    _net_log.info('热点: 尝试停止...')
    success, stdout, stderr = _run_netsh(['wlan', 'stop', 'hostednetwork'])

    if success:
        _net_log.info('热点: 已停止')
        return True, '热点已停止'
    else:
        if '未启动' in stdout or 'not started' in stdout.lower():
            _net_log.info('热点: 未在运行')
            return True, '热点未在运行'
        _net_log.error(f'热点: 停止失败 - {stderr or stdout}')
        return False, f'停止失败: {stderr or stdout}'


def check_hardware_support():
    if os.name != 'nt':
        return False, '仅支持Windows'

    success, stdout, stderr = _run_netsh(['wlan', 'show', 'drivers'])

    if not success:
        _net_log.warning('硬件检测: 无法获取无线网卡信息')
        return False, '无法获取无线网卡信息'

    if '支持的承载网络' in stdout or 'Hosted network supported' in stdout:

        match = re.search(r'支持的承载网络\s*:\s*(是|否)', stdout)
        if not match:
            match = re.search(r'Hosted network supported\s*:\s*(Yes|No)', stdout, re.IGNORECASE)
        if match:
            supported = match.group(1)
            if supported in ('是', 'Yes'):
                _net_log.info('硬件检测: 无线网卡支持承载网络')
                return True, '无线网卡支持承载网络'
            else:
                _net_log.warning('硬件检测: 无线网卡不支持承载网络')
                return False, '无线网卡不支持承载网络功能'
        _net_log.info('硬件检测: 可能支持承载网络')
        return True, '无线网卡可能支持承载网络'

    _net_log.warning('硬件检测: 未检测到支持的无线网卡')
    return False, '未检测到支持的无线网卡'


def get_network_summary():
    mode = get_current_mode()
    hotspot_status = get_hotspot_status()
    primary_ip = get_primary_ip()
    all_ips = get_local_ips()

    hardware_support, hw_msg = check_hardware_support()

    summary = {
        'mode': mode,                 
        'lan_ip': primary_ip,
        'all_ips': all_ips,
        'port': 5000,
        'hotspot': {
            'available': hotspot_status.get('available', False),
            'active': hotspot_status.get('active', False),
            'ssid': hotspot_status.get('ssid', ''),
            'ip': hotspot_status.get('ip', ''),
            'connected_clients': hotspot_status.get('connected_clients', 0),
            'message': hotspot_status.get('message', ''),
        },
        'hardware_support': hardware_support,
        'hardware_message': hw_msg,
        'platform': os.name,
    }

    _net_log.info(
        f'网络摘要: mode={mode}, lan_ip={primary_ip}, '
        f'all_ips={all_ips}, hotspot_active={hotspot_status["active"]}, '
        f'hw_support={hardware_support}'
    )
    return summary
