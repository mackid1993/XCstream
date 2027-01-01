"""Give a checkout of this fork the version of one release. Run by the workflows.

    python packaging/prepare_fork_release.py LABEL NUMBER

0.10.0-beta becomes 0.10.0-beta.LABEL.NUMBER, in the program and in the documents of the package."""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def main(label, number):
    init = ROOT / 'xcstream/__init__.py'
    old = re.search(r'__version__ = "([^"]+)"', init.read_text())[1]
    new = f'{old}.{label}.{int(number)}'
    init.write_text(init.read_text().replace(f'"{old}"', f'"{new}"'))
    for name in ('README.md', 'RELEASE.md', 'KERNEL-MEDIA-SERVER.md'):
        path = ROOT / 'packaging' / name
        text = path.read_text(encoding='utf-8')
        if f'XCstream v{old}' not in text:
            raise ValueError(f'{name} does not name version {old}')
        path.write_text(text.replace(f'XCstream v{old}', f'XCstream v{new}'), encoding='utf-8')
    print(f'version={new}')


if __name__ == '__main__':
    main(*sys.argv[1:])
