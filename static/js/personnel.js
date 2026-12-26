/* Copyright (c) 2026 qiumaimai
   Licensed under the MIT License. See the LICENSE file. */
/**
 * 嗅辨资料库 - HJ 1262 附录B 嗅辨员管理
 * Panel: 新嗅辨资料登记 | 嗅辨员选取实验
 */

const ODORANTS_MAP = {
    'methyl_cyclopentanone': '甲基环戊酮',
    'beta_phenylethanol': 'β-苯乙醇',
    'gamma_undecalactone': 'γ-十一烷酸内酯',
    'beta_methylindole': 'β-甲基吲哚',
    'isovaleric_acid': '异戊酸'
};

let currentSnifferId = null;

// ==================== 子面板切换 ====================
function switchPanel(panelName, saveHash) {
    // 保存当前面板到 location.hash，以便刷新后恢复
    if (saveHash !== false) {
        location.hash = 'panel-' + panelName;
    }

    document.querySelectorAll('.sub-panel').forEach(p => p.style.display = 'none');
    document.querySelectorAll('.sub-tab').forEach(t => t.classList.remove('active'));

    const panel = document.getElementById('panel-' + panelName);
    if (panel) panel.style.display = 'block';
    const tab = document.querySelector('.sub-tab[data-panel="' + panelName + '"]');
    if (tab) tab.classList.add('active');

    if (panelName === 'register') initRegisterPanel();
    else stopWaitAnswerPolling();  // 切换到其他面板时停止Panel2轮询
    stopSelectWaitPolling();  // 停止Panel4轮询
    if (panelName === 'select') loadSelectPanel();
}

// ==================== Panel 1: HJ 1262 附录B.3 嗅辨阈值测定（逐步配置模式） ====================

const DILUTION_SEQ = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000];
let regSnifferId = null;
let regCurrentExpId = null;
let regSnifferList = [];
let regConfigState = null;  // 当前实验的详细配置状态
let regWaitAnswerTimer = null;  // 等待嗅辨员作答时的自动轮询定时器

// 格式化稀释倍数显示
function fmtDilution(d) {
    if (d >= 10000) return (d / 10000).toFixed(0) + '万';
    if (d >= 1000) return (d / 1000).toFixed(0) + '千';
    return d.toString();
}

// ========== 初始化 ==========
function initRegisterPanel() {
    loadCertifiedSnifferList();
}

// ========== 上方：加载嗅辨员列表（按钮风格，含颜色区分）==========
async function loadCertifiedSnifferList() {
    const grid = document.getElementById('register-sniffer-grid');
    const legend = document.getElementById('register-sniffer-legend');
    if (!grid) return;
    grid.innerHTML = '<span style="padding:12px;color:var(--gray-400);font-size:13px;">加载中...</span>';
    try {
        const resp = await fetch('/api/threshold/certified_sniffers');
        const data = await resp.json();
        if (!data.success) {
            grid.innerHTML = '<span style="padding:12px;color:var(--red-600);font-size:13px;">加载失败</span>';
            return;
        }
        regSnifferList = data.data;
        if (regSnifferList.length === 0) {
            grid.innerHTML = '<span style="padding:12px;color:var(--gray-400);font-size:13px;">暂无嗅辨员</span>';
            if (legend) legend.style.display = 'none';
            return;
        }

        // 颜色映射
        const colorMap = {
            'no_cert':       { bg: '#e5e7eb', border: '#d1d5db', text: '#6b7280' },
            'need_initial':  { bg: '#fee2e2', border: '#fca5a5', text: '#991b1b' },
            'need_monthly':  { bg: '#fef9c3', border: '#fde047', text: '#854d0e' },
            'all_done':      { bg: '#dcfce7', border: '#86efac', text: '#166534' }
        };

        let html = '';
        regSnifferList.forEach(s => {
            const name = s.display_name || '未知';
            const id = s.sniffer_id;
            const isSelected = (regSnifferId === id);
            const status = s.registration_status || 'no_cert';
            const colors = colorMap[status] || colorMap['no_cert'];
            const activeStyle = isSelected ? ' border:2px solid #7c3aed !important; box-shadow: 0 0 0 2px rgba(124,58,237,0.3);' : '';
            html += `<span class="reg-sniffer-btn${isSelected ? ' active' : ''}" data-sid="${id}" data-reg-status="${status}"
                onclick="toggleRegisterSniffer(this, ${id})"
                style="background:${colors.bg};border-color:${colors.border};color:${colors.text};${activeStyle}">${name}</span>`;
        });
        grid.innerHTML = html;
        
        // 显示图例
        if (legend) legend.style.display = 'flex';
    } catch(e) {
        grid.innerHTML = '<span style="padding:12px;color:var(--red-600);font-size:13px;">网络错误</span>';
        console.error('加载嗅辨员列表失败:', e);
    }
}

// ========== 点击按钮选择嗅辨员（单选）==========
async function toggleRegisterSniffer(btnEl, sid) {
    // 取消所有选中
    document.querySelectorAll('#register-sniffer-grid .reg-sniffer-btn').forEach(el => el.classList.remove('active'));

    // 如果点击已选中的 → 取消选择
    if (regSnifferId === sid) {
        regSnifferId = null;
        document.getElementById('register-config-area').style.display = 'none';
        document.getElementById('register-experiment-history').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        return;
    }

    // 选中新嗅辨员
    btnEl.classList.add('active');
    regSnifferId = sid;
    await loadSnifferDetail(sid);
}

// ========== 全局状态变量 ==========
let regMode = 'init';  // 'init' 初始登记 或 'maintain' 日常管理
let regMaintainThisMonth = 0;

// ========== 加载嗅辨员详细信息 ==========
async function loadSnifferDetail(sid) {
    // 加载嗅辨员进度（仅获取状态数据，不渲染摘要UI）
    try {
        const resp = await fetch('/api/threshold/status/' + sid);
        const data = await resp.json();
        if (data.success) {
            const st = data.data;
            document.getElementById('register-current-month').textContent = st.current_month || '--';
            regMode = st.mode || 'init';
            regMaintainThisMonth = st.maintain_this_month || 0;
        }
    } catch(e) { console.error(e); }

    // 加载全部历史记录
    loadSnifferHistory(sid);

    // 检查是否有进行中的实验，有则加载配置状态
    await loadExistingExperiment();
}

// 渲染嗅辨员状态摘要（33网格 + 进度条）
function renderSnifferInfo(status) {
    const infoDiv = document.getElementById('register-sniffer-info');
    const grid = status.grid || {};
    const completed = status.month_completed || 0;
    const pct = Math.round(completed / 9 * 100);

    let gridHtml = '<div style="display:flex;gap:24px;flex-wrap:wrap;">';
    for (let d = 1; d <= 3; d++) {
        gridHtml += `<div><div style="font-size:11px;font-weight:600;color:var(--gray-500);margin-bottom:4px;">第${d}天</div><div style="display:flex;gap:6px;">`;
        for (let e = 1; e <= 3; e++) {
            const key = 'd' + d + '_e' + e;
            const st = grid[key];
            let cls = 'background:#e8e8e8;color:#aaa;';
            let txt = e;
            if (st === 'completed') { cls = 'background:#DFF6DD;color:#10893E;font-weight:600;'; txt = ''; }
            else if (st === 'in_progress' || st === 'pending_push' || st === 'pending_config') { cls = 'background:#fff3cd;color:#856404;font-weight:600;'; txt = '●'; }
            gridHtml += `<span style="display:inline-flex;width:28px;height:28px;border-radius:6px;align-items:center;justify-content:center;font-size:12px;${cls}">${txt}</span>`;
        }
        gridHtml += '</div></div>';
    }
    gridHtml += `<div style="display:flex;align-items:center;gap:12px;margin-left:auto;">
        <div style="text-align:center;">
            <div style="font-size:24px;font-weight:700;color:${pct>=100?'#10893E':'#7c3aed'};">${completed}/9</div>
            <div style="font-size:11px;color:var(--gray-400);">当月完成</div>
        </div>
        ${status.month_all_done ? '<span style="background:#DFF6DD;color:#10893E;padding:4px 12px;border-radius:12px;font-size:12px;font-weight:600;">本月已完成</span>' :
        status.has_in_progress ? '<span style="background:#fff3cd;color:#856404;padding:4px 12px;border-radius:12px;font-size:12px;font-weight:600;">有进行中实验</span>' : ''}
    </div>`;
    gridHtml += '</div>';

    infoDiv.innerHTML = gridHtml;
}

// ========== 加载进行中的实验状态 ==========
async function loadExistingExperiment() {
    const configArea = document.getElementById('register-config-area');
    if (!regSnifferId) return;

    try {
        // 先获取嗅辨员进度，查找进行中的实验
        const resp = await fetch('/api/threshold/status/' + regSnifferId);
        const data = await resp.json();
        if (!data.success) return;
        const st = data.data;
        regMode = st.mode || 'init';
        regMaintainThisMonth = st.maintain_this_month || 0;
        if (st.has_in_progress && st.current_exp) {
            regCurrentExpId = st.current_exp.id;
            await refreshConfigStatus();
        } else {
            regCurrentExpId = null;
            regConfigState = null;
            configArea.style.display = 'block';
            showStartExpUI(st);
        }
    } catch(e) { console.error(e); }
}

// ========== 显示"开始新实验"UI ==========
function showStartExpUI(status) {
    stopWaitAnswerPolling();
    document.getElementById('register-config-status').innerHTML = '';
    document.getElementById('register-configure-dilution-area').style.display = 'none';
    document.getElementById('register-waiting-answer-area').style.display = 'none';
    document.getElementById('register-exp-result-area').style.display = 'none';
    document.getElementById('register-dilution-progress').style.display = 'none';
    document.getElementById('reg-config-error').textContent = '';

    if (regMode === 'maintain') {
        // 日常管理模式
        document.getElementById('register-start-exp-area').style.display = 'none';
        if (regMaintainThisMonth >= 3) {
            // 已有3次完成，只显示"再次日常管理"区域（隐藏常规选择区域）
            document.getElementById('register-start-maintain-area').style.display = 'none';
            document.getElementById('register-maintain-all-done-area').style.display = 'block';
        } else {
            document.getElementById('register-start-maintain-area').style.display = 'block';
            document.getElementById('register-maintain-all-done-area').style.display = 'none';
            document.getElementById('reg-maintain-done').textContent = regMaintainThisMonth;
            document.getElementById('register-maintain-expnum').value = status.next_maintain_seq || regMaintainThisMonth + 1;
        }
    } else {
        // 初始登记模式
        document.getElementById('register-start-exp-area').style.display = 'block';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-maintain-all-done-area').style.display = 'none';
        if (status) {
            document.getElementById('register-start-day').value = status.next_day || 1;
            document.getElementById('register-start-expnum').value = status.next_experiment || 1;
        }
    }
}

// ========== 开始新实验（初始登记） ==========
async function startNewExperiment() {
    // 检查上岗证授权状态
    const currentSniffer = regSnifferList.find(s => s.sniffer_id === regSnifferId);
    if (currentSniffer && currentSniffer.registration_status === 'no_cert') {
        const confirmed = await showConfirm(
            '请完成未进行上岗证授权。',
            '未完成上岗证授权'
        );
        if (confirmed) {
            // 跳转到上岗证管理页面的新建考核
            const basePath = window.location.pathname.startsWith('/admin/') ? '/admin' : '/pc';
            window.location.href = basePath + '/certification';
        }
        return;
    }

    const day = parseInt(document.getElementById('register-start-day').value);
    const expNum = parseInt(document.getElementById('register-start-expnum').value);


    try {
        const resp = await fetch('/api/threshold/create_step', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sniffer_id: regSnifferId,
                day_number: day,
                experiment_number: expNum,
                experiment_type: 'init'
            })
        });
        const data = await resp.json();
        if (data.success) {
            regCurrentExpId = data.experiment_id;
            showToast('实验框架已创建，请配置首个稀释梯度', 'success');
            loadSnifferDetail(regSnifferId); // 刷新全部
        } else {
            showToast('失败: ' + (data.error || '创建失败'), 'error');
        }
    } catch(e) { showToast('网络错误: ' + e.message, 'error'); }
}

// ========== 进入下一轮测试（配气端结果显示后用） ==========
function goToNextRound(expType, day, expNum) {
    // 隐藏结果区和其他区域，显示开始实验区
    document.getElementById('register-exp-result-area').style.display = 'none';
    document.getElementById('register-dilution-progress').style.display = 'none';
    document.getElementById('register-config-status').innerHTML = '';
    document.getElementById('register-configure-dilution-area').style.display = 'none';
    document.getElementById('register-waiting-answer-area').style.display = 'none';
    document.getElementById('register-maintain-all-done-area').style.display = 'none';

    if (expType === 'init') {
        document.getElementById('register-start-exp-area').style.display = 'block';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-start-day').value = day;
        document.getElementById('register-start-expnum').value = expNum;
    } else if (expType === 'maintain') {
        document.getElementById('register-start-exp-area').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'block';
        document.getElementById('register-maintain-expnum').value = expNum;
    }
    // 滚动到配置区域
    document.getElementById('register-config-area').scrollIntoView({ behavior: 'smooth' });
}

// ========== 开始新实验（日常管理） ==========
async function startMaintainExperiment() {
    // 检查上岗证授权状态
    const currentSniffer = regSnifferList.find(s => s.sniffer_id === regSnifferId);
    if (currentSniffer && currentSniffer.registration_status === 'no_cert') {
        const confirmed = await showConfirm(
            '请完成未进行上岗证授权。',
            ' 未完成上岗证授权'
        );
        if (confirmed) {
            const basePath = window.location.pathname.startsWith('/admin/') ? '/admin' : '/pc';
            window.location.href = basePath + '/certification';
        }
        return;
    }

    const expNum = parseInt(document.getElementById('register-maintain-expnum').value);

    try {
        const resp = await fetch('/api/threshold/create_step', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sniffer_id: regSnifferId,
                day_number: 0,
                experiment_number: expNum,
                experiment_type: 'maintain'
            })
        });
        const data = await resp.json();
        if (data.success) {
            regCurrentExpId = data.experiment_id;
            showToast('日常管理实验框架已创建，请配置首个稀释梯度', 'success');
            loadSnifferDetail(regSnifferId);
        } else {
            showToast(' ' + (data.error || '创建失败'), 'error');
        }
    } catch(e) { showToast('网络错误: ' + e.message, 'error'); }
}

// ========== 确认弹窗：再次日常管理（开启新一轮3次循环） ==========
function confirmAdditionalMaintain() {
    document.getElementById('confirm-additional-maintain-dialog').style.display = 'flex';
}

function closeAdditionalMaintainDialog() {
    document.getElementById('confirm-additional-maintain-dialog').style.display = 'none';
}

// ========== 退出日常管理：生成"退出实验"按钮 HTML ==========
function renderVoidMaintainBtn() {
    return `<div style="margin-top:12px;padding-top:10px;border-top:1px dashed var(--gray-300);text-align:right;">
        <button class="btn btn-sm" onclick="confirmVoidMaintain()"
            style="background:none;border:1px solid #dc3545;color:#dc3545;padding:4px 16px;font-size:12px;border-radius:6px;cursor:pointer;">
            退出实验
        </button>
    </div>`;
}

// ========== 确认弹窗：退出日常管理 ==========
function confirmVoidMaintain() {
    // 动态创建确认弹窗
    const existing = document.getElementById('confirm-void-maintain-dialog');
    if (existing) existing.remove();

    const dialog = document.createElement('div');
    dialog.id = 'confirm-void-maintain-dialog';
    dialog.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.4);z-index:9999;display:flex;align-items:center;justify-content:center;';
    dialog.innerHTML = `<div style="background:#fff;border-radius:12px;padding:24px 32px;max-width:420px;width:90%;box-shadow:0 8px 32px rgba(0,0,0,0.2);text-align:center;">
        <div style="font-size:16px;font-weight:600;color:#333;margin-bottom:8px;">确认退出日常管理实验？</div>
        <div style="font-size:13px;color:#666;margin-bottom:8px;">该嗅辨员<strong>当前轮次</strong>已完成的维护实验将被标记为 <strong style="color:#dc3545;">已废止</strong></div>
        <div style="font-size:13px;color:#666;margin-bottom:8px;">当前轮次进行中的实验将被 <strong style="color:#dc3545;">直接删除</strong></div>
        <div style="font-size:12px;color:#999;margin-bottom:20px;">（不会影响其他轮次及以往月份的实验数据）</div>
        <div style="display:flex;gap:12px;justify-content:center;">
            <button id="btn-cancel-void" style="padding:8px 24px;border:1px solid #ccc;border-radius:6px;background:#fff;color:#666;font-size:14px;cursor:pointer;">取消</button>
            <button id="btn-confirm-void" style="padding:8px 24px;border:none;border-radius:6px;background:#dc3545;color:#fff;font-size:14px;font-weight:600;cursor:pointer;">确认退出</button>
        </div>
    </div>`;

    document.body.appendChild(dialog);

    document.getElementById('btn-cancel-void').onclick = () => dialog.remove();
    document.getElementById('btn-confirm-void').onclick = () => {
        dialog.remove();
        executeVoidMaintain();
    };
    // 点击遮罩关闭
    dialog.onclick = (e) => { if (e.target === dialog) dialog.remove(); };
}

// ========== 执行退出日常管理 ==========
async function executeVoidMaintain() {
    if (!regSnifferId) return;
    try {
        const resp = await fetch('/api/threshold/void_maintain', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sniffer_id: regSnifferId })
        });
        const data = await resp.json();
        if (data.success) {
            regCurrentExpId = null;
            regConfigState = null;
            stopWaitAnswerPolling();
            showToast((data.message || '已退出日常管理'), 'success');
            loadSnifferDetail(regSnifferId);
        } else {
            showToast('失败: ' + (data.error || '操作失败'), 'error');
        }
    } catch(e) { showToast('网络错误: ' + e.message, 'error'); }
}

// ========== 执行新一轮日常管理（开启新的第1-3次循环，不覆盖当月已完成数据） ==========
async function startAdditionalMaintain() {
    closeAdditionalMaintainDialog();

    // 检查上岗证授权状态
    const currentSniffer = regSnifferList.find(s => s.sniffer_id === regSnifferId);
    if (currentSniffer && currentSniffer.registration_status === 'no_cert') {
        const confirmed = await showConfirm(
            '请完成未进行上岗证授权。',
            ' 未完成上岗证授权'
        );
        if (confirmed) {
            const basePath = window.location.pathname.startsWith('/admin/') ? '/admin' : '/pc';
            window.location.href = basePath + '/certification';
        }
        return;
    }

    // 新一轮始终从第1次开始
    const expNum = 1;

    try {
        const resp = await fetch('/api/threshold/create_step', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sniffer_id: regSnifferId,
                day_number: 0,
                experiment_number: expNum,
                experiment_type: 'maintain'
            })
        });
        const data = await resp.json();
        if (data.success) {
            regCurrentExpId = data.experiment_id;
            showToast(' 新一轮日常管理实验框架已创建（第1次），请配置首个稀释梯度', 'success');
            loadSnifferDetail(regSnifferId);
        } else {
            showToast(' ' + (data.error || '创建失败'), 'error');
        }
    } catch(e) { showToast('网络错误: ' + e.message, 'error'); }
}

// ========== 配置当前梯度并推送 ==========
async function configureAndPush() {
    if (!regCurrentExpId) return;

    const selectedBag = document.querySelector('input[name="reg-bag"]:checked');
    const bag = selectedBag ? selectedBag.value : 'A';
    const dilution = regConfigState ? regConfigState.next_to_configure : DILUTION_SEQ[0];

    const btn = document.getElementById('reg-config-push-btn');
    btn.disabled = true;
    btn.textContent = '推送中...';

    try {
        const resp = await fetch('/api/threshold/configure_next', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                experiment_id: regCurrentExpId,
                dilution_factor: dilution,
                correct_bag: bag
            })
        });
        const data = await resp.json();
        if (data.success) {
            showToast(`${fmtDilution(dilution)}倍已配置并推送`, 'success');
            await refreshConfigStatus();
        } else {
            document.getElementById('reg-config-error').textContent = data.error || '配置失败';
        }
    } catch(e) {
        document.getElementById('reg-config-error').textContent = '网络错误: ' + e.message;
    }
    btn.disabled = false;
    btn.textContent = '配置并推送';
}

// ========== 刷新配置状态 ==========
async function refreshConfigStatus() {
    if (!regCurrentExpId) return;

    const configArea = document.getElementById('register-config-area');
    configArea.style.display = 'block';

    try {
        const resp = await fetch('/api/threshold/config_status/' + regCurrentExpId);
        const data = await resp.json();
        if (!data.success) {
            regCurrentExpId = null;
            // 可能实验已不存在，重新加载
            await loadExistingExperiment();
            return;
        }
        regConfigState = data.data;
        renderConfigUI(regConfigState);
    } catch(e) { console.error(e); }
}

// ========== 停止等待作答轮询 ==========
function stopWaitAnswerPolling() {
    if (regWaitAnswerTimer) {
        clearInterval(regWaitAnswerTimer);
        regWaitAnswerTimer = null;
    }
}

// ========== 根据配置状态渲染UI ==========
function renderConfigUI(state) {
    const exp = state.experiment;
    const expType = exp.experiment_type || 'init';
    let expInfo;
    if (expType === 'maintain') {
        // 日常管理：第X月份 第X次（月份从当前 round_month 推导）
        expInfo = `日常管理 · ${exp.round_month || '--'} 第${exp.experiment_number}次`;
    } else {
        expInfo = `第${exp.day_number}天 第${exp.experiment_number}次`;
    }

    // 进度条
    renderDilutionProgress(state.configured_dilutions, state.answers);

    if (state.is_completed) {
        // 实验已结束 —— 停止轮询
        stopWaitAnswerPolling();
        document.getElementById('register-start-exp-area').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-maintain-all-done-area').style.display = 'none';
        document.getElementById('register-configure-dilution-area').style.display = 'none';
        document.getElementById('register-waiting-answer-area').style.display = 'none';
        document.getElementById('register-exp-result-area').style.display = 'block';
        document.getElementById('register-dilution-progress').style.display = 'block';

        const threshold = exp.personal_threshold;
        const correctMax = exp.correct_max_dilution;
        const wrongFirst = exp.wrong_first_dilution;
        // 安全判断：correctMax==wrongFirst 也视为无正确回答
        const hasCorrect = correctMax != null && correctMax !== wrongFirst;
        let resultHtml;
        // 计算下一轮参数（用于按钮预设）
        const curDay = exp.day_number || 1;
        const curNum = exp.experiment_number || 1;
        const nextDay = curNum >= 3 ? Math.min(curDay + 1, 3) : curDay;
        const nextNum = curNum >= 3 ? 1 : curNum + 1;
        const isAllDone = (curDay >= 3 && curNum >= 3); // 3天3次全部完成

        let nextRoundBtn = '';
        if (expType === 'init') {
            if (isAllDone) {
                nextRoundBtn = `<div style="margin-top:12px;font-size:12px;color:#856404;background:#fff3cd;padding:8px 12px;border-radius:6px;">
                    该嗅辨员3天x3次实验已全部完成
                </div>`;
            } else {
                nextRoundBtn = `<button class="btn btn-primary" style="margin-top:12px;width:100%;"
                    onclick="goToNextRound('init', ${nextDay}, ${nextNum})">
                     下一轮测试（第${nextDay}天 第${nextNum}次）
                </button>`;
            }
        } else if (expType === 'maintain') {
            if (curNum >= 3) {
                // 3次完成：显示"当月已完成维护" + "再次日常管理"按钮（开启新一轮第1-3次循环）
                nextRoundBtn = `<div style="margin-top:12px;background:#fff3cd;padding:16px;border-radius:8px;border:1px solid #ffc107;text-align:center;">
                    <div style="font-size:13px;font-weight:600;color:#856404;margin-bottom:10px;">当月已完成维护（3次）</div>
                    <button class="btn" onclick="confirmAdditionalMaintain()"
                        style="background:#ffc107;color:#333;border:none;padding:8px 24px;font-size:14px;font-weight:600;border-radius:6px;cursor:pointer;width:100%;">
                         再次进行日常管理
                    </button>
                    <div style="font-size:11px;color:#856404;margin-top:6px;">将开启新一轮3次维护（不覆盖已完成数据）</div>
                </div>`;
            } else {
                nextRoundBtn = `<button class="btn btn-primary" style="margin-top:12px;width:100%;"
                    onclick="goToNextRound('maintain', 0, ${curNum + 1})">
                     下一轮测试（第${curNum + 1}次）
                </button>`;
            }
        }
        if (hasCorrect && !wrongFirst) {
            // 全部答对
            resultHtml = `<div style="background:#DFF6DD;padding:16px;border-radius:8px;border:1px solid #C8E6C9;">
                <div style="font-size:14px;font-weight:600;color:#10893E;"> ${expInfo} 实验完成 — 全部9个梯度答对</div>
                <div style="margin-top:8px;font-size:13px;color:#10893E;">
                    最大正确稀释倍数：<strong>${fmtDilution(correctMax)}</strong><br>
                    嗅辨阈值 Xi：<strong>${threshold != null ? Number(threshold).toFixed(2) : '--'}</strong>
                </div>
                ${nextRoundBtn}
            </div>`;
        } else {
            resultHtml = `<div style="background:#FDE7E9;padding:16px;border-radius:8px;border:1px solid #f5c6cb;">
                <div style="font-size:14px;font-weight:600;color:#C42B1C;">${expInfo} 实验终止 - 嗅辨员答错</div>
                <div style="margin-top:8px;font-size:13px;color:#C42B1C;">
                    最后正确倍数：<strong>${correctMax ? fmtDilution(correctMax) : '无（首次即答错）'}</strong><br>
                    失误倍数：<strong>${wrongFirst ? fmtDilution(wrongFirst) : '--'}</strong><br>
                    嗅辨阈值 Xi：<strong>${threshold != null ? Number(threshold).toFixed(2) : '--'}</strong>
                </div>
                ${nextRoundBtn}
            </div>`;
        }
        document.getElementById('reg-result-content').innerHTML = resultHtml;
        document.getElementById('register-config-status').innerHTML = '';

        // 刷新历史记录
        if (regSnifferId) loadSnifferHistory(regSnifferId);

    } else if (state.is_waiting_config) {
        // 等待配气师配置下一个梯度 —— 停止轮询
        stopWaitAnswerPolling();
        document.getElementById('register-start-exp-area').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-maintain-all-done-area').style.display = 'none';
        document.getElementById('register-configure-dilution-area').style.display = 'block';
        document.getElementById('register-waiting-answer-area').style.display = 'none';
        document.getElementById('register-exp-result-area').style.display = 'none';
        document.getElementById('register-dilution-progress').style.display = 'block';
        document.getElementById('reg-config-error').textContent = '';

        const nextDil = state.next_to_configure;
        document.getElementById('reg-current-dilution-display').textContent = fmtDilution(nextDil) + '倍';
        document.getElementById('register-config-status').innerHTML =
            `<div style="margin-bottom:8px;font-size:13px;color:var(--gray-600);">
                 ${expInfo} — 已答对 <strong>${state.total_answered}</strong> 个梯度，请配置下一个梯度
            </div>` + (expType === 'maintain' ? renderVoidMaintainBtn() : '');

    } else if (state.is_waiting_answer) {
        // 等待嗅辨员作答 —— 启动自动轮询，每3秒刷新状态
        if (regWaitAnswerTimer) clearInterval(regWaitAnswerTimer);
        regWaitAnswerTimer = setInterval(async () => {
            await refreshConfigStatus();
            // 如果状态不再是等待作答，停止轮询
            if (regConfigState && !regConfigState.is_waiting_answer) {
                stopWaitAnswerPolling();
            }
        }, 3000);

        document.getElementById('register-start-exp-area').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-maintain-all-done-area').style.display = 'none';
        document.getElementById('register-configure-dilution-area').style.display = 'none';
        document.getElementById('register-waiting-answer-area').style.display = 'block';
        document.getElementById('register-exp-result-area').style.display = 'none';
        document.getElementById('register-dilution-progress').style.display = 'block';

        const pendingDil = state.next_pending_answer;
        document.getElementById('reg-waiting-text').textContent =
            `等待嗅辨员回答 ${fmtDilution(pendingDil)}倍...（已配置 ${state.total_configured} 个梯度，已作答 ${state.total_answered} 个）`;
        document.getElementById('register-config-status').innerHTML =
            `<div style="margin-bottom:8px;font-size:13px;color:var(--gray-600);"> ${expInfo}</div>` + (expType === 'maintain' ? renderVoidMaintainBtn() : '');

    } else if (state.total_configured === 0) {
        // 刚创建框架，等待首次配置 —— 停止轮询
        stopWaitAnswerPolling();
        document.getElementById('register-start-exp-area').style.display = 'none';
        document.getElementById('register-start-maintain-area').style.display = 'none';
        document.getElementById('register-maintain-all-done-area').style.display = 'none';
        document.getElementById('register-configure-dilution-area').style.display = 'block';
        document.getElementById('register-waiting-answer-area').style.display = 'none';
        document.getElementById('register-exp-result-area').style.display = 'none';
        document.getElementById('register-dilution-progress').style.display = 'block';
        document.getElementById('reg-config-error').textContent = '';

        document.getElementById('reg-current-dilution-display').textContent = '10倍';
        document.getElementById('register-config-status').innerHTML =
            `<div style="margin-bottom:8px;font-size:13px;color:var(--gray-600);">
                 ${expInfo} — 请配置首个稀释梯度（10倍）
            </div>` + (expType === 'maintain' ? renderVoidMaintainBtn() : '');
    }
}

// ========== 渲染稀释梯度进度条 ==========
function renderDilutionProgress(configured, answers) {
    const progressDiv = document.getElementById('reg-progress-dots');
    if (!progressDiv) return;

    let html = '';
    DILUTION_SEQ.forEach(d => {
        const isConfigured = configured && d in configured;
        const isAnswered = answers && answers.some(a => a.dilution_factor === d);
        const isCorrect = answers && answers.some(a => a.dilution_factor === d && a.is_correct);
        const isWrong = answers && answers.some(a => a.dilution_factor === d && !a.is_correct);

        let bg = '#e8e8e8';
        let icon = '·';
        let title = fmtDilution(d) + '倍';
        if (isCorrect) { bg = '#DFF6DD'; icon = ''; title += ' '; }
        else if (isWrong) { bg = '#FDE7E9'; icon = ''; title += ' '; }
        else if (isAnswered) { bg = '#fff3cd'; icon = '?'; title += ' '; }
        else if (isConfigured) { bg = '#cce5ff'; icon = '○'; title += ' 待答'; }

        html += `<span style="display:inline-flex;width:26px;height:26px;border-radius:50%;align-items:center;justify-content:center;font-size:10px;font-weight:600;background:${bg};cursor:default;" title="${title}">${icon}</span>`;
    });
    progressDiv.innerHTML = html;
}

// ========== 随机选择一个袋号 ==========
function randomSingleBag() {
    const bag = ['A', 'B', 'C'][Math.floor(Math.random() * 3)];
    const radio = document.querySelector(`input[name="reg-bag"][value="${bag}"]`);
    if (radio) radio.checked = true;
    showToast('已随机选择 ' + bag + ' 袋', 'info');
}

// ========== 下方：加载嗅辨员全部实验记录 ==========
async function loadSnifferHistory(snifferId) {
    const historyArea = document.getElementById('register-experiment-history');
    const tbody = document.getElementById('register-exp-tbody');
    const summaryDiv = document.getElementById('register-exp-summary');
    historyArea.style.display = 'block';

    const sid = snifferId || regSnifferId;
    if (!sid) {
        tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--gray-400);padding:16px;">请先选择嗅辨员</td></tr>';
        summaryDiv.textContent = '';
        return;
    }

    try {
        const resp = await fetch('/api/threshold/summary/' + sid);
        const data = await resp.json();
        if (!data.success) {
            tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:red;padding:16px;">加载失败</td></tr>';
            return;
        }
        const exps = data.data.all_experiments || [];
        if (exps.length === 0) {
            tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--gray-400);padding:16px;">暂无实验记录</td></tr>';
        } else {
            let html = '';
            exps.forEach(e => {
                const threshold = e.personal_threshold != null ? Number(e.personal_threshold).toFixed(2) : '--';
                let endpointStr = '--';
                if (e.correct_max_dilution != null && e.wrong_first_dilution != null && e.correct_max_dilution !== e.wrong_first_dilution) {
                    endpointStr = '答对至' + fmtDilution(e.correct_max_dilution) + '倍，' + fmtDilution(e.wrong_first_dilution) + '倍答错';
                } else if (e.correct_max_dilution != null && e.wrong_first_dilution == null) {
                    endpointStr = '全部答对（至' + fmtDilution(e.correct_max_dilution) + '倍）';
                } else if (e.wrong_first_dilution != null) {
                    endpointStr = fmtDilution(e.wrong_first_dilution) + '倍即答错（无正确回答）';
                }
                let statusBadge = '';
                if (e.status === 'completed') {
                    statusBadge = '<span style="background:#DFF6DD;color:#10893E;padding:2px 8px;border-radius:10px;font-size:11px;">已完成</span>';
                } else if (e.status === 'voided') {
                    statusBadge = '<span style="background:#FDE7E9;color:#C42B1C;padding:2px 8px;border-radius:10px;font-size:11px;">已废止</span>';
                } else if (e.status === 'in_progress') {
                    statusBadge = '<span style="background:#fff3cd;color:#856404;padding:2px 8px;border-radius:10px;font-size:11px;">进行中</span>';
                } else if (e.status === 'pending_config') {
                    statusBadge = '<span style="background:#cce5ff;color:#004085;padding:2px 8px;border-radius:10px;font-size:11px;">待配置</span>';
                } else {
                    statusBadge = '<span style="background:#e8e8e8;color:#666;padding:2px 8px;border-radius:10px;font-size:11px;">' + e.status + '</span>';
                }

                const endTime = e.end_time || '--';
                const dateStr = endTime !== '--' ? endTime.substring(0, 10) : (e.created_at || '--').substring(0, 10);

                // 类型标签
                const isMaintain = (e.experiment_type || 'init') === 'maintain';
                const typeBadge = isMaintain
                    ? '<span style="background:#cce5ff;color:#004085;padding:2px 8px;border-radius:10px;font-size:11px;">日常维护</span>'
                    : '<span style="background:#DFF6DD;color:#10893E;padding:2px 8px;border-radius:10px;font-size:11px;">初始登记</span>';

                // 次数显示
                const expNumDisplay = isMaintain ? e.experiment_number : (e.day_number ? `第${e.day_number}天·${e.experiment_number}` : e.experiment_number);

                html += `<tr>
                    <td style="font-size:12px;">${dateStr}</td>
                    <td style="font-size:12px;">${e.round_month || '--'}</td>
                    <td>${typeBadge}</td>
                    <td style="text-align:center;">${e.experiment_number || 1}</td>
                    <td>${statusBadge}</td>
                    <td style="font-size:12px;">${endpointStr}</td>
                    <td style="font-weight:600;color:#7c3aed;">${threshold}</td>
                    <td style="font-size:11px;color:var(--gray-400);">${(e.created_at || '').substring(0, 16)}</td>
                    <td><button class="btn btn-sm btn-outline" onclick="viewExpDetail(${e.id})" style="font-size:11px;padding:2px 8px;">查看详情</button></td>
                </tr>`;
            });
            tbody.innerHTML = html;
        }

        const thresholds = data.data.thresholds || [];
        const avg = data.data.avg_threshold;
        const initCount = exps.filter(e => (e.experiment_type || 'init') === 'init').length;
        const maintainCount = exps.filter(e => (e.experiment_type || 'init') === 'maintain').length;
        summaryDiv.textContent = `共 ${exps.length} 条记录（初始登记 ${initCount} + 日常维护 ${maintainCount}） · 已完成 ${data.data.completed_experiments.length} 次`
            + (avg != null ? ` · 平均嗅辨阈值 Xi: ${Number(avg).toFixed(2)}` : '');
    } catch(e) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:red;padding:16px;">网络错误: ' + e.message + '</td></tr>';
    }
}

// Toast 提示
function showToast(msg, type) {
    const existing = document.querySelector('.toast');
    if (existing) existing.remove();
    const toast = document.createElement('div');
    toast.className = 'toast toast-' + (type || 'info');
    toast.textContent = msg;
    toast.style.cssText = `
        position:fixed;top:20px;left:50%;transform:translateX(-50%);
        padding:12px 24px;border-radius:8px;font-size:14px;font-weight:500;
        z-index:1000;box-shadow:0 4px 12px rgba(0,0,0,0.15);
        animation:slideDown 0.3s;
        ${type==='success'?'background:#10893E;color:#fff;':''}
        ${type==='error'?'background:#C42B1C;color:#fff;':''}
        ${type==='info'?'background:#2196f3;color:#fff;':''}
    `;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 3000);
}

// ==================== Panel 3: 嗅辨员选取实验 — 1次实验 + B.4评估 ====================
let selectSnifferId = null;
let selectCurrentExpId = null;
let selectSnifferList = [];
let selectConfigState = null;
let selectWaitTimer = null;

function fmtDilution(d) {
    if (d >= 10000) return (d / 10000).toFixed(0) + '万';
    if (d >= 1000) return (d / 1000).toFixed(0) + '千';
    return d.toString();
}

// ========== 初始化 ==========
function initSelectPanel() {
    loadSelectSnifferList();
}

// ========== 加载嗅辨员列表 ==========
async function loadSelectSnifferList() {
    const grid = document.getElementById('select-sniffer-grid');
    if (!grid) return;
    grid.innerHTML = '<span style="padding:12px;color:var(--gray-400);font-size:13px;">加载中...</span>';
    try {
        const resp = await fetch('/api/threshold/certified_sniffers');
        const data = await resp.json();
        if (!data.success) {
            grid.innerHTML = '<span style="padding:12px;color:var(--red-600);font-size:13px;">加载失败</span>';
            return;
        }
        selectSnifferList = data.data;
        if (selectSnifferList.length === 0) {
            grid.innerHTML = '<span style="padding:12px;color:var(--gray-400);font-size:13px;">暂无已获上岗证的嗅辨员</span>';
            return;
        }

        // 图例（颜色与“新嗅辨资料登记”面板保持一致）
        let legendHtml = '<div id="select-sniffer-legend" style="width:100%;margin-bottom:8px;padding:6px 10px;background:#f9fafb;border-radius:6px;font-size:11px;color:var(--gray-600);display:flex;flex-wrap:wrap;gap:12px;align-items:center;">' +
            '<span style="font-weight:600;color:#555;">图例：</span>' +
            '<span style="display:inline-flex;align-items:center;gap:4px;"><span style="display:inline-block;width:12px;height:12px;border-radius:3px;background:#dcfce7;border:1px solid #86efac;"></span> 今日通过选取实验</span>' +
            '<span style="display:inline-flex;align-items:center;gap:4px;"><span style="display:inline-block;width:12px;height:12px;border-radius:3px;background:#fef9c3;border:1px solid #fde047;"></span> 今日未进行选取实验</span>' +
            '<span style="display:inline-flex;align-items:center;gap:4px;"><span style="display:inline-block;width:12px;height:12px;border-radius:3px;background:#fee2e2;border:1px solid #fca5a5;"></span> 今日未通过选取实验</span>' +
            '<span style="display:inline-flex;align-items:center;gap:4px;"><span style="display:inline-block;width:12px;height:12px;border-radius:3px;background:#e5e7eb;border:1px solid #d1d5db;"></span> 未完成新嗅辨资料登记</span>' +
            '</div>';

        let html = legendHtml + '<div style="display:flex;flex-wrap:wrap;gap:8px;">';
        selectSnifferList.forEach(s => {
            const name = s.display_name || '未知';
            const id = s.sniffer_id;
            const isSelected = (selectSnifferId === id);
            const tStatus = s.today_select_status || 'none';
            const mgmtDone = s.monthly_management_done;

            // 颜色：灰色 > 黄色 > 红色 > 绿色（优先级：未登记 > 未做 > 未通过 > 通过），与“新嗅辨资料登记”保持一致
            let bgColor, textColor, borderColor;
            if (!mgmtDone) {
                // 灰色：未完成当月日常管理或初次登记
                bgColor = '#e5e7eb'; textColor = '#6b7280'; borderColor = '#d1d5db';
            } else if (tStatus === 'passed') {
                // 绿色：今日通过
                bgColor = '#dcfce7'; textColor = '#166534'; borderColor = '#86efac';
            } else if (tStatus === 'failed') {
                // 红色：今日未通过
                bgColor = '#fee2e2'; textColor = '#991b1b'; borderColor = '#fca5a5';
            } else {
                // 黄色：今日未进行
                bgColor = '#fef9c3'; textColor = '#854d0e'; borderColor = '#fde047';
            }

            html += `<span class="reg-sniffer-btn${isSelected ? ' active' : ''}" data-sid="${id}" data-mgmt-done="${mgmtDone}"
                onclick="toggleSelectSniffer(this, ${id})"
                style="background:${isSelected ? '' : bgColor};color:${isSelected ? '' : textColor};border-color:${isSelected ? '' : borderColor};${isSelected ? '' : 'font-weight:600;'}">${name}</span>`;
        });
        html += '</div>';
        grid.innerHTML = html;
    } catch(e) {
        grid.innerHTML = '<span style="padding:12px;color:var(--red-600);font-size:13px;">网络错误</span>';
        console.error('加载嗅辨员列表失败:', e);
    }
}

// ========== 选择嗅辨员 ==========
async function toggleSelectSniffer(btnEl, sid) {
    document.querySelectorAll('#select-sniffer-grid .reg-sniffer-btn').forEach(el => el.classList.remove('active'));
    if (selectSnifferId === sid) {
        selectSnifferId = null;
        document.getElementById('select-config-area').style.display = 'none';
        document.getElementById('select-b4-records-area').style.display = 'none';
        return;
    }
    btnEl.classList.add('active');
    selectSnifferId = sid;
    await loadSelectSnifferDetail(sid);
}

// ========== 加载嗅辨员详情 ==========
async function loadSelectSnifferDetail(sid) {
    const configArea = document.getElementById('select-config-area');
    configArea.style.display = 'block';

    // 加载 B.4 判定记录
    loadSelectB4Records(sid);

    // 检查是否有进行中的选取实验（使用独立数据库 select_experiment.db）
    try {
        const resp = await fetch('/api/threshold/select/status/' + sid);
        const data = await resp.json();
        if (data.success) {
            const st = data.data;
            if (st.has_in_progress && st.current_exp) {
                selectCurrentExpId = st.current_exp.id;
                await selectRefreshStatus();
                return;
            }
            // 无进行中实验但有已完成的最新实验 → 显示结果
            if (st.latest_exp && st.latest_exp.status === 'completed') {
                selectCurrentExpId = st.latest_exp.id;
                await selectRefreshStatus();
                return;
            }
        }
    } catch(e) { console.error(e); }

    // 无实验，显示开始按钮
    selectCurrentExpId = null;
    selectConfigState = null;
    showSelectStartUI();
}

function showSelectStartUI() {
    stopSelectWaitPolling();
    document.getElementById('select-config-status').innerHTML = '';
    document.getElementById('select-start-exp-area').style.display = 'block';
    document.getElementById('select-configure-dilution-area').style.display = 'none';
    document.getElementById('select-waiting-answer-area').style.display = 'none';
    document.getElementById('select-exp-result-area').style.display = 'none';
    document.getElementById('select-dilution-progress').style.display = 'none';
    document.getElementById('select-config-error').textContent = '';
    // 清空结果区域
    document.getElementById('select-result-content').innerHTML = '';
    document.getElementById('select-b4-result-area').innerHTML = '';
}

// ========== 开始选取实验 ==========
async function selectStartExperiment() {
    if (!selectSnifferId) return;
    
    // 检查是否完成当月日常管理或初次登记
    const currentSniffer = selectSnifferList.find(s => s.sniffer_id === selectSnifferId);
    if (currentSniffer && !currentSniffer.monthly_management_done) {
        const confirmed = await showConfirm(
            '该嗅辨员尚未完成当月的日常管理或初次登记，请先完成新嗅辨资料登记。',
            ' 未完成日常管理/初次登记'
        );
        if (confirmed) {
            // 跳转到新嗅辨资料登记界面
            switchPanel('register', true);
        }
        return;
    }
    
    // 检查今日是否已完成选取实验
    try {
        const countResp = await fetch('/api/threshold/select/today_count/' + selectSnifferId);
        const countData = await countResp.json();
        if (countData.success && countData.data.today_completed > 0) {
            const cnt = countData.data.today_completed;
            const confirmed = await showConfirm(
                '今日已经进行了嗅辨员选取实验，是否要继续实验？',
                ' 今日已完成选取实验'
            );
            if (!confirmed) return;
        }
    } catch(e) { /* 忽略检查错误，继续执行 */ }
    
    try {
        const resp = await fetch('/api/threshold/select/create_step', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sniffer_id: selectSnifferId
            })
        });
        const contentType = resp.headers.get('Content-Type') || '';
        if (!resp.ok || !contentType.includes('application/json')) {
            if (resp.status === 401) {
                showToast(' 未登录或会话已过期，请重新登录', 'error');
            } else {
                showToast(' 服务器错误 (' + resp.status + ')，请稍后重试', 'error');
            }
            return;
        }
        const data = await resp.json();
        if (data.success) {
            selectCurrentExpId = data.experiment_id;
            showToast(' 选取实验已创建，请配置首个稀释梯度', 'success');
            loadSelectSnifferDetail(selectSnifferId);
        } else {
            showToast(' ' + (data.error || '创建失败'), 'error');
        }
    } catch(e) { showToast('网络错误: ' + e.message, 'error'); }
}

// ========== 配置并推送 ==========
async function selectConfigureAndPush() {
    if (!selectCurrentExpId) return;
    const selectedBag = document.querySelector('input[name="select-bag"]:checked');
    const bag = selectedBag ? selectedBag.value : 'A';
    const dilution = selectConfigState ? selectConfigState.next_to_configure : DILUTION_SEQ[0];
    const btn = document.getElementById('select-config-push-btn');
    btn.disabled = true;
    btn.textContent = '推送中...';
    try {
        const resp = await fetch('/api/threshold/select/configure_next', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ experiment_id: selectCurrentExpId, dilution_factor: dilution, correct_bag: bag })
        });
        const contentType = resp.headers.get('Content-Type') || '';
        if (!resp.ok || !contentType.includes('application/json')) {
            if (resp.status === 401) {
                document.getElementById('select-config-error').textContent = '未登录或会话已过期，请重新登录';
            } else {
                document.getElementById('select-config-error').textContent = '服务器错误 (' + resp.status + ')';
            }
            btn.disabled = false;
            btn.textContent = ' 配置并推送';
            return;
        }
        const data = await resp.json();
        if (data.success) {
            showToast(' ' + fmtDilution(dilution) + '倍已配置并推送', 'success');
            await selectRefreshStatus();
        } else {
            document.getElementById('select-config-error').textContent = data.error || '配置失败';
        }
    } catch(e) {
        document.getElementById('select-config-error').textContent = '网络错误: ' + e.message;
    }
    btn.disabled = false;
    btn.textContent = ' 配置并推送';
}

// ========== 刷新状态 ==========
async function selectRefreshStatus() {
    if (!selectCurrentExpId) return;
    document.getElementById('select-config-area').style.display = 'block';
    try {
        const resp = await fetch('/api/threshold/select/config_status/' + selectCurrentExpId);
        const contentType = resp.headers.get('Content-Type') || '';
        if (!resp.ok || !contentType.includes('application/json')) {
            if (resp.status === 401) {
                showToast(' 未登录或会话已过期，请重新登录', 'error');
            }
            return;
        }
        const data = await resp.json();
        if (!data.success) {
            selectCurrentExpId = null;
            await loadSelectSnifferDetail(selectSnifferId);
            return;
        }
        selectConfigState = data.data;
        renderSelectConfigUI(selectConfigState);
    } catch(e) { console.error(e); }
}

function stopSelectWaitPolling() {
    if (selectWaitTimer) { clearInterval(selectWaitTimer); selectWaitTimer = null; }
}

// ========== 渲染配置UI ==========
function renderSelectConfigUI(state) {
    const exp = state.experiment;

    // 进度条
    renderSelectDilutionProgress(state.configured_dilutions, state.answers);

    if (state.is_completed) {
        stopSelectWaitPolling();
        document.getElementById('select-start-exp-area').style.display = 'block';
        document.getElementById('select-configure-dilution-area').style.display = 'none';
        document.getElementById('select-waiting-answer-area').style.display = 'none';
        document.getElementById('select-dilution-progress').style.display = 'block';
        document.getElementById('select-config-status').innerHTML = '';

        // 如果 B.4 已评估保存过，只显示已保存提示，不再显示实验终止/B.4判定结果
        if (state.b4_already_evaluated) {
            document.getElementById('select-exp-result-area').style.display = 'none';
            document.getElementById('select-b4-result-area').innerHTML = '<div style="background:#DFF6DD;padding:12px;border-radius:8px;border:1px solid #C8E6C9;margin-top:12px;font-size:14px;font-weight:600;color:#10893E;"> B.4判定记录已保存</div>';
            // 刷新记录列表确保显示最新
            if (selectSnifferId) loadSelectB4Records(selectSnifferId);
            return;
        }

        // 隐藏实验终止/完成结果区域，直接进入B.4评估
        document.getElementById('select-exp-result-area').style.display = 'none';

        // 执行B.4评估（仅在未评估过时执行，防止重复生成记录）
        const threshold = exp.personal_threshold;
        if (threshold != null && selectSnifferId) {
            const b4Area = document.getElementById('select-b4-result-area');
            if (!b4Area || b4Area.innerHTML.trim() === '' || b4Area.innerHTML.includes('')) {
                evaluateB4(selectSnifferId, selectCurrentExpId);
            }
        }

    } else if (state.is_waiting_config) {
        stopSelectWaitPolling();
        document.getElementById('select-start-exp-area').style.display = 'none';
        document.getElementById('select-configure-dilution-area').style.display = 'block';
        document.getElementById('select-waiting-answer-area').style.display = 'none';
        document.getElementById('select-exp-result-area').style.display = 'none';
        document.getElementById('select-dilution-progress').style.display = 'block';
        document.getElementById('select-config-error').textContent = '';
        const nextDil = state.next_to_configure;
        document.getElementById('select-current-dilution-display').textContent = fmtDilution(nextDil) + '倍';
        document.getElementById('select-config-status').innerHTML =
            `<div style="margin-bottom:8px;font-size:13px;color:var(--gray-600);">
                 已答对 <strong>${state.total_answered}</strong> 个梯度，请配置下一个梯度
            </div>`;

    } else if (state.is_waiting_answer) {
        if (selectWaitTimer) clearInterval(selectWaitTimer);
        selectWaitTimer = setInterval(async () => {
            await selectRefreshStatus();
            if (selectConfigState && !selectConfigState.is_waiting_answer) stopSelectWaitPolling();
        }, 3000);

        document.getElementById('select-start-exp-area').style.display = 'none';
        document.getElementById('select-configure-dilution-area').style.display = 'none';
        document.getElementById('select-waiting-answer-area').style.display = 'block';
        document.getElementById('select-exp-result-area').style.display = 'none';
        document.getElementById('select-dilution-progress').style.display = 'block';
        const pendingDil = state.next_pending_answer;
        document.getElementById('select-waiting-text').textContent =
            '等待嗅辨员回答 ' + fmtDilution(pendingDil) + '倍...（已配置 ' + state.total_configured + ' 个梯度，已作答 ' + state.total_answered + ' 个）';

    } else if (state.total_configured === 0) {
        stopSelectWaitPolling();
        document.getElementById('select-start-exp-area').style.display = 'none';
        document.getElementById('select-configure-dilution-area').style.display = 'block';
        document.getElementById('select-waiting-answer-area').style.display = 'none';
        document.getElementById('select-exp-result-area').style.display = 'none';
        document.getElementById('select-dilution-progress').style.display = 'block';
        document.getElementById('select-config-error').textContent = '';
        document.getElementById('select-current-dilution-display').textContent = '10倍';
        document.getElementById('select-config-status').innerHTML =
            '<div style="margin-bottom:8px;font-size:13px;color:var(--gray-600);"> 请配置首个稀释梯度（10倍）</div>';
    }
}

// ========== B.4 评估 ==========
async function evaluateB4(snifferId, expId) {
    const b4Area = document.getElementById('select-b4-result-area');
    b4Area.innerHTML = '<div style="padding:12px;text-align:center;color:var(--gray-400);"> 正在进行B.4评估...</div>';
    try {
        const resp = await fetch('/api/threshold/b4_evaluate/' + snifferId + '/' + expId);
        const data = await resp.json();
        if (!data.success) {
            b4Area.innerHTML = '<div style="padding:12px;color:#dc3545;">B.4评估失败: ' + (data.error || '未知错误') + '</div>';
            return;
        }
        const r = data.data;
        // 不展示详细 B.4 判定结果，直接后台保存
        b4Area.innerHTML = '';

        // 自动保存 B.4 判定记录
        try {
            const saveResp = await fetch('/api/threshold/b4_save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    sniffer_id: snifferId,
                    select_exp_id: expId,
                    xi_values: r.all_values,
                    xi_count: r.total_count,
                    mean: r.mean,
                    std_dev: r.std_dev,
                    antilog_std: r.antilog_std,
                    qualified: r.qualified,
                    criterion: r.criterion,
                    detail: r.detail
                })
            });
            const saveData = await saveResp.json();
            if (saveData.success) {
                b4Area.innerHTML = '<div style="background:#DFF6DD;padding:12px;border-radius:8px;border:1px solid #C8E6C9;margin-top:12px;font-size:14px;font-weight:600;color:#10893E;"> B.4判定记录已保存</div>';
                // 刷新记录列表
                loadSelectB4Records(snifferId);
            } else {
                b4Area.innerHTML = '<div style="padding:12px;color:#dc3545;">保存B.4记录失败: ' + (saveData.error || '未知错误') + '</div>';
            }
        } catch(saveErr) {
            console.error('保存B.4记录失败:', saveErr);
            b4Area.innerHTML = '<div style="padding:12px;color:#dc3545;">保存B.4记录失败: ' + saveErr.message + '</div>';
        }
    } catch(e) {
        b4Area.innerHTML = '<div style="padding:12px;color:#dc3545;">网络错误: ' + e.message + '</div>';
    }
}

// ========== 渲染稀释梯度进度 ==========
function renderSelectDilutionProgress(configured, answers) {
    const progressDiv = document.getElementById('select-progress-dots');
    if (!progressDiv) return;
    let html = '';
    DILUTION_SEQ.forEach(d => {
        const isConfigured = configured && d in configured;
        const isAnswered = answers && answers.some(a => a.dilution_factor === d);
        const isCorrect = answers && answers.some(a => a.dilution_factor === d && a.is_correct);
        const isWrong = answers && answers.some(a => a.dilution_factor === d && !a.is_correct);
        let bg = '#e8e8e8', icon = '·', title = fmtDilution(d) + '倍';
        if (isCorrect) { bg = '#DFF6DD'; icon = ''; title += ' '; }
        else if (isWrong) { bg = '#FDE7E9'; icon = ''; title += ' '; }
        else if (isAnswered) { bg = '#fff3cd'; icon = '?'; title += ' '; }
        else if (isConfigured) { bg = '#cce5ff'; icon = '○'; title += ' 待答'; }
        html += `<span style="display:inline-flex;width:26px;height:26px;border-radius:50%;align-items:center;justify-content:center;font-size:10px;font-weight:600;background:${bg};cursor:default;" title="${title}">${icon}</span>`;
    });
    progressDiv.innerHTML = html;
}

// ========== 加载 B.4 判定记录列表 ==========
async function loadSelectB4Records(snifferId) {
    const recordsArea = document.getElementById('select-b4-records-area');
    const tbody = document.getElementById('select-b4-records-tbody');
    const summaryDiv = document.getElementById('select-b4-records-summary');
    recordsArea.style.display = 'block';
    const sid = snifferId || selectSnifferId;
    if (!sid) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--gray-400);padding:16px;">请先选择嗅辨员</td></tr>';
        summaryDiv.textContent = '';
        return;
    }
    try {
        const resp = await fetch('/api/threshold/b4_records/' + sid);
        const data = await resp.json();
        if (!data.success) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:red;">加载失败</td></tr>';
            return;
        }
        const records = data.data || [];
        if (records.length === 0) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--gray-400);padding:16px;">暂无 B.4 判定记录</td></tr>';
        } else {
            let html = '';
            records.forEach(r => {
                const qualified = r.qualified === 1 || r.qualified === true;
                const timeStr = (r.created_at || '--').substring(0, 16);
                const isCurrentExp = r.select_exp_id === selectCurrentExpId;
                // Xi值列表：每条记录最后一个Xi值为该次选取实验测定值，高亮区分
                const xiValues = (r.xi_values || []).map(Number);
                const xiListPlain = xiValues.map(v => v.toFixed(2)).join(', ');
                const xiListHtml = xiValues.map((v, i) => {
                    if (i === xiValues.length - 1) {
                        return `<span style="color:#7c3aed;font-weight:700;border-bottom:2px solid #7c3aed;">${v.toFixed(2)}</span>`;
                    }
                    return v.toFixed(2);
                }).join(', ');
                html += `<tr${isCurrentExp ? ' style="background:#f5f0ff;"' : ''}>
                    <td style="font-size:12px;">${timeStr}</td>
                    <td style="text-align:center;">${r.xi_count || 0}</td>
                    <td style="font-size:11px;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${xiListPlain}">${xiListHtml}</td>
                    <td style="text-align:center;">${r.mean_val != null ? Number(r.mean_val).toFixed(4) : '--'}</td>
                    <td style="text-align:center;">${r.std_dev != null ? Number(r.std_dev).toFixed(4) : '--'}</td>
                    <td style="text-align:center;font-weight:600;color:${qualified ? '#10893E' : '#C42B1C'};">${r.antilog_std != null ? Number(r.antilog_std).toFixed(2) : '--'}</td>
                    <td><span style="background:${qualified ? '#DFF6DD' : '#FDE7E9'};color:${qualified ? '#10893E' : '#C42B1C'};padding:2px 10px;border-radius:10px;font-size:11px;font-weight:600;">${qualified ? ' 合格' : ' 不合格'}</span></td>
                    <td><button class="btn btn-outline btn-sm" onclick="showB4Detail(${r.id})" style="font-size:11px;padding:3px 10px;"> 查看详情</button></td>
                </tr>`;
            });
            tbody.innerHTML = html;
        }
        summaryDiv.textContent = `共 ${records.length} 条 B.4 判定记录`;
    } catch(e) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:red;">网络错误: ' + e.message + '</td></tr>';
    }
}

// ========== 随机袋号 ==========
function selectRandomBag() {
    const bag = ['A', 'B', 'C'][Math.floor(Math.random() * 3)];
    const radio = document.querySelector('input[name="select-bag"][value="' + bag + '"]');
    if (radio) radio.checked = true;
    showToast('已随机选择 ' + bag + ' 袋', 'info');
}

// ========== 旧的loadSelectPanel已移除，新Panel在switchPanel中通过initSelectPanel调用 ==========

function loadSelectPanel() {
    initSelectPanel();
}

// ==================== 实验详情查看 ====================
async function viewExpDetail(expId) {
    const modal = document.getElementById('exp-detail-modal');
    const body = document.getElementById('exp-detail-body');
    if (!modal || !body) return;
    modal.style.display = 'flex';
    body.innerHTML = '<p style="text-align:center;padding:32px;"> 加载中...</p>';

    try {
        const resp = await fetch('/api/threshold/experiment/' + expId + '/detail');
        const data = await resp.json();
        if (!data.success) {
            body.innerHTML = '<p style="color:red;text-align:center;">加载失败: ' + (data.error || '未知错误') + '</p>';
            return;
        }

        const exp = data.data.experiment || {};
        const answers = data.data.answers || [];
        const bagConfig = data.data.bag_config || {};
        const snifferName = data.data.sniffer_name || '未知';
        const dilSeq = data.data.dilution_sequence || [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000];

        // 构建稀释梯度详情表
        const answerMap = {};
        answers.forEach(a => { answerMap[a.dilution_factor] = a; });

        let detailHtml = `
            <div style="background:var(--gray-50);border-radius:8px;padding:12px;margin-bottom:16px;">
                <strong>嗅辨员：</strong>${snifferName} &nbsp;&nbsp;
                <strong>实验类型：</strong>${(exp.experiment_type || 'init') === 'maintain' ? '日常维护' : '初始登记'} &nbsp;&nbsp;
                <strong>状态：</strong>${exp.status === 'completed' ? '已完成' : exp.status === 'in_progress' ? '进行中' : '待配置'}
                ${exp.day_number ? ' &nbsp;&nbsp;<strong>第' + exp.day_number + '天·第' + exp.experiment_number + '次</strong>' : ''}
                ${exp.round_month ? ' &nbsp;&nbsp;<strong>' + exp.round_month + '</strong>' : ''}
            </div>

            <table class="table-sm" style="width:100%;margin-bottom:16px;">
                <thead>
                    <tr>
                        <th>稀释倍数</th>
                        <th>配气师设置</th>
                        <th>嗅辨员选择</th>
                        <th>结果</th>
                    </tr>
                </thead>
                <tbody>
        `;

        dilSeq.forEach(d => {
            const bag = bagConfig[d];
            const answer = answerMap[d];
            let configHtml, selectHtml, resultHtml;

            if (bag) {
                configHtml = `<span style="display:inline-block;width:28px;height:28px;line-height:28px;border-radius:50%;background:#cce5ff;color:#004085;text-align:center;font-weight:700;">${bag}</span>`;

                if (answer) {
                    const isCorrect = answer.is_correct;
                    selectHtml = `<span style="display:inline-block;width:28px;height:28px;line-height:28px;border-radius:50%;background:${isCorrect ? '#DFF6DD' : '#FDE7E9'};color:${isCorrect ? '#10893E' : '#C42B1C'};text-align:center;font-weight:700;">${answer.selected_bag}</span>`;
                    resultHtml = isCorrect
                        ? '<span style="color:#10893E;font-weight:600;"> 正确</span>'
                        : '<span style="color:#C42B1C;font-weight:600;"> 错误</span>';
                } else {
                    selectHtml = '<span style="color:#999;">—</span>';
                    resultHtml = '<span style="color:#999;">未作答</span>';
                }
            } else {
                configHtml = '<span style="color:#ccc;">—</span>';
                selectHtml = '<span style="color:#ccc;">—</span>';
                resultHtml = '<span style="color:#ccc;">未配置</span>';
            }

            detailHtml += `
                <tr>
                    <td style="font-weight:600;">${fmtDilution(d)}倍</td>
                    <td>${configHtml}</td>
                    <td>${selectHtml}</td>
                    <td>${resultHtml}</td>
                </tr>
            `;
        });

        detailHtml += '</tbody></table>';

        // 汇总信息
        const threshold = exp.personal_threshold;
        const correctMax = exp.correct_max_dilution;
        const wrongFirst = exp.wrong_first_dilution;
        const correctCount = answers.filter(a => a.is_correct).length;
        const totalCount = answers.length;

        if (exp.status === 'completed' && threshold != null) {
            const hasCorrect = correctMax != null && correctMax !== wrongFirst;
            const a1Display = hasCorrect ? fmtDilution(correctMax) + '倍' : (wrongFirst ? fmtDilution(wrongFirst / 3) + '倍（无正确回答，取前一稀释级）' : '--');
            const a2Display = wrongFirst ? fmtDilution(wrongFirst) + '倍' : (hasCorrect ? fmtDilution(correctMax * 3) + '倍（全部答对）' : '--');
            detailHtml += `<div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:12px;">
                <strong> 实验结果</strong><br>
                正确最大稀释倍数 a₁ = <strong>${a1Display}</strong><br>
                首次失误稀释倍数 a₂ = <strong>${a2Display}</strong><br>
                嗅辨阈值 Xi = <strong>${Number(threshold).toFixed(2)}</strong><br>
                答对 ${correctCount} / ${totalCount} 级稀释
            </div>`;
        }

        body.innerHTML = detailHtml;

    } catch (e) {
        body.innerHTML = '<p style="color:red;text-align:center;">网络错误: ' + e.message + '</p>';
    }
}

function closeExpDetailModal() {
    const modal = document.getElementById('exp-detail-modal');
    if (modal) modal.style.display = 'none';
}

// 点击模态背景关闭
document.addEventListener('click', function(e) {
    if (e.target.id === 'exp-detail-modal') {
        closeExpDetailModal();
    }
});

// ==================== B.4 判定详情弹窗 ====================
async function showB4Detail(recordId) {
    const modal = document.getElementById('b4-detail-modal');
    const body = document.getElementById('b4-detail-body');
    modal.style.display = 'flex';
    body.innerHTML = '<p style="text-align:center;padding:32px;"> 加载详情...</p>';

    try {
        const resp = await fetch('/api/threshold/b4_detail/' + recordId);
        const data = await resp.json();
        if (!data.success) {
            body.innerHTML = '<p style="color:red;padding:32px;text-align:center;">加载失败: ' + (data.error || '未知错误') + '</p>';
            return;
        }
        const d = data.data;
        const r = d.record;
        const answers = d.answers || [];
        const qualified = r.qualified === 1 || r.qualified === true;
        // Xi值列表：最后一位为该次选取实验测定值，高亮区分
        const isCurrentExp = r.select_exp_id === selectCurrentExpId;
        const xiValues = (r.xi_values || []).map(Number);
        const xiListPlain = xiValues.map(v => v.toFixed(2)).join(', ');
        const xiListHtml = xiValues.map((v, i) => {
            if (i === xiValues.length - 1) {
                return `<span style="color:#7c3aed;font-weight:700;border-bottom:2px solid #7c3aed;">${v.toFixed(2)}</span>`;
            }
            return v.toFixed(2);
        }).join(', ');

        function fmtD(dil) {
            if (dil >= 10000) return (dil/10000) + '万倍';
            return dil + '倍';
        }

        let answersHtml = '';
        if (answers.length > 0) {
            answersHtml = '<h4 style="margin:16px 0 8px 0;font-size:14px;font-weight:600;"> 实验作答详情（选取实验 #' + r.select_exp_id + '）</h4>' +
            '<div style="overflow-x:auto;">' +
            '<table style="width:100%;font-size:13px;border-collapse:collapse;">' +
                '<thead><tr style="background:var(--gray-50);">' +
                    '<th style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);">稀释倍数</th>' +
                    '<th style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);">配气师设定<br>(正确答案)</th>' +
                    '<th style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);">嗅辨员选择<br>(作答答案)</th>' +
                    '<th style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);">判定</th>' +
                '</tr></thead><tbody>';
            answers.forEach(function(a) {
                var correct = a.is_correct;
                answersHtml += '<tr>' +
                    '<td style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);font-weight:600;">' + fmtD(a.dilution_factor) + '</td>' +
                    '<td style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);background:#DFF6DD;">X ' + a.correct_bag + ' 袋</td>' +
                    '<td style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);background:' + (correct ? '#DFF6DD' : '#FDE7E9') + ';">' + (correct ? 'O' : 'X') + ' ' + (a.selected_bag || '--') + ' 袋</td>' +
                    '<td style="padding:6px 10px;text-align:center;border:1px solid var(--gray-200);font-weight:600;color:' + (correct ? '#10893E' : '#C42B1C') + ';">' + (correct ? ' 正确' : ' 错误') + '</td>' +
                '</tr>';
            });
            answersHtml += '</tbody></table></div>';
        }

        body.innerHTML =
            '<div style="background:' + (qualified ? '#DFF6DD' : '#FDE7E9') + ';padding:16px;border-radius:8px;border:1px solid ' + (qualified ? '#C8E6C9' : '#f5c6cb') + ';margin-bottom:16px;">' +
                '<div style="font-size:16px;font-weight:700;color:' + (qualified ? '#10893E' : '#C42B1C') + ';margin-bottom:8px;">' +
                    (qualified ? '' : '') + ' 判定结果：' + (qualified ? '合格（嗅觉灵敏度稳定）' : '不合格（嗅觉灵敏度不稳定）') +
                '</div>' +
                '<div style="font-size:12px;color:' + (qualified ? '#10893E' : '#C42B1C') + ';opacity:0.7;">记录时间：' + ((r.created_at || '--').substring(0, 16)) + ' | 判定标准：' + (r.criterion || '10^S ≤ 2.3') + '</div>' +
            '</div>' +
            '<div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;">' +
                '<div style="background:var(--gray-50);padding:12px;border-radius:8px;">' +
                    '<div style="font-size:12px;color:var(--gray-500);margin-bottom:4px;">参与计算 Xi 数量</div>' +
                    '<div style="font-size:20px;font-weight:700;">' + (r.xi_count || 0) + '</div>' +
                '</div>' +
                '<div style="background:var(--gray-50);padding:12px;border-radius:8px;">' +
                    '<div style="font-size:12px;color:var(--gray-500);margin-bottom:4px;">平均值 μ</div>' +
                    '<div style="font-size:20px;font-weight:700;">' + (r.mean_val != null ? Number(r.mean_val).toFixed(4) : '--') + '</div>' +
                '</div>' +
                '<div style="background:var(--gray-50);padding:12px;border-radius:8px;">' +
                    '<div style="font-size:12px;color:var(--gray-500);margin-bottom:4px;">标准偏差 σ</div>' +
                    '<div style="font-size:20px;font-weight:700;">' + (r.std_dev != null ? Number(r.std_dev).toFixed(4) : '--') + '</div>' +
                '</div>' +
                '<div style="background:var(--gray-50);padding:12px;border-radius:8px;">' +
                    '<div style="font-size:12px;color:var(--gray-500);margin-bottom:4px;">反对数 10^σ</div>' +
                    '<div style="font-size:20px;font-weight:700;color:' + (qualified ? '#10893E' : '#C42B1C') + ';">' + (r.antilog_std != null ? Number(r.antilog_std).toFixed(2) : '--') + '</div>' +
                '</div>' +
            '</div>' +
            '<div style="margin-top:16px;padding:12px;background:var(--gray-50);border-radius:8px;">' +
                '<div style="font-size:13px;font-weight:600;margin-bottom:8px;"> Xi 值列表 <span style="color:#7c3aed;font-size:11px;">（<span style="border-bottom:2px solid #7c3aed;font-weight:700;">最后一个</span> = 嗅辨员选取实验个人嗅觉阈值）</span></div>' +
                '<div style="font-family:monospace;font-size:13px;padding:8px;background:white;border-radius:4px;word-break:break-all;">' + (xiListHtml || '--') + '</div>' +
            '</div>' +
            (r.detail ? '<div style="margin-top:12px;padding:12px;background:var(--gray-50);border-radius:8px;"><div style="font-size:13px;font-weight:600;margin-bottom:4px;"> 计算详情</div><div style="font-family:monospace;font-size:12px;white-space:pre-wrap;color:var(--gray-700);">' + r.detail + '</div></div>' : '') +
            answersHtml;
    } catch(e) {
        body.innerHTML = '<p style="color:red;padding:32px;text-align:center;">网络错误: ' + e.message + '</p>';
    }
}

function closeB4DetailModal() {
    document.getElementById('b4-detail-modal').style.display = 'none';
}

// ==================== 确认对话框 ====================
function showConfirm(message, title) {
    return new Promise(function(resolve) {
        var overlay = document.createElement('div');
        overlay.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.5);z-index:10001;display:flex;justify-content:center;align-items:center;';
        overlay.innerHTML =
            '<div style="background:white;border-radius:12px;max-width:420px;width:90%;padding:24px;box-shadow:0 20px 60px rgba(0,0,0,0.3);text-align:center;">' +
                '<div style="font-size:16px;font-weight:700;margin-bottom:12px;color:var(--gray-800);">' + (title || '确认') + '</div>' +
                '<div style="font-size:14px;color:var(--gray-600);margin-bottom:20px;line-height:1.6;">' + message + '</div>' +
                '<div style="display:flex;gap:12px;justify-content:center;width:100%;">' +
                    '<button id="confirm-cancel-btn" class="btn btn-outline" style="min-width:80px;flex:1;justify-content:center;">取消</button>' +
                    '<button id="confirm-ok-btn" class="btn btn-primary" style="min-width:80px;flex:1;justify-content:center;">继续</button>' +
                '</div>' +
            '</div>';
        document.body.appendChild(overlay);

        overlay.querySelector('#confirm-ok-btn').onclick = function() {
            document.body.removeChild(overlay);
            resolve(true);
        };
        overlay.querySelector('#confirm-cancel-btn').onclick = function() {
            document.body.removeChild(overlay);
            resolve(false);
        };
        overlay.onclick = function(e) {
            if (e.target === overlay) {
                document.body.removeChild(overlay);
                resolve(false);
            }
        };
    });
}

// ==================== B.4 弹窗点击外部关闭 ====================
document.addEventListener('click', function(e) {
    if (e.target.id === 'b4-detail-modal') {
        closeB4DetailModal();
    }
});

// 初始化
document.addEventListener('DOMContentLoaded', () => {
    // 从 hash 恢复上次的面板状态
    var hash = location.hash.replace('#', '');
    var panelFromHash = null;
    if (hash.startsWith('panel-')) {
        panelFromHash = hash.replace('panel-', '');
    }
    var validPanels = ['register', 'select'];
    // 兼容旧 hash：overview/maintain 已移除，强制跳转到 register
    if (panelFromHash === 'overview' || panelFromHash === 'maintain') {
        panelFromHash = 'register';
        location.hash = 'panel-register';
    }
    if (panelFromHash && validPanels.indexOf(panelFromHash) !== -1) {
        switchPanel(panelFromHash, false);
    } else {
        switchPanel('register', false);
    }
});
