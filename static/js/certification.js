/* Copyright (c) 2026 qiumaimai
   Licensed under the MIT License. See the LICENSE file. */
// ========== 上岗证管理 - 前端交互 ==========
let selUser=null,selSniffer=null,selName='',editCertId=null,issueTestId=null,issueSnifferId=null;
let selUserM=null,selSnifferM=null,selNameM='';

function switchSubTab(t){
    document.querySelectorAll('.sub-tab').forEach((el,i)=>el.classList.toggle('active',(t==='new'&&i===0)||(t==='maintain'&&i===1)||(t==='view'&&i===2)));
    document.getElementById('panel-new').classList.toggle('active',t==='new');
    document.getElementById('panel-maintain').classList.toggle('active',t==='maintain');
    document.getElementById('panel-view').classList.toggle('active',t==='view');
}
function closeModal(id){document.getElementById(id).classList.remove('show');}
function openModal(id){document.getElementById(id).classList.add('show');}

// ========== 嗅辨员选择 ==========
function selectSniffer(el, panel){
    if(panel==='new'){
        document.querySelectorAll('.sniffer-card-item').forEach(c=>c.classList.remove('selected'));
        el.classList.add('selected');
        selUser=parseInt(el.dataset.uid);selSniffer=el.dataset.sid?parseInt(el.dataset.sid):null;selName=el.dataset.name;
        if(!selSniffer){alert('该用户未关联嗅辨员');return;}
        document.getElementById('configFormNew').style.display='block';
        document.getElementById('cfg_name_new').value=selName;
        document.getElementById('configFormNew').scrollIntoView({behavior:'smooth'});
    }else{
        document.querySelectorAll('.sniffer-card-item-m').forEach(c=>c.classList.remove('selected'));
        el.classList.add('selected');
        selUserM=parseInt(el.dataset.uid);selSnifferM=el.dataset.sid?parseInt(el.dataset.sid):null;selNameM=el.dataset.name;
        if(!selSnifferM){alert('该用户未关联嗅辨员');return;}
        document.getElementById('configFormMaintain').style.display='block';
        document.getElementById('cfg_name_m').value=selNameM;
        document.getElementById('configFormMaintain').scrollIntoView({behavior:'smooth'});
    }
}

// ========== 袋号选择 ==========
function toggleBag(b){
    const row=b.parentElement,sel=row.querySelectorAll('.bag-btn.selected');
    if(b.classList.contains('selected')){b.classList.remove('selected')}
    else{if(sel.length>=2)sel[0].classList.remove('selected');b.classList.add('selected');}
}
function randomConfig(panel){
    const container=document.getElementById('bagConfigContainerNew');
    if(!container)return;
    container.querySelectorAll('.bag-config').forEach(row=>{
        row.querySelectorAll('.bag-btn').forEach(b=>b.classList.remove('selected'));
        [0,1,2,3,4].sort(()=>Math.random()-0.5).slice(0,2).forEach(i=>row.querySelectorAll('.bag-btn')[i].classList.add('selected'));
    });
}
function getCorrectConfig(panel){
    const container=document.getElementById(panel==='new'?'bagConfigContainerNew':'bagConfigContainerMaintain');
    const cfg={};let ok=true;
    container.querySelectorAll('.bag-config').forEach(row=>{
        const bags=Array.from(row.querySelectorAll('.bag-btn.selected')).map(b=>b.dataset.bag);
        if(bags.length!==2)ok=false;cfg[row.dataset.odorant]=bags;
    });
    return ok?cfg:null;
}


// ========== 新建考核 ==========
async function startAssessment(){
    if(!selUser||!selSniffer){alert('请选择嗅辨员');return;}
    const age=parseInt(document.getElementById('cfg_age_new').value);
    if(!age||age<18||age>45){alert('请填写合理年龄(18-45)');return;}
    const cfg=getCorrectConfig('new');if(!cfg){alert('请为每种物质选择2个有臭液袋号');return;}
    // 收集上岗证授权预填信息
    const cert_prefs={
        issue_date:document.getElementById('new_issue_date').value,
        expiry_date:document.getElementById('new_expiry_date').value,
        issue_by:document.getElementById('new_issue_by').value,
        cert_number:document.getElementById('new_cert_number').value
    };
    try{
        const r=await fetch('/api/certification/start_test',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({user_id:selUser,sniffer_id:selSniffer,age,health_status:document.getElementById('cfg_health_new').value,notes:document.getElementById('cfg_notes_new').value,correct_config:cfg,cert_prefs})});
        const d=await r.json();
        if(d.success){alert(d.message);location.reload();}else alert(d.message);
    }catch(e){alert('失败:'+e.message);}
}

// ========== 上岗证维护 - 人工发放 ==========
async function submitManualCert(){
    if(!selUserM||!selSnifferM){alert('请选择嗅辨员');return;}
    const age=parseInt(document.getElementById('cfg_age_m').value);
    if(!age||age<18||age>45){alert('请填写合理年龄(18-45)');return;}
    const cfg={};
    const issueDate=document.getElementById('m_issue_date').value;
    const expiryDate=document.getElementById('m_expiry_date').value;
    if(!issueDate||!expiryDate){alert('请填写发证日期和有效期');return;}

    // PDF必须上传
    const pdfFile=document.getElementById('m_pdf_file').files[0];
    if(!pdfFile){alert('请上传上岗证PDF文件');return;}

    const answers={},results={};
    document.querySelectorAll('#answerContainerMaintain .ans-input').forEach(el=>{answers[el.dataset.key]=el.value;});
    document.querySelectorAll('#answerContainerMaintain .ans-result').forEach(el=>{results[el.dataset.key]=el.value;});
    for(const k of Object.keys(ODORANTS)){if(!results[k]){alert('请填写所有物质判定');return;}}

    try{
        const r=await fetch('/api/certification/manual_issue',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({user_id:selUserM,sniffer_id:selSnifferM,age,health_status:document.getElementById('cfg_health_m').value,notes:document.getElementById('cfg_notes_m').value,correct_config:cfg,answers,results,issue_date:issueDate,expiry_date:expiryDate,issue_by:document.getElementById('m_issue_by').value,cert_number:document.getElementById('m_cert_number').value})});
        const d=await r.json();
        if(!d.success){alert(d.message);return;}
        // 使用返回的cert_id上传PDF
        const certId=d.cert_id;
        if(certId&&pdfFile){
            const fd=new FormData();fd.append('file',pdfFile);
            await fetch('/api/certification/upload_pdf/'+certId,{method:'POST',body:fd});
        }
        alert('上岗证发放成功！');
        location.reload();
    }catch(e){alert('失败:'+e.message);}
}

async function uploadPdfIfNeeded(){
    const pdfFile=document.getElementById('m_pdf_file').files[0];
    if(!pdfFile||!selSnifferM)return;
    try{
        const r=await fetch('/api/certification/list_by_sniffer/'+selSnifferM);
        const d=await r.json();
        if(d.success&&d.cert_id){
            const fd=new FormData();fd.append('file',pdfFile);
            await fetch('/api/certification/upload_pdf/'+d.cert_id,{method:'POST',body:fd});
        }
    }catch(e){}
}

// ========== 考核详情 ==========
async function viewTestDetail(tid){
    try{
        const r=await fetch('/api/certification/get_test_mobile/'+tid);
        const d=await r.json();if(!d.success){alert(d.message);return;}
        const t=d.test,atts=d.attempts;
        let h=`<h3>考核详情 - ${t.user_name||t.sniffer_name}</h3>
        <div style="font-size:13px;color:var(--gray-600);margin:8px 0;">第${t.test_round}次 | ${t.test_date} | 年龄:${t.age} | 健康:${t.health_status||'-'} | 阶段:${t.phase}</div>`;
        if(t.correct_config){h+='<div style="margin:12px 0;padding:12px;background:#f5f5f5;border-radius:8px;"><strong>正确答案：</strong>';
            for(const[k,n]of Object.entries(d.odorants)){const bags=t.correct_config[k]||[];h+=`<div style="margin:4px 0;font-size:13px;">${n}：有臭液袋 ${bags.join(', ')}</div>`;}h+='</div>';}
        h+='<div style="margin:12px 0;"><strong>答题记录 ('+atts.length+'次)：</strong></div>';
        if(atts.length===0)h+='<div style="color:var(--gray-500);">暂无答题记录</div>';
        else atts.forEach(a=>{h+=`<div class="attempt-card ${a.passed?'attempt-pass':'attempt-fail'}"><div style="font-weight:600;margin-bottom:8px;">第${a.attempt_number}次尝试 ${a.passed?'通过':'未通过'} <small>${a.submitted_at}</small></div>`;
            for(const[k,n]of Object.entries(d.odorants)){const sel=a.selected_dict[k]||'-',res=a.result_dict[k];h+=`<div style="font-size:13px;padding:2px 0;">${n}：选择 <strong>${sel}</strong> <span style="color:${res==='pass'?'#10893E':'#C42B1C'}">${res==='pass'?'':''}</span></div>`;}h+='</div>';});
        h+=`<div class="modal-actions"><button class="btn btn-outline" onclick="closeModal('testDetailModal')">关闭</button></div>`;
        document.getElementById('testDetailContent').innerHTML=h;openModal('testDetailModal');
    }catch(e){alert('失败:'+e.message);}
}

function resetTest(tid){if(!confirm('确定重置该考核？'))return;
    fetch('/api/certification/test/'+tid+'/reset',{method:'POST'}).then(r=>r.json()).then(d=>{if(d.success){alert(d.message);location.reload();}else alert(d.message);});}

// ========== 上岗证详情查看 ==========
async function viewCertDetail(cid){
    try{
        const r=await fetch('/api/certification/detail/'+cid);
        const d=await r.json();if(!d.success){alert(d.message);return;}
        const c=d.cert,s=d.sniffer,t=d.test,atts=d.attempts;
        const statusMap={valid:'有效',expired:'已过期',revoked:'已吊销'};
        let h=`<h3>上岗证详情</h3>`;
        h+=`<div style="margin:12px 0;padding:12px;background:#f5f5f5;border-radius:8px;">
            <div class="cert-detail-row"><span class="cd-label">姓名</span><span>${s.name}</span></div>
            <div class="cert-detail-row"><span class="cd-label">证书编号</span><span>${c.cert_number}</span></div>
            <div class="cert-detail-row"><span class="cd-label">发证日期</span><span>${c.issue_date}</span></div>
            <div class="cert-detail-row"><span class="cd-label">有效期至</span><span>${c.expiry_date}</span></div>
            <div class="cert-detail-row"><span class="cd-label">发证单位</span><span>${c.issue_by}</span></div>
            <div class="cert-detail-row"><span class="cd-label">状态</span><span>${statusMap[c.status]||c.status}</span></div>
            <div class="cert-detail-row"><span class="cd-label">来源</span><span>${c.source==='manual'?'上岗证维护':'新建考核'}</span></div>
            <div class="cert-detail-row"><span class="cd-label">资格日期</span><span>${s.qualification_date||'-'}</span></div>
            ${c.notes?`<div class="cert-detail-row"><span class="cd-label">备注</span><span>${c.notes}</span></div>`:''}</div>`;
        if(t){h+=`<div style="margin:12px 0;padding:12px;background:#f5f5f5;border-radius:8px;"><strong>关联考核记录</strong>
            <div style="font-size:13px;margin-top:4px;">考核日期: ${t.test_date} | 第${t.test_round}次 | 年龄:${t.age} | 健康:${t.health_status||'-'} | ${t.passed?'通过':'未通过'}</div>`;
        if(t.correct_config){h+='<div style="margin-top:8px;"><strong>正确答案配置：</strong>';
            for(const[k,n]of Object.entries(d.odorants)){const bags=t.correct_config[k]||[];h+=`<div style="font-size:13px;">${n}：有臭液袋 ${bags.join(', ')}</div>`;}h+='</div>';}
        h+='<div style="margin-top:8px;"><strong>答题记录：</strong></div>';
        if(atts.length===0)h+='<div style="color:var(--gray-500);font-size:13px;">暂无</div>';
        else atts.forEach(a=>{h+=`<div class="attempt-card ${a.passed?'attempt-pass':'attempt-fail'}"><div style="font-weight:600;margin-bottom:4px;">第${a.attempt_number}次 ${a.passed?'通过':'未通过'}</div>`;
            for(const[k,n]of Object.entries(d.odorants)){const sel=a.selected_dict[k]||'-',res=a.result_dict[k];h+=`<div style="font-size:12px;">${n}：选择 <strong>${sel}</strong> <span style="color:${res==='pass'?'#10893E':'#C42B1C'}">${res==='pass'?'':''}</span></div>`;}h+='</div>';});
        h+='</div>';}
        if(c.has_pdf){h+=`<div style="margin:12px 0;"><strong>上岗证PDF文件：</strong><div class="pdf-preview"><embed src="${c.pdf_url}" type="application/pdf"></div></div>`;}
        h+=`<div class="modal-actions"><button class="btn btn-outline" onclick="closeModal('certDetailModal')">关闭</button></div>`;
        document.getElementById('certDetailContent').innerHTML=h;openModal('certDetailModal');
    }catch(e){alert('失败:'+e.message);}
}

// ========== 上岗证编辑/发证/吊销 ==========
function editCert(id,issue,expiry,status,notes){
    editCertId=id;document.getElementById('edit_issue_date').value=issue;
    document.getElementById('edit_expiry_date').value=expiry;
    document.getElementById('edit_status').value=status;
    document.getElementById('edit_notes').value=notes||'';openModal('editCertModal');
}
async function saveCertEdit(){
    try{const r=await fetch('/api/certification/update_cert/'+editCertId,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({issue_date:document.getElementById('edit_issue_date').value,expiry_date:document.getElementById('edit_expiry_date').value,status:document.getElementById('edit_status').value,notes:document.getElementById('edit_notes').value})});
        const d=await r.json();if(d.success){closeModal('editCertModal');location.reload();}else alert(d.message);}catch(e){alert('失败:'+e.message);}
}
async function issueCertFromTest(tid,sid){
    issueTestId=tid;issueSnifferId=sid;
    // 默认日期
    const today=new Date().toISOString().split('T')[0];
    const nextYear=new Date();nextYear.setFullYear(nextYear.getFullYear()+1);
    const expiry=nextYear.toISOString().split('T')[0];
    // 尝试读取考核中预填的授权信息
    let prefs={};
    try{
        const r=await fetch('/api/certification/get_test_mobile/'+tid);
        const d=await r.json();
        if(d.success&&d.test.cert_prefs){prefs=d.test.cert_prefs;}
    }catch(e){}
    document.getElementById('issue_date').value=prefs.issue_date||today;
    document.getElementById('issue_expiry').value=prefs.expiry_date||expiry;
    document.getElementById('issue_by').value=prefs.issue_by||'内部考核';
    document.getElementById('issue_cert_number').value=prefs.cert_number||'';
    document.getElementById('issue_pdf_file').value='';
    openModal('issueCertModal');
}
async function doIssueCert(){
    const issueDate=document.getElementById('issue_date').value;
    const expiryDate=document.getElementById('issue_expiry').value;
    if(!issueSnifferId||!issueTestId){alert('参数错误');return;}
    if(!issueDate||!expiryDate){alert('请填写发证日期和有效期');return;}
    const pdfFile=document.getElementById('issue_pdf_file').files[0];
    if(!pdfFile){alert('请上传上岗证PDF文件');return;}
    try{const r=await fetch('/api/personnel/issue_cert',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({sniffer_id:issueSnifferId,test_id:issueTestId,issue_date:issueDate,expiry_date:expiryDate,issue_by:document.getElementById('issue_by').value||'内部考核',cert_number:document.getElementById('issue_cert_number').value})});
        const d=await r.json();
        if(!d.success){alert(d.message);return;}
        // 上传PDF
        if(d.cert_id&&pdfFile){
            const fd=new FormData();fd.append('file',pdfFile);
            await fetch('/api/certification/upload_pdf/'+d.cert_id,{method:'POST',body:fd});
        }
        closeModal('issueCertModal');location.reload();
    }catch(e){alert('失败:'+e.message);}
}
async function revokeCert(cid){if(!confirm('确定吊销？'))return;
    try{const r=await fetch('/api/certification/'+cid+'/revoke',{method:'POST'});const d=await r.json();
        if(d.success)location.reload();else alert(d.message);}catch(e){alert('失败:'+e.message);}
}

// PDF文件选择显示文件名
document.addEventListener('DOMContentLoaded',function(){
    const newPdf=document.getElementById('new_pdf_file');
    if(newPdf){newPdf.addEventListener('change',function(){
        document.getElementById('new_pdf_name').textContent=this.files[0]?this.files[0].name:'';
    });}
    const mPdf=document.getElementById('m_pdf_file');
    if(mPdf){mPdf.addEventListener('change',function(){
        document.getElementById('m_pdf_name').textContent=this.files[0]?this.files[0].name:'';
    });}
});
