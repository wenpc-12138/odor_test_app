# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import os
import sys
import time
import logging
import logging.handlers
import traceback
import threading

_log_initialized = False
_log_dir = None
_root_logger = None
_shutdown_flag = threading.Event()


_LOG_FORMAT = logging.Formatter(
    fmt='[%(asctime)s] [%(levelname)-5s] [%(name)s:%(lineno)d] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)


def setup_logging(data_dir=None):
    global _log_initialized, _log_dir, _root_logger

    if _log_initialized:
        return

    if data_dir is None:
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')

    os.makedirs(data_dir, exist_ok=True)
    _log_dir = data_dir


    _root_logger = logging.getLogger('odor')
    _root_logger.setLevel(logging.DEBUG)
    _root_logger.handlers.clear()


    log_path = os.path.join(data_dir, 'app.log')
    file_handler = logging.handlers.RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,       
        backupCount=5,
        encoding='utf-8',
        delay=False,
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(_LOG_FORMAT)
    _root_logger.addHandler(file_handler)


    if not getattr(sys, 'frozen', False):
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(_LOG_FORMAT)
        _root_logger.addHandler(console_handler)


    _original_excepthook = sys.excepthook

    def _global_excepthook(exc_type, exc_value, exc_tb):
        if _shutdown_flag.is_set():
            return
        try:
            tb_str = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
            _root_logger.critical(f'[未捕获异常] 系统将退出\n{tb_str}')
        except Exception:
            pass
        if _original_excepthook and _original_excepthook is not sys.__excepthook__:
            _original_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _global_excepthook


    _original_thread_excepthook = getattr(threading, 'excepthook', None)

    def _thread_excepthook(args):
        if _shutdown_flag.is_set():
            return
        try:
            exc_type = args.exc_type
            exc_value = args.exc_value
            exc_tb = args.exc_traceback
            tb_str = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
            _root_logger.critical(f'[线程异常] 线程: {args.thread.name}\n{tb_str}')
        except Exception:
            pass
        if _original_thread_excepthook:
            _original_thread_excepthook(args)

    threading.excepthook = _thread_excepthook

    _log_initialized = True
    _root_logger.info('=' * 60)
    _root_logger.info('三点比较式臭袋法臭气测定实验软件 - 启动')
    _root_logger.info(f'日志路径: {log_path}')
    _root_logger.info(f'Python版本: {sys.version}')
    _root_logger.info(f'工作目录: {os.getcwd()}')
    _root_logger.info(f'是否为打包版: {getattr(sys, "frozen", False)}')
    _root_logger.info('=' * 60)

    return _root_logger


def get_logger(name):
    if not _log_initialized:
        setup_logging()
    return logging.getLogger(f'odor.{name}')


def log_shutdown():
    global _shutdown_flag
    _shutdown_flag.set()

    if _root_logger:
        try:
            _root_logger.info('=' * 60)
            _root_logger.info('应用正常关闭')
            _root_logger.info('=' * 60)
        except Exception:
            pass


    logging.shutdown()


def get_log_dir():
    return _log_dir
