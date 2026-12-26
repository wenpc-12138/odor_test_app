# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.


import os
import sys


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db_manager import PersonnelDB, CertificationDB


def main():

    instance_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')
    os.makedirs(instance_dir, exist_ok=True)

    print("=" * 60)
    print("Init independent databases: Personnel & Certification")
    print("=" * 60)


    print("\n[1/2] personnel.db")
    PersonnelDB.init_db(instance_dir)
    print("  [OK] Tables created")
    migrated = PersonnelDB.migrate_from_sniffers(instance_dir)
    print(f"  [OK] Migrated {migrated} records from odor_test.db")


    print("\n[2/2] certification.db")
    CertificationDB.init_db(instance_dir)
    print("  [OK] Tables created")
    migrated = CertificationDB.migrate_from_main(instance_dir)
    print(f"  [OK] Migrated {migrated} records from odor_test.db")


    print("\n" + "=" * 60)
    print("Database check:")
    for fname, label in [('personnel.db', 'Personnel'), ('certification.db', 'Certification')]:
        fpath = os.path.join(instance_dir, fname)
        if os.path.exists(fpath):
            size_kb = os.path.getsize(fpath) / 1024
            import sqlite3
            conn = sqlite3.connect(fpath)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            tables = [r[0] for r in cur.fetchall()]
            print(f"  [{label}] {fname} ({size_kb:.1f} KB) tables: {tables}")
            for t in tables:
                cur.execute(f"SELECT COUNT(*) FROM [{t}]")
                cnt = cur.fetchone()[0]
                print(f"    - {t}: {cnt} rows")
            conn.close()
        else:
            print(f"  [{label}] {fname} - NOT FOUND!")

    print("\n[OK] Init complete")


if __name__ == '__main__':
    main()
