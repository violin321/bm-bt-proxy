"""Refresh a FANZA snapshot using the normal local search flow."""
import argparse
import asyncio

from .main import code_from, live, save_snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('code')
    args = parser.parse_args()
    code = code_from(args.code)
    if not code:
        parser.error('请输入完整番号')
    items = asyncio.run(live('fanza', code))
    save_snapshot('fanza', code, items)
    print(f'{code} 已保存 {len(items)} 条 FANZA 资源')


if __name__ == '__main__':
    main()
