"""Import the current LTX Library work from a specified local Orca tab."""
import argparse
import json
import os
import subprocess
import tempfile

from .main import COLLECT, code_from, normalize, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('page', help='Orca browserPageId')
    parser.add_argument('code')
    args = parser.parse_args()
    code = code_from(args.code)
    if not code:
        parser.error('请输入完整番号')
    url = 'https://ltxlib.dpdns.org/movie/' + code
    command = [os.getenv('ORCA_CLI_COMMAND', 'orca'), 'eval', '--page', args.page,
               '--expect-url', url, '--expression', '(' + COLLECT + ')({site:"ltxlib"})']
    rows = json.loads(subprocess.check_output(command, text=True, timeout=45))
    items = normalize('ltxlib', code, rows)
    if not items:
        raise ValueError('当前作品没有可导入资源')
    dest = snapshot(code)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=dest.parent, delete=False) as f:
        try:
            json.dump(items, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, dest)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
    print(f'{code} 已导入 {len(items)} 条资源')


if __name__ == '__main__':
    main()
