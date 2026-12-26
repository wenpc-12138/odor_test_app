# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import app
app.run(host='0.0.0.0', port=5000, threaded=True)
