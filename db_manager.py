# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import os
import sqlite3
import math
import statistics
from datetime import datetime, date
from gb_round import gb_round




def _get_conn(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn




class AccountDB:

    DB_NAME = 'account.db'

    @classmethod
    def get_path(cls, instance_dir):
        return os.path.join(instance_dir, cls.DB_NAME)

    @classmethod
    def init_db(cls, instance_dir):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.executescript('''
            CREATE TABLE IF NOT EXISTS accounts (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                username        VARCHAR(50)  NOT NULL UNIQUE,
                display_name    VARCHAR(50)  NOT NULL,
                role            VARCHAR(20)  NOT NULL DEFAULT 'sniffer',
                email           VARCHAR(100),
                phone           VARCHAR(20),
                is_active       BOOLEAN DEFAULT 1,
                last_login      DATETIME,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_account_role ON accounts(role);
            CREATE INDEX IF NOT EXISTS idx_account_active ON accounts(is_active);
        ''')
        conn.commit()
        conn.close()

    @classmethod
    def sync_from_users(cls, instance_dir):
        account_path = cls.get_path(instance_dir)
        experiment_path = os.path.join(instance_dir, 'experiment.db')

        if not os.path.exists(experiment_path):
            experiment_path = os.path.join(instance_dir, 'odor_test.db')
        if not os.path.exists(experiment_path):
            return 0

        conn = _get_conn(account_path)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM accounts")
        if cur.fetchone()[0] > 0:
            conn.close()
            return 0

        exp_conn = sqlite3.connect(experiment_path)
        exp_conn.row_factory = sqlite3.Row
        exp_cur = exp_conn.cursor()
        exp_cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
        if not exp_cur.fetchone():
            exp_conn.close()
            conn.close()
            return 0


        exp_cur.execute("PRAGMA table_info(users)")
        user_cols = {r['name'] for r in exp_cur.fetchall()}
        cols = ['id', 'username', 'display_name', 'role', 'is_active', 'last_login', 'created_at', 'updated_at']
        has_email = 'email' in user_cols
        has_phone = 'phone' in user_cols
        if has_email: cols.insert(4, 'email')
        if has_phone: cols.insert(5 if has_email else 4, 'phone')
        sel_cols = ', '.join(cols)
        exp_cur.execute(f'SELECT {sel_cols} FROM users')
        count = 0
        for r in exp_cur.fetchall():
            vals = [r[c] for c in cols]
            placeholders = ', '.join(['?'] * len(cols))
            cur.execute(
                f'INSERT OR IGNORE INTO accounts ({sel_cols}) VALUES ({placeholders})',
                vals)
            count += 1

        conn.commit()
        conn.close()
        exp_conn.close()
        return count



    @classmethod
    def list_all(cls, instance_dir, role=None, active_only=False):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        conditions = []
        params = []
        if role:
            conditions.append("role = ?")
            params.append(role)
        if active_only:
            conditions.append("is_active = 1")
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        cur.execute(f"SELECT * FROM accounts {where} ORDER BY id", params)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_by_id(cls, instance_dir, account_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def create(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO accounts (username, display_name, role, email, phone,
                                  is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('username'), data.get('display_name'),
              data.get('role', 'sniffer'), data.get('email'),
              data.get('phone'), data.get('is_active', 1), now, now))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def update(cls, instance_dir, account_id, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        allowed = ['username', 'display_name', 'role', 'email', 'phone', 'is_active']
        updates = {k: data[k] for k in allowed if k in data}
        if not updates:
            conn.close()
            return 0
        updates['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        set_clause = ', '.join([f"{k} = ?" for k in updates])
        values = list(updates.values()) + [account_id]
        cur.execute(f"UPDATE accounts SET {set_clause} WHERE id = ?", values)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def delete(cls, instance_dir, account_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def toggle_status(cls, instance_dir, account_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("UPDATE accounts SET is_active = CASE WHEN is_active=1 THEN 0 ELSE 1 END, updated_at = ? WHERE id = ?",
                   (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), account_id))
        conn.commit()
        conn.close()




class PersonnelDB:

    DB_NAME = 'personnel.db'

    @classmethod
    def get_path(cls, instance_dir):
        return os.path.join(instance_dir, cls.DB_NAME)

    @classmethod
    def init_db(cls, instance_dir):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.executescript('''
            CREATE TABLE IF NOT EXISTS personnel (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                name            VARCHAR(50)  NOT NULL,
                code            VARCHAR(20)  NOT NULL UNIQUE,
                birthday        DATE,
                id_card         VARCHAR(18),
                age             INTEGER,
                department      VARCHAR(100),
                position        VARCHAR(50),
                education       VARCHAR(30),
                major           VARCHAR(100),
                title           VARCHAR(50),
                phone           VARCHAR(20),
                email           VARCHAR(100),
                address         VARCHAR(200),
                entry_date      DATE,
                qualification_date DATE,
                photo_path      VARCHAR(500),
                emergency_contact VARCHAR(50),
                emergency_phone VARCHAR(20),
                is_active       BOOLEAN DEFAULT 1,
                notes           TEXT,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS personnel_cert_link (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                personnel_id    INTEGER NOT NULL,
                cert_id         INTEGER NOT NULL,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(personnel_id, cert_id)
            );
        ''')
        conn.commit()
        conn.close()



    @classmethod
    def list_all(cls, instance_dir, active_only=False):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        if active_only:
            cur.execute("SELECT * FROM personnel WHERE is_active = 1 ORDER BY id")
        else:
            cur.execute("SELECT * FROM personnel ORDER BY id")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_by_id(cls, instance_dir, personnel_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM personnel WHERE id = ?", (personnel_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def create(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        fields = ['name', 'code', 'birthday', 'id_card', 'age',
                  'department', 'position', 'education', 'major', 'title',
                  'phone', 'email', 'address', 'entry_date', 'qualification_date',
                  'photo_path', 'emergency_contact', 'emergency_phone',
                  'is_active', 'notes']
        values = {f: data.get(f) for f in fields}
        values['created_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        values['updated_at'] = values['created_at']

        columns = ', '.join(values.keys())
        placeholders = ', '.join(['?' for _ in values])
        cur.execute(f"INSERT INTO personnel ({columns}) VALUES ({placeholders})",
                   list(values.values()))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def update(cls, instance_dir, personnel_id, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        allowed = ['name', 'code', 'birthday', 'id_card', 'age',
                   'department', 'position', 'education', 'major', 'title',
                   'phone', 'email', 'address', 'entry_date', 'qualification_date',
                   'photo_path', 'emergency_contact', 'emergency_phone',
                   'is_active', 'notes']
        updates = {k: data[k] for k in allowed if k in data}
        if not updates:
            conn.close()
            return 0
        updates['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        set_clause = ', '.join([f"{k} = ?" for k in updates])
        values = list(updates.values()) + [personnel_id]
        cur.execute(f"UPDATE personnel SET {set_clause} WHERE id = ?", values)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def delete(cls, instance_dir, personnel_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("DELETE FROM personnel_cert_link WHERE personnel_id = ?", (personnel_id,))
        cur.execute("DELETE FROM personnel WHERE id = ?", (personnel_id,))
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected




class CertificationDB:

    DB_NAME = 'certification.db'

    @classmethod
    def get_path(cls, instance_dir):
        return os.path.join(instance_dir, cls.DB_NAME)

    @classmethod
    def init_db(cls, instance_dir):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.executescript('''
            CREATE TABLE IF NOT EXISTS certifications (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                cert_number     VARCHAR(50) NOT NULL UNIQUE,
                issue_date      DATE NOT NULL,
                expiry_date     DATE NOT NULL,
                status          VARCHAR(20) DEFAULT 'valid',
                issue_by        VARCHAR(100),
                latest_test_id  INTEGER,
                pdf_path        VARCHAR(500),
                source          VARCHAR(20) DEFAULT 'manual',
                notes           TEXT,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS nbutanol_thresholds (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                test_date       DATE NOT NULL,
                test_type       VARCHAR(20) NOT NULL,
                gas_concentration FLOAT DEFAULT 60.0,
                result_1        INTEGER,
                result_2        INTEGER,
                result_3        INTEGER,
                avg_threshold   FLOAT,
                std_dev         FLOAT,
                passed          BOOLEAN DEFAULT 1,
                notes           TEXT,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS olfactory_tests (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                test_user_id    INTEGER,
                test_date       DATE NOT NULL,
                test_round      INTEGER DEFAULT 1,
                age             INTEGER,
                health_status   VARCHAR(50),
                phase           VARCHAR(20) DEFAULT 'config',
                passed          BOOLEAN DEFAULT 0,
                correct_config_json TEXT,
                operator_id     INTEGER,
                notes           TEXT,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at    DATETIME
            );

            CREATE TABLE IF NOT EXISTS olfactory_answers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                test_id         INTEGER NOT NULL,
                sniffer_id      INTEGER NOT NULL,
                odorant_key     VARCHAR(50) NOT NULL,
                presented_bag   VARCHAR(2) NOT NULL,
                selected_bag    VARCHAR(2),
                is_correct      BOOLEAN,
                answered_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
                bag_a_label     VARCHAR(50),
                bag_b_label     VARCHAR(50),
                bag_c_label     VARCHAR(50)
            );

            CREATE TABLE IF NOT EXISTS test_attempts (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                test_id         INTEGER NOT NULL,
                attempt_number  INTEGER DEFAULT 1,
                answers_json    TEXT,
                methyl_cyclopentanone_selected  VARCHAR(20),
                beta_phenylethanol_selected     VARCHAR(20),
                gamma_undecalactone_selected    VARCHAR(20),
                beta_methylindole_selected      VARCHAR(20),
                isovaleric_acid_selected        VARCHAR(20),
                methyl_cyclopentanone_result    VARCHAR(10),
                beta_phenylethanol_result       VARCHAR(10),
                gamma_undecalactone_result      VARCHAR(10),
                beta_methylindole_result        VARCHAR(10),
                isovaleric_acid_result          VARCHAR(10),
                passed          BOOLEAN DEFAULT 0,
                submitted_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
                created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_cert_sniffer ON certifications(sniffer_id);
            CREATE INDEX IF NOT EXISTS idx_cert_status ON certifications(status);
            CREATE INDEX IF NOT EXISTS idx_nb_sniffer ON nbutanol_thresholds(sniffer_id);
            CREATE INDEX IF NOT EXISTS idx_olf_test_sniffer ON olfactory_tests(sniffer_id);
            CREATE INDEX IF NOT EXISTS idx_olf_ans_test ON olfactory_answers(test_id);
            CREATE INDEX IF NOT EXISTS idx_att_test ON test_attempts(test_id);
        ''')
        conn.commit()
        conn.close()



    @classmethod
    def list_certs(cls, instance_dir, status=None):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        if status:
            cur.execute("SELECT * FROM certifications WHERE status = ? ORDER BY id DESC", (status,))
        else:
            cur.execute("SELECT * FROM certifications ORDER BY id DESC")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_cert_by_id(cls, instance_dir, cert_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM certifications WHERE id = ?", (cert_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def create_cert(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO certifications
                (sniffer_id, cert_number, issue_date, expiry_date, status,
                 issue_by, latest_test_id, pdf_path, source, notes,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('sniffer_id'), data.get('cert_number'),
              data.get('issue_date'), data.get('expiry_date'),
              data.get('status', 'valid'), data.get('issue_by'),
              data.get('latest_test_id'), data.get('pdf_path'),
              data.get('source', 'manual'), data.get('notes'), now, now))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def update_cert(cls, instance_dir, cert_id, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        allowed = ['cert_number', 'issue_date', 'expiry_date', 'status',
                   'issue_by', 'latest_test_id', 'pdf_path', 'source', 'notes']
        updates = {k: data[k] for k in allowed if k in data}
        if not updates:
            conn.close()
            return 0
        updates['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        set_clause = ', '.join([f"{k} = ?" for k in updates])
        values = list(updates.values()) + [cert_id]
        cur.execute(f"UPDATE certifications SET {set_clause} WHERE id = ?", values)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def revoke_cert(cls, instance_dir, cert_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("UPDATE certifications SET status = 'revoked', updated_at = ? WHERE id = ?",
                   (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), cert_id))
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def list_nbutanol(cls, instance_dir, sniffer_id=None):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        if sniffer_id:
            cur.execute("SELECT * FROM nbutanol_thresholds WHERE sniffer_id = ? ORDER BY test_date DESC",
                       (sniffer_id,))
        else:
            cur.execute("SELECT * FROM nbutanol_thresholds ORDER BY test_date DESC")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def create_nbutanol(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        avg = data.get('avg_threshold')
        if avg is None and data.get('result_1') is not None:
            results = [data.get('result_1'), data.get('result_2'), data.get('result_3')]
            valid = [r for r in results if r is not None]
            if valid:
                avg = sum(valid) / len(valid)
        std = data.get('std_dev')
        if std is None and data.get('result_1') is not None:
            results = [data.get('result_1'), data.get('result_2'), data.get('result_3')]
            valid = [r for r in results if r is not None]
            try:
                std = statistics.stdev(valid) if len(valid) > 1 else 0
            except:
                std = 0
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO nbutanol_thresholds
                (sniffer_id, test_date, test_type, gas_concentration,
                 result_1, result_2, result_3, avg_threshold, std_dev, passed, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('sniffer_id'), data.get('test_date'), data.get('test_type', 'daily'),
              data.get('gas_concentration', 60.0), data.get('result_1'), data.get('result_2'),
              data.get('result_3'), avg, std, data.get('passed', 1),
              data.get('notes'), now))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def update_nbutanol(cls, instance_dir, nbid, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        allowed = ['test_date', 'test_type', 'gas_concentration',
                   'result_1', 'result_2', 'result_3', 'avg_threshold',
                   'std_dev', 'passed', 'notes']
        updates = {k: data[k] for k in allowed if k in data}
        if not updates:
            conn.close()
            return 0
        set_clause = ', '.join([f"{k} = ?" for k in updates])
        values = list(updates.values()) + [nbid]
        cur.execute(f"UPDATE nbutanol_thresholds SET {set_clause} WHERE id = ?", values)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def delete_nbutanol(cls, instance_dir, nbid):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("DELETE FROM nbutanol_thresholds WHERE id = ?", (nbid,))
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def get_nbutanol_stats(cls, instance_dir, sniffer_id, limit=10):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM nbutanol_thresholds WHERE sniffer_id = ? ORDER BY test_date DESC LIMIT ?",
            (sniffer_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()

        if not rows:
            return {'count': 0, 'avg_threshold': None, 'std_dev': None,
                    'compliance': False, 'records': []}

        thresholds = [r['avg_threshold'] for r in rows if r.get('avg_threshold') is not None]
        avg = statistics.mean(thresholds) if thresholds else None

        std_val = statistics.stdev(thresholds) if len(thresholds) > 1 else 0
        antilog = math.pow(10, std_val) if thresholds else 999


        compliance = (avg is not None and 20 <= avg <= 80 and antilog <= 2.3)

        return {
            'count': len(rows),
            'record_count': len(thresholds),
            'avg_threshold': gb_round(avg, 2) if avg else None,
            'std_dev': gb_round(std_val, 4) if std_val else None,
            'antilog_std': gb_round(antilog, 2),
            'compliance': compliance,
            'records': rows
        }

    @classmethod
    def get_cert_by_sniffer(cls, instance_dir, sniffer_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM certifications WHERE sniffer_id = ? ORDER BY id DESC LIMIT 1",
                   (sniffer_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None



    @classmethod
    def list_tests(cls, instance_dir, limit=50):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM olfactory_tests ORDER BY created_at DESC LIMIT ?", (limit,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def list_tests_by_sniffer(cls, instance_dir, sniffer_id, limit=50):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM olfactory_tests WHERE sniffer_id = ? ORDER BY created_at DESC LIMIT ?",
                   (sniffer_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_test_by_id(cls, instance_dir, test_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM olfactory_tests WHERE id = ?", (test_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def create_test(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO olfactory_tests
                (sniffer_id, test_user_id, test_date, test_round, age,
                 health_status, phase, operator_id, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('sniffer_id'), data.get('test_user_id'),
              data.get('test_date', date.today().isoformat()),
              data.get('test_round', 1), data.get('age'),
              data.get('health_status'), data.get('phase', 'config'),
              data.get('operator_id'), data.get('notes'), now))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def update_test(cls, instance_dir, test_id, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        allowed = ['phase', 'passed', 'correct_config_json', 'notes', 'completed_at']
        updates = {k: data[k] for k in allowed if k in data}
        if not updates:
            conn.close()
            return 0
        set_clause = ', '.join([f"{k} = ?" for k in updates])
        values = list(updates.values()) + [test_id]
        cur.execute(f"UPDATE olfactory_tests SET {set_clause} WHERE id = ?", values)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return affected

    @classmethod
    def get_test_by_user_sniffer(cls, instance_dir, test_user_id, sniffer_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM olfactory_tests
            WHERE test_user_id = ? AND sniffer_id = ? AND phase IN ('config', 'testing')
            ORDER BY created_at DESC LIMIT 1
        ''', (test_user_id, sniffer_id))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def count_tests_by_user(cls, instance_dir, test_user_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) as cnt FROM olfactory_tests WHERE test_user_id = ?", (test_user_id,))
        row = cur.fetchone()
        conn.close()
        return row['cnt'] if row else 0



    @classmethod
    def create_answer(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            INSERT INTO olfactory_answers
                (test_id, sniffer_id, odorant_key, presented_bag, selected_bag,
                 is_correct, bag_a_label, bag_b_label, bag_c_label, answered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('test_id'), data.get('sniffer_id'),
              data.get('odorant_key'), data.get('presented_bag'),
              data.get('selected_bag'), data.get('is_correct'),
              data.get('bag_a_label'), data.get('bag_b_label'),
              data.get('bag_c_label'),
              data.get('answered_at', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def list_answers(cls, instance_dir, test_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM olfactory_answers WHERE test_id = ? ORDER BY answered_at", (test_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def count_answers(cls, instance_dir, test_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) as cnt FROM olfactory_answers WHERE test_id = ?", (test_id,))
        row = cur.fetchone()
        conn.close()
        return row['cnt'] if row else 0



    @classmethod
    def create_attempt(cls, instance_dir, data):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO test_attempts
                (test_id, attempt_number, answers_json,
                 methyl_cyclopentanone_selected, beta_phenylethanol_selected,
                 gamma_undecalactone_selected, beta_methylindole_selected,
                 isovaleric_acid_selected,
                 methyl_cyclopentanone_result, beta_phenylethanol_result,
                 gamma_undecalactone_result, beta_methylindole_result,
                 isovaleric_acid_result,
                 passed, submitted_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (data.get('test_id'), data.get('attempt_number', 1),
              data.get('answers_json'),
              data.get('methyl_cyclopentanone_selected'),
              data.get('beta_phenylethanol_selected'),
              data.get('gamma_undecalactone_selected'),
              data.get('beta_methylindole_selected'),
              data.get('isovaleric_acid_selected'),
              data.get('methyl_cyclopentanone_result'),
              data.get('beta_phenylethanol_result'),
              data.get('gamma_undecalactone_result'),
              data.get('beta_methylindole_result'),
              data.get('isovaleric_acid_result'),
              data.get('passed', False),
              now, now))
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    @classmethod
    def get_latest_attempt(cls, instance_dir, test_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM test_attempts WHERE test_id = ? ORDER BY created_at DESC LIMIT 1", (test_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None



    @classmethod
    def init_threshold_tables(cls, instance_dir):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.executescript('''
            CREATE TABLE IF NOT EXISTS threshold_experiments (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                day_number      INTEGER NOT NULL DEFAULT 1,
                experiment_number INTEGER NOT NULL DEFAULT 1,
                round_month     VARCHAR(7) NOT NULL DEFAULT '',
                experiment_type VARCHAR(10) NOT NULL DEFAULT 'init',
                status          VARCHAR(20) DEFAULT 'pending_push',
                personal_threshold FLOAT,
                correct_max_dilution INTEGER,
                wrong_first_dilution INTEGER,
                operator_id     INTEGER,
                pushed          INTEGER DEFAULT 0,
                start_time      DATETIME,
                end_time        DATETIME,
                created_at      DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS threshold_answers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id   INTEGER NOT NULL,
                dilution_factor INTEGER NOT NULL,
                correct_bag     VARCHAR(2) NOT NULL,
                selected_bag    VARCHAR(2),
                is_correct      BOOLEAN,
                answered_at     DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS threshold_bag_prefill (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id   INTEGER NOT NULL,
                dilution_factor INTEGER NOT NULL,
                correct_bag     VARCHAR(2) NOT NULL,
                UNIQUE(experiment_id, dilution_factor)
            );

            CREATE TABLE IF NOT EXISTS b4_evaluation_records (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                select_exp_id   INTEGER NOT NULL,
                xi_values       TEXT NOT NULL,
                xi_count        INTEGER NOT NULL,
                mean_val        REAL NOT NULL,
                std_dev         REAL NOT NULL,
                antilog_std     REAL NOT NULL,
                qualified       BOOLEAN NOT NULL,
                criterion       VARCHAR(20) NOT NULL DEFAULT '10^S <= 2.3',
                detail          TEXT,
                created_at      DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_th_exp_sniffer ON threshold_experiments(sniffer_id);
            CREATE INDEX IF NOT EXISTS idx_th_ans_exp ON threshold_answers(experiment_id);
            CREATE INDEX IF NOT EXISTS idx_th_prefill_exp ON threshold_bag_prefill(experiment_id);
        ''')

        try:
            cur.execute("ALTER TABLE threshold_experiments ADD COLUMN day_number INTEGER NOT NULL DEFAULT 1")
        except: pass
        try:
            cur.execute("ALTER TABLE threshold_experiments ADD COLUMN experiment_number INTEGER NOT NULL DEFAULT 1")
        except: pass
        try:
            cur.execute("ALTER TABLE threshold_experiments ADD COLUMN round_month VARCHAR(7) NOT NULL DEFAULT ''")
        except: pass
        try:
            cur.execute("ALTER TABLE threshold_experiments ADD COLUMN experiment_type VARCHAR(10) NOT NULL DEFAULT 'init'")
        except: pass
        try:
            cur.execute("ALTER TABLE threshold_experiments ADD COLUMN batch_number INTEGER NOT NULL DEFAULT 1")
        except: pass
        conn.commit()
        conn.close()

    @classmethod
    def get_threshold_status(cls, instance_dir, sniffer_id):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        now = datetime.now()
        current_month = now.strftime('%Y-%m')


        cur.execute(
            "SELECT COUNT(*) as cnt FROM threshold_experiments WHERE sniffer_id = ? AND experiment_type = 'init' AND status = 'completed'",
            (sniffer_id,))
        init_completed_count = cur.fetchone()['cnt']


        init_all_done = init_completed_count >= 9


        cur.execute(
            "SELECT * FROM threshold_experiments WHERE sniffer_id = ? AND round_month = ? AND status = 'completed' ORDER BY day_number, experiment_number",
            (sniffer_id, current_month))
        month_completed = [dict(r) for r in cur.fetchall()]


        cur.execute(
            "SELECT * FROM threshold_experiments WHERE sniffer_id = ? AND round_month = ? AND experiment_type != 'select' AND status IN ('in_progress','pending_push','pending_config') ORDER BY created_at DESC LIMIT 1",
            (sniffer_id, current_month))
        current_exp = cur.fetchone()
        current_exp = dict(current_exp) if current_exp else None


        cur.execute(
            "SELECT * FROM threshold_experiments WHERE sniffer_id = ? AND round_month = ? AND experiment_type != 'select' ORDER BY day_number, experiment_number",
            (sniffer_id, current_month))
        month_all = [dict(r) for r in cur.fetchall()]


        cur.execute(
            "SELECT * FROM threshold_experiments WHERE sniffer_id = ? AND experiment_type != 'select' AND status = 'completed' ORDER BY created_at DESC",
            (sniffer_id,))
        all_completed = [dict(r) for r in cur.fetchall()]

        conn.close()


        grid = {}
        for d in range(1, 4):
            for e in range(1, 4):
                key = f'd{d}_e{e}'
                grid[key] = None
        for exp in month_all:
            if exp.get('experiment_type', 'init') == 'init':
                key = f'd{exp.get("day_number",1)}_e{exp.get("experiment_number",1)}'
                grid[key] = exp['status']


        next_day, next_exp_num = cls._find_next_slot(grid)


        month_all_done = init_all_done or len([e for e in month_completed if e.get('experiment_type', 'init') == 'init']) >= 9


        maintain_this_month = len([e for e in month_completed if e.get('experiment_type', 'init') == 'maintain'])
        next_maintain_seq = maintain_this_month + 1

        return {
            'sniffer_id': sniffer_id,
            'current_month': current_month,
            'mode': 'maintain' if init_all_done else 'init',
            'init_completed_count': init_completed_count,
            'init_all_done': init_all_done,
            'month_completed': len(month_completed),
            'month_total': 9,
            'month_all_done': month_all_done,
            'next_day': next_day,
            'next_experiment': next_exp_num,
            'has_in_progress': current_exp is not None,
            'current_exp': current_exp,
            'grid': grid,
            'month_completed_list': month_completed,
            'all_completed': all_completed,
            'maintain_this_month': maintain_this_month,
            'next_maintain_seq': next_maintain_seq,
        }

    @classmethod
    def _find_next_slot(cls, grid):
        for d in range(1, 4):
            for e in range(1, 4):
                key = f'd{d}_e{e}'
                if grid.get(key) is None:
                    return d, e
        return None, None




    THRESHOLD_DILUTION_SEQ = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]

    @classmethod
    def operator_create_threshold_experiment(cls, instance_dir, sniffer_id, operator_id, bag_config,
                                               day_number=1, experiment_number=1):
        cls.init_threshold_tables(instance_dir)
        status = cls.get_threshold_status(instance_dir, sniffer_id)
        if status['has_in_progress']:
            return {'success': False, 'error': '该嗅辨员有未完成的实验，请先完成'}
        if status['month_all_done']:
            return {'success': False, 'error': '本月3日3次实验已全部完成，请下个月再进行'}

        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        current_month = datetime.now().strftime('%Y-%m')
        cur.execute('''
            INSERT INTO threshold_experiments (sniffer_id, day_number, experiment_number, round_month, status, operator_id, pushed, start_time, created_at)
            VALUES (?, ?, ?, ?, 'pending_push', ?, 0, ?, ?)
        ''', (sniffer_id, day_number, experiment_number, current_month, operator_id, now, now))
        conn.commit()
        exp_id = cur.lastrowid

        for dilution, bag in bag_config.items():
            cur.execute('INSERT OR REPLACE INTO threshold_bag_prefill (experiment_id, dilution_factor, correct_bag) VALUES (?,?,?)',
                       (exp_id, int(dilution), bag.upper()))
        conn.commit()
        conn.close()
        return {'success': True, 'experiment_id': exp_id, 'day_number': day_number,
                'experiment_number': experiment_number, 'bag_config': bag_config}

    @classmethod
    def operator_create_threshold_experiment_step(cls, instance_dir, sniffer_id, operator_id,
                                                    day_number=1, experiment_number=1, experiment_type='init'):
        cls.init_threshold_tables(instance_dir)
        status = cls.get_threshold_status(instance_dir, sniffer_id)
        if status['has_in_progress']:
            return {'success': False, 'error': '该嗅辨员有未完成的实验，请先完成或等待其结束'}

        if experiment_type == 'init':
            if status['init_all_done']:
                return {'success': False, 'error': '9次初始登记已全部完成，请使用日常管理模式'}
            grid = status['grid']
            key = f'd{day_number}_e{experiment_number}'
            if grid.get(key) is not None:
                return {'success': False, 'error': f'第{day_number}天第{experiment_number}次已有实验记录，不能重复创建'}

            if day_number < 1 or day_number > 3 or experiment_number < 1 or experiment_number > 3:
                return {'success': False, 'error': '初始登记模式下，天数(1-3)和次数(1-3)必须在范围内'}
        elif experiment_type == 'select':

            day_number = 1
            if experiment_number < 1:
                return {'success': False, 'error': '选取实验次数必须大于0'}
        else:

            day_number = 0
            if experiment_number < 1:
                return {'success': False, 'error': '日常管理模式下，次数必须大于0'}

        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        current_month = datetime.now().strftime('%Y-%m')


        batch_number = 1
        if experiment_type == 'maintain':
            cur.execute(
                """SELECT experiment_number, batch_number FROM threshold_experiments
                   WHERE sniffer_id=? AND round_month=? AND experiment_type='maintain'
                   ORDER BY created_at DESC LIMIT 1""",
                (sniffer_id, current_month))
            last = cur.fetchone()
            if last:
                if last['experiment_number'] >= 3:

                    batch_number = (last['batch_number'] or 1) + 1
                else:

                    batch_number = last['batch_number'] or 1

        cur.execute('''
            INSERT INTO threshold_experiments (sniffer_id, day_number, experiment_number, round_month, experiment_type, batch_number, status, operator_id, pushed, start_time, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending_config', ?, 0, ?, ?)
        ''', (sniffer_id, day_number, experiment_number, current_month, experiment_type, batch_number, operator_id, now, now))
        conn.commit()
        exp_id = cur.lastrowid
        conn.close()
        return {'success': True, 'experiment_id': exp_id, 'day_number': day_number,
                'experiment_number': experiment_number, 'experiment_type': experiment_type}

    @classmethod
    def configure_dilution_step(cls, instance_dir, exp_id, dilution_factor, correct_bag):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        exp = cur.fetchone()
        if not exp:
            conn.close()
            return {'success': False, 'error': '实验不存在'}
        exp = dict(exp)
        if exp['status'] == 'completed':
            conn.close()
            return {'success': False, 'error': '实验已结束，无法继续配置'}


        cur.execute('INSERT OR REPLACE INTO threshold_bag_prefill (experiment_id, dilution_factor, correct_bag) VALUES (?,?,?)',
                   (exp_id, int(dilution_factor), correct_bag.upper()))


        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            UPDATE threshold_experiments
            SET status = 'in_progress', pushed = 1, start_time = COALESCE(start_time, ?)
            WHERE id = ?
        ''', (now, exp_id))
        conn.commit()
        conn.close()
        return {'success': True, 'experiment_id': exp_id, 'dilution_factor': dilution_factor,
                'correct_bag': correct_bag.upper()}

    @classmethod
    def get_threshold_config_status(cls, instance_dir, exp_id):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        exp = cur.fetchone()
        if not exp:
            conn.close()
            return None
        exp = dict(exp)


        cur.execute("SELECT dilution_factor, correct_bag FROM threshold_bag_prefill WHERE experiment_id = ? ORDER BY dilution_factor", (exp_id,))
        configured = {r['dilution_factor']: r['correct_bag'] for r in [dict(r) for r in cur.fetchall()]}


        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
        answers = [dict(r) for r in cur.fetchall()]
        answered_dils = {a['dilution_factor'] for a in answers}


        next_to_configure = None
        for d in cls.THRESHOLD_DILUTION_SEQ:
            if d not in configured:
                next_to_configure = d
                break


        next_pending_answer = None
        for d in cls.THRESHOLD_DILUTION_SEQ:
            if d in configured and d not in answered_dils:
                next_pending_answer = d
                break


        last_correct = None
        for a in reversed(answers):
            if a['is_correct']:
                last_correct = a['dilution_factor']
                break

        conn.close()

        is_completed = exp['status'] == 'completed'
        is_waiting_config = (not is_completed and next_to_configure is not None and next_pending_answer is None)
        is_waiting_answer = (not is_completed and next_pending_answer is not None)

        return {
            'experiment': exp,
            'configured_dilutions': configured,
            'answers': answers,
            'next_to_configure': next_to_configure,
            'next_pending_answer': next_pending_answer,
            'last_correct': last_correct,
            'is_waiting_config': is_waiting_config,
            'is_waiting_answer': is_waiting_answer,
            'is_completed': is_completed,
            'total_configured': len(configured),
            'total_answered': len(answers),
            'all_configured': next_to_configure is None,
            'dilution_sequence': cls.THRESHOLD_DILUTION_SEQ,
        }

    @classmethod
    def push_threshold_experiment(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            UPDATE threshold_experiments
            SET status = 'in_progress', pushed = 1, start_time = ?
            WHERE id = ? AND status = 'pending_push'
        ''', (now, exp_id))
        conn.commit()
        affected = cur.rowcount
        conn.close()
        return {'success': affected > 0, 'experiment_id': exp_id, 'pushed': affected > 0}

    @classmethod
    def get_threshold_bag_config(cls, instance_dir, exp_id, dilution_factor=None):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        if dilution_factor:
            cur.execute(
                "SELECT * FROM threshold_bag_prefill WHERE experiment_id = ? AND dilution_factor = ?",
                (exp_id, dilution_factor))
            row = cur.fetchone()
            conn.close()
            return dict(row)['correct_bag'] if row else None
        else:
            cur.execute(
                "SELECT dilution_factor, correct_bag FROM threshold_bag_prefill WHERE experiment_id = ? ORDER BY dilution_factor",
                (exp_id,))
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return {r['dilution_factor']: r['correct_bag'] for r in rows}

    @classmethod
    def get_sniffer_threshold_experiments(cls, instance_dir, sniffer_id):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM threshold_experiments
            WHERE sniffer_id = ? AND pushed = 1 AND status IN ('in_progress', 'pending_push')
            ORDER BY created_at DESC
        ''', (sniffer_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_operator_threshold_experiments(cls, instance_dir, operator_id):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM threshold_experiments
            WHERE operator_id = ?
            ORDER BY created_at DESC
        ''', (operator_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_threshold_experiment(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def get_threshold_answers(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def submit_threshold_answer(cls, instance_dir, exp_id, dilution_factor, selected_bag):
        real_correct_bag = cls.get_threshold_bag_config(instance_dir, exp_id, dilution_factor)
        if not real_correct_bag:
            return {'success': False, 'error': '未找到该稀释倍数的预设答案'}

        is_correct = (selected_bag == real_correct_bag)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('INSERT INTO threshold_answers (experiment_id, dilution_factor, correct_bag, selected_bag, is_correct, answered_at) VALUES (?,?,?,?,?,?)',
                   (exp_id, dilution_factor, real_correct_bag, selected_bag, is_correct, now))
        conn.commit()

        experiment_finished = False
        personal_threshold = None
        if not is_correct:
            cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
            all_answers = [dict(r) for r in cur.fetchall()]
            correct_dils = [a['dilution_factor'] for a in all_answers if a['is_correct']]
            wrong_dil = dilution_factor
            if correct_dils:
                a1, a2 = max(correct_dils), wrong_dil
            else:

                a1, a2 = dilution_factor / 3, dilution_factor
            xi = gb_round((math.log10(a1) + math.log10(a2)) / 2, 6)
            personal_threshold = xi
            cur.execute('UPDATE threshold_experiments SET status=?, personal_threshold=?, correct_max_dilution=?, wrong_first_dilution=?, end_time=? WHERE id=?',
                       ('completed', xi, max(correct_dils) if correct_dils else None, wrong_dil, now, exp_id))
            experiment_finished = True

        conn.commit()
        conn.close()
        return {'success': True, 'is_correct': is_correct, 'experiment_finished': experiment_finished,
                'correct_bag': real_correct_bag, 'personal_threshold': personal_threshold}

    @classmethod
    def finish_threshold_experiment(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor DESC", (exp_id,))
        all_answers = [dict(r) for r in cur.fetchall()]
        correct_dils = [a['dilution_factor'] for a in all_answers if a['is_correct']]
        if correct_dils:
            a1 = max(correct_dils)
            xi = gb_round((math.log10(a1) + math.log10(a1 * 3)) / 2, 6)
        else:
            xi = None
            a1 = None
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('UPDATE threshold_experiments SET status=?, personal_threshold=?, correct_max_dilution=?, wrong_first_dilution=NULL, end_time=? WHERE id=?',
                   ('completed', xi, a1, now, exp_id))
        conn.commit()
        conn.close()
        return {'success': True, 'personal_threshold': xi}

    @classmethod
    def get_all_sniffers_threshold_status(cls, instance_dir, certified_sniffers):
        cls.init_threshold_tables(instance_dir)
        results = []
        current_month = datetime.now().strftime('%Y-%m')
        for sniffer in certified_sniffers:
            sid = sniffer['sniffer_id']
            status = cls.get_threshold_status(instance_dir, sid)
            results.append({
                'sniffer_id': sid,
                'display_name': sniffer.get('display_name', ''),
                'cert_number': sniffer.get('cert_number', ''),
                'personnel': sniffer.get('personnel'),
                'mode': status.get('mode', 'init'),
                'init_all_done': status.get('init_all_done', False),
                'month_completed': status['month_completed'],
                'month_total': 9,
                'month_all_done': status['month_all_done'],
                'has_in_progress': status['has_in_progress'],
                'current_exp': status['current_exp'],
                'next_day': status['next_day'],
                'next_experiment': status['next_experiment'],
                'grid': status['grid'],
                'current_month': current_month,
                'maintain_this_month': status.get('maintain_this_month', 0),
                'next_maintain_seq': status.get('next_maintain_seq', 1),
            })
        return results

    @classmethod
    def get_threshold_summary(cls, instance_dir, sniffer_id):
        cls.init_threshold_tables(instance_dir)
        status = cls.get_threshold_status(instance_dir, sniffer_id)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        cur.execute("SELECT * FROM threshold_experiments WHERE sniffer_id=? AND experiment_type != 'select' ORDER BY created_at DESC", (sniffer_id,))
        all_exps = [dict(r) for r in cur.fetchall()]
        completed = [e for e in all_exps if e['status'] == 'completed']
        thresholds = [e['personal_threshold'] for e in completed if e.get('personal_threshold') is not None]
        conn.close()
        return {
            'sniffer_id': sniffer_id,
            'all_experiments': all_exps,
            'completed_experiments': completed,
            'thresholds': thresholds,
            'avg_threshold': gb_round(sum(thresholds) / len(thresholds), 2) if thresholds else None,
            'progress': status,
            'grid': status.get('grid'),
            'mode': status.get('mode', 'init'),
            'init_all_done': status.get('init_all_done', False),
            'month_all_done': status.get('month_all_done'),
            'current_month': status.get('current_month'),
        }

    @classmethod
    def void_maintain_experiments(cls, instance_dir, sniffer_id):
        cls.init_threshold_tables(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        current_month = datetime.now().strftime('%Y-%m')

        try:

            cur.execute(
                """SELECT batch_number FROM threshold_experiments
                   WHERE sniffer_id = ? AND round_month = ? AND experiment_type = 'maintain'
                   ORDER BY created_at DESC LIMIT 1""",
                (sniffer_id, current_month))
            last_row = cur.fetchone()
            if not last_row:
                conn.close()
                return {'success': False, 'error': '该嗅辨员当月无日常管理实验'}
            current_batch = last_row['batch_number'] or 1


            cur.execute(
                """SELECT id, status, experiment_number FROM threshold_experiments
                   WHERE sniffer_id = ? AND round_month = ? AND experiment_type = 'maintain'
                   AND batch_number = ?""",
                (sniffer_id, current_month, current_batch))
            batch_exps = [dict(r) for r in cur.fetchall()]


            completed_in_batch = [e for e in batch_exps if e['status'] == 'completed']
            if len(completed_in_batch) >= 3:
                conn.close()
                return {'success': False, 'error': '当前轮次3次实验已全部完成，不能废止。如需继续请使用"再次进行日常管理"开启新轮次'}


            pending_exps = [e for e in batch_exps if e['status'] in ('pending_config', 'pending_push', 'in_progress')]
            deleted_count = 0
            for exp in pending_exps:
                exp_id = exp['id']
                cur.execute("DELETE FROM threshold_answers WHERE experiment_id = ?", (exp_id,))
                cur.execute("DELETE FROM threshold_bag_prefill WHERE experiment_id = ?", (exp_id,))
                cur.execute("DELETE FROM threshold_experiments WHERE id = ?", (exp_id,))
                deleted_count += 1


            cur.execute(
                """UPDATE threshold_experiments
                   SET status = 'voided'
                   WHERE sniffer_id = ? AND round_month = ? AND experiment_type = 'maintain'
                   AND batch_number = ? AND status = 'completed'""",
                (sniffer_id, current_month, current_batch))
            voided_count = cur.rowcount

            conn.commit()
            conn.close()
            return {
                'success': True,
                'deleted_count': deleted_count,
                'voided_count': voided_count,
                'message': f'已删除 {deleted_count} 个进行中实验，当前轮次废止 {voided_count} 个已完成实验'
            }
        except Exception as e:
            conn.rollback()
            conn.close()
            return {'success': False, 'error': str(e)}



    @classmethod
    def save_b4_evaluation_record(cls, instance_dir, sniffer_id, select_exp_id,
                                   xi_values, xi_count, mean_val, std_dev,
                                   antilog_std, qualified, criterion, detail):
        cls.init_threshold_tables(instance_dir)
        import json as _json
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        cur.execute(
            'SELECT id FROM b4_evaluation_records WHERE sniffer_id = ? AND select_exp_id = ?',
            (sniffer_id, select_exp_id))
        existing = cur.fetchone()
        if existing:
            conn.close()
            return {'success': True, 'record_id': existing['id'], 'skipped': True}
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO b4_evaluation_records (sniffer_id, select_exp_id, xi_values, xi_count,
                mean_val, std_dev, antilog_std, qualified, criterion, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (sniffer_id, select_exp_id, _json.dumps(xi_values), xi_count,
              mean_val, std_dev, antilog_std, 1 if qualified else 0, criterion, detail, now))
        conn.commit()
        record_id = cur.lastrowid
        conn.close()
        return {'success': True, 'record_id': record_id}

    @classmethod
    def get_b4_evaluation_records(cls, instance_dir, sniffer_id):
        cls.init_threshold_tables(instance_dir)
        import json as _json
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM b4_evaluation_records
            WHERE sniffer_id = ?
            ORDER BY created_at DESC
        ''', (sniffer_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        for r in rows:
            try:
                r['xi_values'] = _json.loads(r['xi_values'])
            except:
                pass
        return rows




class SelectExperimentDB:

    DB_NAME = 'select_experiment.db'
    THRESHOLD_DILUTION_SEQ = [10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000]

    @classmethod
    def get_path(cls, instance_dir):
        return os.path.join(instance_dir, cls.DB_NAME)

    @classmethod
    def init_db(cls, instance_dir):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.executescript('''
            CREATE TABLE IF NOT EXISTS threshold_experiments (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                day_number      INTEGER NOT NULL DEFAULT 1,
                experiment_number INTEGER NOT NULL DEFAULT 1,
                round_month     VARCHAR(7) NOT NULL DEFAULT '',
                experiment_type VARCHAR(10) NOT NULL DEFAULT 'select',
                status          VARCHAR(20) DEFAULT 'pending_config',
                personal_threshold FLOAT,
                correct_max_dilution INTEGER,
                wrong_first_dilution INTEGER,
                operator_id     INTEGER,
                pushed          INTEGER DEFAULT 0,
                batch_number    INTEGER NOT NULL DEFAULT 1,
                start_time      DATETIME,
                end_time        DATETIME,
                created_at      DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS threshold_answers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id   INTEGER NOT NULL,
                dilution_factor INTEGER NOT NULL,
                correct_bag     VARCHAR(2) NOT NULL,
                selected_bag    VARCHAR(2),
                is_correct      BOOLEAN,
                answered_at     DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS threshold_bag_prefill (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id   INTEGER NOT NULL,
                dilution_factor INTEGER NOT NULL,
                correct_bag     VARCHAR(2) NOT NULL,
                UNIQUE(experiment_id, dilution_factor)
            );

            CREATE TABLE IF NOT EXISTS b4_evaluation_records (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                sniffer_id      INTEGER NOT NULL,
                select_exp_id   INTEGER NOT NULL,
                xi_values       TEXT NOT NULL,
                xi_count        INTEGER NOT NULL,
                mean_val        REAL NOT NULL,
                std_dev         REAL NOT NULL,
                antilog_std     REAL NOT NULL,
                qualified       BOOLEAN NOT NULL,
                criterion       VARCHAR(20) NOT NULL DEFAULT '10^S <= 2.3',
                detail          TEXT,
                created_at      DATETIME DEFAULT (datetime('now','localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_sel_exp_sniffer ON threshold_experiments(sniffer_id);
            CREATE INDEX IF NOT EXISTS idx_sel_ans_exp ON threshold_answers(experiment_id);
            CREATE INDEX IF NOT EXISTS idx_sel_prefill_exp ON threshold_bag_prefill(experiment_id);
        ''')
        conn.commit()
        conn.close()

    @classmethod
    def get_threshold_status(cls, instance_dir, sniffer_id):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now()
        current_month = now.strftime('%Y-%m')

        cur.execute(
            "SELECT COUNT(*) as cnt FROM threshold_experiments WHERE sniffer_id = ? AND status = 'completed'",
            (sniffer_id,))
        completed_count = cur.fetchone()['cnt']

        cur.execute(
            """SELECT * FROM threshold_experiments WHERE sniffer_id = ?
               AND status IN ('in_progress','pending_push','pending_config')
               ORDER BY created_at DESC LIMIT 1""",
            (sniffer_id,))
        current_exp = cur.fetchone()
        current_exp = dict(current_exp) if current_exp else None

        cur.execute(
            "SELECT * FROM threshold_experiments WHERE sniffer_id = ? ORDER BY created_at DESC",
            (sniffer_id,))
        all_exps = [dict(r) for r in cur.fetchall()]


        latest_exp = all_exps[0] if all_exps else None

        conn.close()

        return {
            'sniffer_id': sniffer_id,
            'current_month': current_month,
            'completed_count': completed_count,
            'has_in_progress': current_exp is not None,
            'current_exp': current_exp,
            'all_experiments': all_exps,
            'latest_exp': latest_exp,
        }

    @classmethod
    def get_today_completed_count(cls, instance_dir, sniffer_id):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        today = datetime.now().strftime('%Y-%m-%d')
        cur.execute(
            "SELECT COUNT(*) as cnt FROM threshold_experiments WHERE sniffer_id = ? AND status = 'completed' AND date(created_at) = ?",
            (sniffer_id, today))
        cnt = cur.fetchone()['cnt']
        conn.close()
        return cnt

    @classmethod
    def get_b4_detail_with_answers(cls, instance_dir, record_id):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        import json as _json


        cur.execute('SELECT * FROM b4_evaluation_records WHERE id = ?', (record_id,))
        record = cur.fetchone()
        if not record:
            conn.close()
            return None
        record = dict(record)
        try:
            record['xi_values'] = _json.loads(record['xi_values'])
        except:
            pass


        select_exp_id = record['select_exp_id']
        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (select_exp_id,))
        answers = [dict(r) for r in cur.fetchall()]


        cur.execute("SELECT dilution_factor, correct_bag FROM threshold_bag_prefill WHERE experiment_id = ? ORDER BY dilution_factor", (select_exp_id,))
        bag_config = {r['dilution_factor']: r['correct_bag'] for r in [dict(r) for r in cur.fetchall()]}


        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (select_exp_id,))
        exp_row = cur.fetchone()
        exp = dict(exp_row) if exp_row else None

        conn.close()


        answer_details = []
        for a in answers:
            d = a['dilution_factor']
            answer_details.append({
                'dilution_factor': d,
                'correct_bag': a['correct_bag'],
                'selected_bag': a['selected_bag'],
                'is_correct': bool(a['is_correct']),
                'answered_at': a.get('answered_at', ''),
            })

        return {
            'record': record,
            'experiment': exp,
            'answers': answer_details,
            'bag_config': bag_config,
        }

    @classmethod
    def operator_create_threshold_experiment_step(cls, instance_dir, sniffer_id, operator_id):
        cls.init_db(instance_dir)
        status = cls.get_threshold_status(instance_dir, sniffer_id)
        if status['has_in_progress']:
            return {'success': False, 'error': '该嗅辨员有未完成的选取实验，请先完成'}

        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        current_month = datetime.now().strftime('%Y-%m')
        cur.execute('''
            INSERT INTO threshold_experiments (sniffer_id, day_number, experiment_number, round_month, experiment_type, status, operator_id, pushed, start_time, created_at)
            VALUES (?, 1, 1, ?, 'select', 'pending_config', ?, 0, ?, ?)
        ''', (sniffer_id, current_month, operator_id, now, now))
        conn.commit()
        exp_id = cur.lastrowid
        conn.close()
        return {'success': True, 'experiment_id': exp_id, 'day_number': 1,
                'experiment_number': 1, 'experiment_type': 'select'}

    @classmethod
    def configure_dilution_step(cls, instance_dir, exp_id, dilution_factor, correct_bag):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        exp = cur.fetchone()
        if not exp:
            conn.close()
            return {'success': False, 'error': '实验不存在'}
        exp = dict(exp)
        if exp['status'] == 'completed':
            conn.close()
            return {'success': False, 'error': '实验已结束，无法继续配置'}

        cur.execute('INSERT OR REPLACE INTO threshold_bag_prefill (experiment_id, dilution_factor, correct_bag) VALUES (?,?,?)',
                   (exp_id, int(dilution_factor), correct_bag.upper()))
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            UPDATE threshold_experiments
            SET status = 'in_progress', pushed = 1, start_time = COALESCE(start_time, ?)
            WHERE id = ?
        ''', (now, exp_id))
        conn.commit()
        conn.close()
        return {'success': True, 'experiment_id': exp_id, 'dilution_factor': dilution_factor,
                'correct_bag': correct_bag.upper()}

    @classmethod
    def get_threshold_config_status(cls, instance_dir, exp_id):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        exp = cur.fetchone()
        if not exp:
            conn.close()
            return None
        exp = dict(exp)

        cur.execute("SELECT dilution_factor, correct_bag FROM threshold_bag_prefill WHERE experiment_id = ? ORDER BY dilution_factor", (exp_id,))
        configured = {r['dilution_factor']: r['correct_bag'] for r in [dict(r) for r in cur.fetchall()]}

        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
        answers = [dict(r) for r in cur.fetchall()]
        answered_dils = {a['dilution_factor'] for a in answers}


        cur.execute("SELECT id FROM b4_evaluation_records WHERE select_exp_id = ?", (exp_id,))
        b4_already_evaluated = cur.fetchone() is not None

        current_xi = exp.get('personal_threshold')

        next_to_configure = None
        for d in cls.THRESHOLD_DILUTION_SEQ:
            if d not in configured:
                next_to_configure = d
                break

        next_pending_answer = None
        for d in cls.THRESHOLD_DILUTION_SEQ:
            if d in configured and d not in answered_dils:
                next_pending_answer = d
                break

        last_correct = None
        for a in reversed(answers):
            if a['is_correct']:
                last_correct = a['dilution_factor']
                break

        conn.close()
        is_completed = exp['status'] == 'completed'
        is_waiting_config = (not is_completed and next_to_configure is not None and next_pending_answer is None)
        is_waiting_answer = (not is_completed and next_pending_answer is not None)

        return {
            'experiment': exp,
            'configured_dilutions': configured,
            'answers': answers,
            'next_to_configure': next_to_configure,
            'next_pending_answer': next_pending_answer,
            'last_correct': last_correct,
            'is_waiting_config': is_waiting_config,
            'is_waiting_answer': is_waiting_answer,
            'is_completed': is_completed,
            'total_configured': len(configured),
            'total_answered': len(answers),
            'all_configured': next_to_configure is None,
            'dilution_sequence': cls.THRESHOLD_DILUTION_SEQ,
            'b4_already_evaluated': b4_already_evaluated,
            'current_xi': current_xi,
        }

    @classmethod
    def get_threshold_experiment(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_experiments WHERE id = ?", (exp_id,))
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    @classmethod
    def get_threshold_answers(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def get_threshold_bag_config(cls, instance_dir, exp_id, dilution_factor=None):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        if dilution_factor:
            cur.execute(
                "SELECT * FROM threshold_bag_prefill WHERE experiment_id = ? AND dilution_factor = ?",
                (exp_id, dilution_factor))
            row = cur.fetchone()
            conn.close()
            return dict(row)['correct_bag'] if row else None
        else:
            cur.execute(
                "SELECT dilution_factor, correct_bag FROM threshold_bag_prefill WHERE experiment_id = ? ORDER BY dilution_factor",
                (exp_id,))
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return {r['dilution_factor']: r['correct_bag'] for r in rows}

    @classmethod
    def submit_threshold_answer(cls, instance_dir, exp_id, dilution_factor, selected_bag):
        real_correct_bag = cls.get_threshold_bag_config(instance_dir, exp_id, dilution_factor)
        if not real_correct_bag:
            return {'success': False, 'error': '未找到该稀释倍数的预设答案'}

        is_correct = (selected_bag == real_correct_bag)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('INSERT INTO threshold_answers (experiment_id, dilution_factor, correct_bag, selected_bag, is_correct, answered_at) VALUES (?,?,?,?,?,?)',
                   (exp_id, dilution_factor, real_correct_bag, selected_bag, is_correct, now))
        conn.commit()

        experiment_finished = False
        personal_threshold = None
        if not is_correct:
            cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor ASC", (exp_id,))
            all_answers = [dict(r) for r in cur.fetchall()]
            correct_dils = [a['dilution_factor'] for a in all_answers if a['is_correct']]
            wrong_dil = dilution_factor
            if correct_dils:
                a1, a2 = max(correct_dils), wrong_dil
            else:
                a1, a2 = dilution_factor / 3, dilution_factor
            xi = gb_round((math.log10(a1) + math.log10(a2)) / 2, 6)
            personal_threshold = xi
            cur.execute('UPDATE threshold_experiments SET status=?, personal_threshold=?, correct_max_dilution=?, wrong_first_dilution=?, end_time=? WHERE id=?',
                       ('completed', xi, max(correct_dils) if correct_dils else None, wrong_dil, now, exp_id))
            experiment_finished = True

        conn.commit()
        conn.close()
        return {'success': True, 'is_correct': is_correct, 'experiment_finished': experiment_finished,
                'correct_bag': real_correct_bag, 'personal_threshold': personal_threshold}

    @classmethod
    def finish_threshold_experiment(cls, instance_dir, exp_id):
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute("SELECT * FROM threshold_answers WHERE experiment_id = ? ORDER BY dilution_factor DESC", (exp_id,))
        all_answers = [dict(r) for r in cur.fetchall()]
        correct_dils = [a['dilution_factor'] for a in all_answers if a['is_correct']]
        if correct_dils:
            a1 = max(correct_dils)
            xi = gb_round((math.log10(a1) + math.log10(a1 * 3)) / 2, 6)
        else:
            xi = None
            a1 = None
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('UPDATE threshold_experiments SET status=?, personal_threshold=?, correct_max_dilution=?, wrong_first_dilution=NULL, end_time=? WHERE id=?',
                   ('completed', xi, a1, now, exp_id))
        conn.commit()
        conn.close()
        return {'success': True, 'personal_threshold': xi}

    @classmethod
    def get_sniffer_threshold_experiments(cls, instance_dir, sniffer_id):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM threshold_experiments
            WHERE sniffer_id = ? AND pushed = 1 AND status IN ('in_progress', 'pending_push')
            ORDER BY created_at DESC
        ''', (sniffer_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @classmethod
    def save_b4_evaluation_record(cls, instance_dir, sniffer_id, select_exp_id,
                                   xi_values, xi_count, mean_val, std_dev,
                                   antilog_std, qualified, criterion, detail):
        cls.init_db(instance_dir)
        import json as _json
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()

        cur.execute(
            'SELECT id FROM b4_evaluation_records WHERE sniffer_id = ? AND select_exp_id = ?',
            (sniffer_id, select_exp_id))
        existing = cur.fetchone()
        if existing:
            conn.close()
            return {'success': True, 'record_id': existing['id'], 'skipped': True}
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur.execute('''
            INSERT INTO b4_evaluation_records (sniffer_id, select_exp_id, xi_values, xi_count,
                mean_val, std_dev, antilog_std, qualified, criterion, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (sniffer_id, select_exp_id, _json.dumps(xi_values), xi_count,
              mean_val, std_dev, antilog_std, 1 if qualified else 0, criterion, detail, now))
        conn.commit()
        record_id = cur.lastrowid
        conn.close()
        return {'success': True, 'record_id': record_id}

    @classmethod
    def get_b4_evaluation_records(cls, instance_dir, sniffer_id):
        cls.init_db(instance_dir)
        import json as _json
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        cur.execute('''
            SELECT * FROM b4_evaluation_records
            WHERE sniffer_id = ?
            ORDER BY created_at DESC
        ''', (sniffer_id,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        for r in rows:
            try:
                r['xi_values'] = _json.loads(r['xi_values'])
            except:
                pass
        return rows

    @classmethod
    def get_today_experiments_status_for_sniffers(cls, instance_dir, sniffer_ids):
        cls.init_db(instance_dir)
        conn = _get_conn(cls.get_path(instance_dir))
        cur = conn.cursor()
        today = datetime.now().strftime('%Y-%m-%d')
        result = {}
        if not sniffer_ids:
            conn.close()
            return result
        for sid in sniffer_ids:
            result[sid] = {'status': 'none', 'exp_id': None}
        placeholders = ','.join(['?' for _ in sniffer_ids])

        cur.execute(
            f"SELECT id, sniffer_id, status, wrong_first_dilution FROM threshold_experiments "
            f"WHERE sniffer_id IN ({placeholders}) AND date(created_at) = ?",
            (*sniffer_ids, today))
        today_exps = [dict(r) for r in cur.fetchall()]

        cur.execute(
            f"SELECT id, sniffer_id, status FROM threshold_experiments "
            f"WHERE sniffer_id IN ({placeholders}) AND date(created_at) = ? "
            f"AND status IN ('in_progress','pending_push','pending_config')",
            (*sniffer_ids, today))
        in_progress_exps = {r['sniffer_id']: dict(r) for r in cur.fetchall()}


        b4_qualified_map = {}                             
        completed_exp_ids = [exp['id'] for exp in today_exps if exp['status'] == 'completed']
        if completed_exp_ids:
            b4_placeholders = ','.join(['?' for _ in completed_exp_ids])
            cur.execute(
                f"SELECT select_exp_id, qualified FROM b4_evaluation_records "
                f"WHERE select_exp_id IN ({b4_placeholders})",
                (*completed_exp_ids,))
            for b4_row in cur.fetchall():
                b4_row = dict(b4_row)
                b4_qualified_map[b4_row['select_exp_id']] = bool(b4_row['qualified'])

        conn.close()


        for exp in today_exps:
            sid = exp['sniffer_id']
            if sid not in result:
                continue
            if exp['status'] == 'completed':
                b4_qualified = b4_qualified_map.get(exp['id'])
                if b4_qualified is True:

                    result[sid] = {'status': 'passed', 'exp_id': exp['id']}
                elif b4_qualified is False:

                    result[sid] = {'status': 'failed', 'exp_id': exp['id']}
                else:

                    if exp['wrong_first_dilution'] is None:
                        result[sid] = {'status': 'passed', 'exp_id': exp['id']}
                    else:
                        result[sid] = {'status': 'failed', 'exp_id': exp['id']}

        for sid, exp in in_progress_exps.items():
            if sid in result and result[sid]['status'] == 'none':
                result[sid] = {'status': 'in_progress', 'exp_id': exp['id']}
        return result
