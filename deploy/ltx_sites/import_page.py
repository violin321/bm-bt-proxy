"""Import the current LTX Library work from a specified local Orca tab."""
import argparse
import json
import os
import subprocess

from .main import COLLECT, code_from, normalize, save_snapshot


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
    save_snapshot('ltxlib', code, items)
    print(f'{code} 已导入 {len(items)} 条资源')


if __name__ == '__main__':
    main()
