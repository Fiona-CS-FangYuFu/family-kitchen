"""Back up SQLite consistently and copy uploaded pictures to a new directory."""
import argparse
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def backup(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    database = source / 'kitchen.sqlite3'
    if not database.is_file():
        raise ValueError('源目录中不存在 kitchen.sqlite3')
    if source == destination or source in destination.parents:
        raise ValueError('备份目录不能位于运行数据目录内')
    destination.mkdir(parents=True, exist_ok=False)
    with sqlite3.connect(database) as src, sqlite3.connect(destination / 'kitchen.sqlite3') as dst:
        src.backup(dst)
        if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('备份完整性校验失败')
    shutil.copytree(source / 'uploads', destination / 'uploads')
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='data')
    parser.add_argument('--destination', default='backups/' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S'))
    args = parser.parse_args()
    print(backup(args.source, args.destination))
