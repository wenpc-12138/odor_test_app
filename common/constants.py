# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

SUB_ROUND_LABELS = {1: '第一次', 2: '第二次', 3: '第三次', 4: '第四次', 5: '第五次'}

THRESHOLD_DILUTION_SEQUENCE = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]          

def get_sub_round_label(n):
    return SUB_ROUND_LABELS.get(n, f'第{n}次')
