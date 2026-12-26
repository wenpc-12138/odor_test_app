# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

from .auth import bp as auth_bp
from .admin import bp as admin_bp
from .operator import bp as operator_bp
from .experiment import bp as experiment_bp
from .mobile import bp as mobile_bp
from .personnel import bp as personnel_bp
from .cert import bp as cert_bp
from .sniff_test import bp as sniff_test_bp
from .threshold import bp as threshold_bp
from .network import bp as network_bp
from .verification import bp as verification_bp
from .review_archive import bp as review_archive_bp
from .audit import bp as audit_bp

BLUEPRINTS = (auth_bp, admin_bp, operator_bp, experiment_bp, mobile_bp,
              personnel_bp, cert_bp, sniff_test_bp, threshold_bp,
              network_bp, verification_bp, review_archive_bp, audit_bp)


def register_blueprints(app):
    for bp in BLUEPRINTS:
        app.register_blueprint(bp)
