# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, date
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    username = db.Column(db.String(50), unique=True, nullable=False, comment='登录用户名')
    password_hash = db.Column(db.String(256), nullable=False, comment='密码哈希')
    display_name = db.Column(db.String(50), nullable=False, comment='显示名称')
    role = db.Column(db.String(100), nullable=False, default='sniffer',
                     comment='角色(逗号分隔多角色): admin/pc_operator/sniffer/verifier/reviewer')
    signature = db.Column(db.Text, default='', comment='签名图片(base64编码)')
    is_active = db.Column(db.Boolean, default=True, comment='是否启用')
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=True,
                           comment='关联嗅辨员(嗅辨师角色)')
    last_login = db.Column(db.DateTime, comment='最后登录时间')
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    ROLE_NAMES = {'admin': '管理员', 'pc_operator': '配气师',
                  'sniffer': '嗅辨师', 'verifier': '校核员', 'reviewer': '复核员'}

    def get_roles(self):
        return [r.strip() for r in self.role.split(',') if r.strip()]

    def has_role(self, role_name):
        return role_name in self.get_roles()

    @property
    def roles_display(self):
        return ', '.join(self.ROLE_NAMES.get(r, r) for r in self.get_roles())

    @property
    def primary_role(self):
        roles = self.get_roles()
        for r in ['admin', 'pc_operator', 'verifier', 'reviewer']:
            if r in roles:
                return r
        return roles[0] if roles else 'sniffer'

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'display_name': self.display_name,
            'role': self.role,
            'roles': self.get_roles(),
            'role_name': self.roles_display,
            'has_signature': bool(self.signature),
            'is_active': self.is_active,
            'sniffer_id': self.sniffer_id,
            'last_login': self.last_login.strftime('%Y-%m-%d %H:%M') if self.last_login else '',
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
        }

    @staticmethod
    def role_filter(role_name):
        return db.or_(
            User.role == role_name,
            User.role.like(f'{role_name},%'),
            User.role.like(f'%,{role_name},%'),
            User.role.like(f'%,{role_name}')
        )


class Experiment(db.Model):
    __tablename__ = 'experiments'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    commission_no = db.Column(db.String(100), default='', comment='委托单号')
    sample_code = db.Column(db.String(100), nullable=True, default='', comment='样品编号')
    sample_name = db.Column(db.String(200), comment='样品名称')
    sample_type = db.Column(db.String(20), nullable=False, default='ambient',
                            comment='样品类型: ambient(环境空气), fugitive(无组织排放), stationary(固定污染源)')
    sampling_date = db.Column(db.Date, comment='采样日期')
    sampling_location = db.Column(db.String(200), comment='采样地点')
    sampling_method = db.Column(db.String(100), comment='采样方法')
    analysis_date = db.Column(db.Date, comment='分析日期')
    analysis_start_time = db.Column(db.DateTime, comment='分析开始时间(第一轮创建时间)')
    env_temperature = db.Column(db.Float, comment='环境温度(℃)')
    env_humidity = db.Column(db.Float, comment='环境湿度(%RH)')
    env_pressure = db.Column(db.Float, comment='大气压(kPa)')
    initial_dilution = db.Column(db.Integer, default=10, comment='初始稀释倍数')
    bag_volume = db.Column(db.Float, default=3.0, comment='嗅辨袋体积(L)')
    status = db.Column(db.String(20), default='draft',
                       comment='状态: draft/pairing/sniffing/completed')
    method_standard = db.Column(db.String(200),
                                default='环境空气和废气 臭气的测定 三点比较式臭袋法 HJ 1262-2022',
                                comment='方法标准')
    preparer1_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True,
                             comment='配气师1（主配气员）')
    preparer2_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True,
                             comment='配气师2（辅助配气员）')
    extra_round_added = db.Column(db.Boolean, default=False,
                                  comment='固定污染源：是否已补充第3次实验')
    notes = db.Column(db.Text, comment='备注')
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)


    sniffers = db.relationship('ExperimentSniffer', backref='experiment', lazy='dynamic',
                               cascade='all, delete-orphan')
    rounds = db.relationship('DilutionRound', backref='experiment', lazy='dynamic',
                             cascade='all, delete-orphan')
    preparer1 = db.relationship('User', foreign_keys=[preparer1_id])
    preparer2 = db.relationship('User', foreign_keys=[preparer2_id])

    @property
    def sniffer_count(self):
        if self.sample_type in ('ambient', 'fugitive'):
            return 6
        return 4

    @property
    def repetition_count(self):
        if self.sample_type in ('ambient', 'fugitive'):
            return 3
        return 2

    @property
    def concentration_display(self):
        fr = getattr(self, 'final_result', None)
        if fr and fr.odor_concentration is not None:
            return str(fr.odor_concentration)
        return '-'


class Sniffer(db.Model):
    __tablename__ = 'sniffers'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(50), nullable=False, comment='姓名')
    code = db.Column(db.String(20), unique=True, nullable=False, comment='嗅辨员编号')
    age = db.Column(db.Integer, comment='年龄')
    department = db.Column(db.String(100), comment='部门')
    phone = db.Column(db.String(20), comment='电话')
    qualification_date = db.Column(db.Date, comment='资格认证日期')
    is_active = db.Column(db.Boolean, default=True, comment='是否在职')
    created_at = db.Column(db.DateTime, default=datetime.now)


    experiment_links = db.relationship('ExperimentSniffer', backref='sniffer', lazy='dynamic')

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'code': self.code,
            'is_active': self.is_active
        }


class ExperimentSniffer(db.Model):
    __tablename__ = 'experiment_sniffers'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    experiment_id = db.Column(db.Integer, db.ForeignKey('experiments.id'), nullable=False)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    sniffer_order = db.Column(db.Integer, comment='序号(1-6)')
    joined_at = db.Column(db.DateTime, default=datetime.now)


    __table_args__ = (db.UniqueConstraint('experiment_id', 'sniffer_id'),)


class DilutionRound(db.Model):
    __tablename__ = 'dilution_rounds'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    experiment_id = db.Column(db.Integer, db.ForeignKey('experiments.id'), nullable=False)
    round_number = db.Column(db.Integer, nullable=False, comment='轮次号(稀释倍数序号)')
    sub_round_number = db.Column(db.Integer, default=1, nullable=False, comment='子轮次号(第几次配气): 1/2/3')
    expected_sub_rounds = db.Column(db.Integer, default=1, nullable=False, comment='预期子轮次总数')
    dilution_factor = db.Column(db.Integer, nullable=False, comment='稀释倍数')
    sample_volume_ml = db.Column(db.Float, comment='注入样品体积(mL)')
    correct_bag = db.Column(db.String(2), nullable=False, comment='有臭气袋编号: A/B/C')
    bag_a_odorous = db.Column(db.Boolean, default=False)
    bag_b_odorous = db.Column(db.Boolean, default=False)
    bag_c_odorous = db.Column(db.Boolean, default=False)
    status = db.Column(db.String(20), default='pending',
                       comment='状态: pending/sniffing/completed')
    round_date = db.Column(db.DateTime, default=datetime.now)


    results = db.relationship('SnifferResult', backref='dilution_round', lazy='dynamic',
                              cascade='all, delete-orphan')

    __table_args__ = (db.UniqueConstraint('experiment_id', 'round_number', 'sub_round_number', name='uq_exp_round_sub'),)


class SnifferRoundAssignment(db.Model):
    __tablename__ = 'sniffer_round_assignments'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    round_id = db.Column(db.Integer, db.ForeignKey('dilution_rounds.id'), nullable=False)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    correct_bag = db.Column(db.String(2), nullable=False, comment='该嗅辨员的有臭气袋: A/B/C')

    dilution_round = db.relationship('DilutionRound', backref='sniffer_assignments')
    sniffer = db.relationship('Sniffer')

    __table_args__ = (db.UniqueConstraint('round_id', 'sniffer_id'),)


class SnifferResult(db.Model):
    __tablename__ = 'sniffer_results'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    round_id = db.Column(db.Integer, db.ForeignKey('dilution_rounds.id'), nullable=False)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    experiment_id = db.Column(db.Integer, db.ForeignKey('experiments.id'), nullable=False)
    repetition = db.Column(db.Integer, default=1, comment='重复次数: 1/2/3')
    selected_bag = db.Column(db.String(2), comment='选择的袋号: A/B/C')
    confidence = db.Column(db.String(10), default='certain',
                           comment='自信度: certain(肯定)/uncertain(猜测)')
    is_correct = db.Column(db.Boolean, comment='是否正确')
    response_time = db.Column(db.DateTime, default=datetime.now)

    __table_args__ = (
        db.UniqueConstraint('round_id', 'sniffer_id', 'repetition'),
    )


class FinalResult(db.Model):
    __tablename__ = 'final_results'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    experiment_id = db.Column(db.Integer, db.ForeignKey('experiments.id'), unique=True,
                              nullable=False)
    odor_concentration = db.Column(db.String(50), comment='臭气浓度(无量纲)，低于检出限时为"<10"等形式')
    result_type = db.Column(db.String(20), comment='结果类型: quantitative/below_detection')
    termination_round = db.Column(db.Integer, comment='终止轮次')
    m_values_json = db.Column(db.Text, comment='各轮M值(JSON)')
    personal_thresholds_json = db.Column(db.Text, comment='个人嗅觉阈值(JSON)')
    selected_sub_rounds = db.Column(db.String(10), comment='固定污染源：选用的子轮次，如"1,2"')
    alpha = db.Column(db.Float, comment='α值(内插参数)')
    beta = db.Column(db.Float, comment='β值(内插参数)')
    calculation_detail = db.Column(db.Text, comment='详细计算过程')
    calculated_at = db.Column(db.DateTime, default=datetime.now)
    verified_by = db.Column(db.String(50), comment='复核人')
    verified_at = db.Column(db.DateTime, comment='复核日期')


    experiment = db.relationship('Experiment', backref=db.backref('final_result', uselist=False))




class ExperimentWorkflow(db.Model):
    __tablename__ = 'experiment_workflow'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    experiment_id = db.Column(db.Integer, db.ForeignKey('experiments.id'), unique=True, nullable=False)
    workflow_status = db.Column(db.String(20), default='completed',
                                comment='completed/submitted/verified/reviewed/archived')

    verified_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, comment='校核人ID')
    verified_at = db.Column(db.DateTime, nullable=True, comment='校核时间')
    verification_comment = db.Column(db.Text, comment='校核意见')

    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, comment='复核人ID')
    reviewed_at = db.Column(db.DateTime, nullable=True, comment='复核时间')
    review_comment = db.Column(db.Text, comment='复核意见')

    archived_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, comment='归档人ID')
    archived_at = db.Column(db.DateTime, nullable=True, comment='归档时间')
    created_at = db.Column(db.DateTime, default=datetime.now)

    experiment = db.relationship('Experiment', backref=db.backref('workflow', uselist=False))
    verifier = db.relationship('User', foreign_keys=[verified_by])
    reviewer = db.relationship('User', foreign_keys=[reviewed_by])
    archiver = db.relationship('User', foreign_keys=[archived_by])





ODORANTS = {
    'methyl_cyclopentanone': '甲基环戊酮',
    'beta_phenylethanol': 'β-苯乙醇',
    'gamma_undecalactone': 'γ-十一烷酸内酯',
    'beta_methylindole': 'β-甲基吲哚',
    'isovaleric_acid': '异戊酸',
}


class SnifferOlfactoryTest(db.Model):
    __tablename__ = 'sniffer_olfactory_tests'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    test_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, comment='参加考核的嗅辨师用户ID')
    test_date = db.Column(db.Date, nullable=False, default=date.today)

    methyl_cyclopentanone = db.Column(db.String(10), nullable=True, comment='pass/fail/null')
    beta_phenylethanol = db.Column(db.String(10), nullable=True)
    gamma_undecalactone = db.Column(db.String(10), nullable=True)
    beta_methylindole = db.Column(db.String(10), nullable=True)
    isovaleric_acid = db.Column(db.String(10), nullable=True)

    passed = db.Column(db.Boolean, default=False, comment='是否全部通过')
    test_round = db.Column(db.Integer, default=1, comment='考核轮次（首次/复考）')
    operator_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, comment='操作员(配气师)ID')
    notes = db.Column(db.Text, comment='备注')

    age = db.Column(db.Integer, nullable=True, comment='嗅辨员年龄')
    health_status = db.Column(db.String(50), nullable=True, comment='健康状况')
    phase = db.Column(db.String(20), default='config', comment='考核阶段: config/testing/completed')
    correct_config_json = db.Column(db.Text, nullable=True, comment='正确答案配置JSON')
    cert_prefs_json = db.Column(db.Text, nullable=True, comment='上岗证授权预填信息JSON')
    created_at = db.Column(db.DateTime, default=datetime.now)

    sniffer = db.relationship('Sniffer', backref='olfactory_tests')
    test_user = db.relationship('User', foreign_keys=[test_user_id], backref='olfactory_tests')
    operator = db.relationship('User', foreign_keys=[operator_id])
    attempts = db.relationship('SnifferTestAttempt', backref='test', lazy='dynamic',
                               cascade='all, delete-orphan', order_by='SnifferTestAttempt.created_at')

    @property
    def results_dict(self):
        return {
            'methyl_cyclopentanone': self.methyl_cyclopentanone,
            'beta_phenylethanol': self.beta_phenylethanol,
            'gamma_undecalactone': self.gamma_undecalactone,
            'beta_methylindole': self.beta_methylindole,
            'isovaleric_acid': self.isovaleric_acid,
        }

    @property
    def correct_config(self):
        if self.correct_config_json:
            import json
            return json.loads(self.correct_config_json)
        return {}

    @property
    def attempt_count(self):
        return self.attempts.count()

    @property
    def cert_prefs(self):
        if self.cert_prefs_json:
            import json
            return json.loads(self.cert_prefs_json)
        return {}


class SnifferOlfactoryAnswer(db.Model):
    __tablename__ = 'sniffer_olfactory_answers'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    test_id = db.Column(db.Integer, db.ForeignKey('sniffer_olfactory_tests.id'), nullable=False)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    odorant_key = db.Column(db.String(50), nullable=False, comment='臭液key')
    presented_bag = db.Column(db.String(2), nullable=False, comment='有臭气袋号: A/B/C')
    selected_bag = db.Column(db.String(2), nullable=True, comment='选择的袋号')
    is_correct = db.Column(db.Boolean, nullable=True, comment='是否正确')
    answered_at = db.Column(db.DateTime, default=datetime.now)

    bag_a_label = db.Column(db.String(50), comment='袋A标签: 臭液名/空白/其他')
    bag_b_label = db.Column(db.String(50), comment='袋B标签')
    bag_c_label = db.Column(db.String(50), comment='袋C标签')

    test = db.relationship('SnifferOlfactoryTest', backref='answers')


class SnifferTestAttempt(db.Model):
    __tablename__ = 'sniffer_test_attempts'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    test_id = db.Column(db.Integer, db.ForeignKey('sniffer_olfactory_tests.id'), nullable=False)
    attempt_number = db.Column(db.Integer, default=1, comment='第几次尝试')
    answers_json = db.Column(db.Text, nullable=True, comment='答题记录JSON: {odorant_key: [\"A\",\"B\"], ...}')

    methyl_cyclopentanone_selected = db.Column(db.String(20), nullable=True, comment='甲基环戊酮选择: A,B')
    beta_phenylethanol_selected = db.Column(db.String(20), nullable=True)
    gamma_undecalactone_selected = db.Column(db.String(20), nullable=True)
    beta_methylindole_selected = db.Column(db.String(20), nullable=True)
    isovaleric_acid_selected = db.Column(db.String(20), nullable=True)

    methyl_cyclopentanone_result = db.Column(db.String(10), nullable=True, comment='pass/fail')
    beta_phenylethanol_result = db.Column(db.String(10), nullable=True)
    gamma_undecalactone_result = db.Column(db.String(10), nullable=True)
    beta_methylindole_result = db.Column(db.String(10), nullable=True)
    isovaleric_acid_result = db.Column(db.String(10), nullable=True)
    passed = db.Column(db.Boolean, default=False, comment='是否全部通过')
    submitted_at = db.Column(db.DateTime, default=datetime.now)
    created_at = db.Column(db.DateTime, default=datetime.now)

    @property
    def answers_dict(self):
        if self.answers_json:
            import json
            return json.loads(self.answers_json)
        return {}

    @property
    def selected_dict(self):
        return {
            'methyl_cyclopentanone': self.methyl_cyclopentanone_selected,
            'beta_phenylethanol': self.beta_phenylethanol_selected,
            'gamma_undecalactone': self.gamma_undecalactone_selected,
            'beta_methylindole': self.beta_methylindole_selected,
            'isovaleric_acid': self.isovaleric_acid_selected,
        }

    @property
    def result_dict(self):
        return {
            'methyl_cyclopentanone': self.methyl_cyclopentanone_result,
            'beta_phenylethanol': self.beta_phenylethanol_result,
            'gamma_undecalactone': self.gamma_undecalactone_result,
            'beta_methylindole': self.beta_methylindole_result,
            'isovaleric_acid': self.isovaleric_acid_result,
        }




class SnifferCertification(db.Model):
    __tablename__ = 'sniffer_certifications'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False, unique=True)
    cert_number = db.Column(db.String(50), unique=True, nullable=False, comment='证书编号')
    issue_date = db.Column(db.Date, nullable=False, comment='发证日期')
    expiry_date = db.Column(db.Date, nullable=False, comment='有效期至')
    status = db.Column(db.String(20), default='valid', comment='valid/expired/revoked')
    issue_by = db.Column(db.String(100), comment='发证单位')
    latest_test_id = db.Column(db.Integer, db.ForeignKey('sniffer_olfactory_tests.id'), nullable=True,
                               comment='最近通过的考核记录')
    pdf_path = db.Column(db.String(500), nullable=True, comment='上岗证PDF文件路径')
    source = db.Column(db.String(20), default='test', comment='test(新建考核)/manual(上岗证维护)')
    notes = db.Column(db.Text, comment='备注')
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    sniffer = db.relationship('Sniffer', backref=db.backref('certification', uselist=False))
    latest_test = db.relationship('SnifferOlfactoryTest', foreign_keys=[latest_test_id])


class NButanolThreshold(db.Model):
    __tablename__ = 'nbutanol_thresholds'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    sniffer_id = db.Column(db.Integer, db.ForeignKey('sniffers.id'), nullable=False)
    test_date = db.Column(db.Date, nullable=False)
    test_type = db.Column(db.String(20), nullable=False,
                          comment='init(初始化)/monthly(月度)/daily(每日准入)')

    gas_concentration = db.Column(db.Float, default=60.0, comment='正丁醇浓度(µmol/mol)')

    result_1 = db.Column(db.Integer, nullable=True, comment='第1次稀释步数')
    result_2 = db.Column(db.Integer, nullable=True)
    result_3 = db.Column(db.Integer, nullable=True)
    avg_threshold = db.Column(db.Float, comment='平均阈值(稀释倍数)')
    std_dev = db.Column(db.Float, comment='标准偏差')
    passed = db.Column(db.Boolean, default=True, comment='是否合格')
    notes = db.Column(db.Text, comment='备注')
    created_at = db.Column(db.DateTime, default=datetime.now)

    sniffer = db.relationship('Sniffer', backref='nbutanol_records')




class AppSetting(db.Model):
    __tablename__ = 'app_settings'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    key = db.Column(db.String(100), unique=True, nullable=False, comment='设置键名')
    value = db.Column(db.Text, nullable=True, comment='设置值')
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    @staticmethod
    def get(key, default=None):
        setting = AppSetting.query.filter_by(key=key).first()
        return setting.value if setting else default

    @staticmethod
    def set(key, value):
        setting = AppSetting.query.filter_by(key=key).first()
        if setting:
            setting.value = value
        else:
            setting = AppSetting(key=key, value=value)
            db.session.add(setting)
        db.session.commit()
        return setting


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, comment='操作用户ID')
    username = db.Column(db.String(50), comment='操作用户名')
    display_name = db.Column(db.String(50), comment='操作用户显示名')
    role = db.Column(db.String(50), comment='当前激活角色')
    action = db.Column(db.String(100), nullable=False, comment='操作类型')
    target = db.Column(db.String(200), comment='操作对象')
    detail = db.Column(db.Text, comment='操作详情')
    ip_address = db.Column(db.String(50), comment='客户端IP')
    client_port = db.Column(db.String(10), comment='客户端端口')
    user_agent = db.Column(db.String(500), comment='客户端UA')
    created_at = db.Column(db.DateTime, default=datetime.now, comment='操作时间')

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'username': self.username,
            'display_name': self.display_name,
            'role': self.role,
            'action': self.action,
            'target': self.target,
            'detail': self.detail,
            'ip_address': self.ip_address,
            'client_port': self.client_port,
            'user_agent': self.user_agent,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M:%S') if self.created_at else ''
        }
