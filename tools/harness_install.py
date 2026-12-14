"""Entry point of the downloadable Python zip application."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def main():
    parser = argparse.ArgumentParser(description='安装或更新 TalkApp Harness 后台和 OpenCode 插件')
    parser.add_argument('directory', type=Path, help='接收委派的工程目录')
    parser.add_argument('--install-only', action='store_true', help='仅安装，不启动后台')
    args = parser.parse_args()
    if sys.version_info < (3, 10) or not args.directory.is_dir():
        parser.error('需要 Python 3.10 或更高版本，以及有效的工程目录')
    archive = Path(sys.argv[0]).resolve()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    home = Path(os.environ.get('TALKAPP_DATA_DIR') or Path.home() / '.talkapp') / 'harness-runtime'
    release = home / digest[:16]
    env = home / 'venv'
    python = env / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    installed = home / 'installed.json'
    with ZipFile(archive) as package:
        version = json.loads(package.read('manifest.json'))['version']
        if installed.exists() and json.loads(installed.read_text('utf8'))['version'] > version:
            parser.error('电脑已有更高版本，请更新手机 App 后再试')
        print(f'TalkApp Harness v{version} · SHA-256 {digest}', flush=True)
        package.extractall(release)
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(env)], check=True)
    command = [str(python), '-X', 'utf8', '-u']
    requirements = release / 'requirements-harness.txt'
    stamp = home / 'installed-requirements.txt'
    if not stamp.exists() or stamp.read_bytes() != requirements.read_bytes():
        subprocess.run(command + ['-m', 'pip', 'install', '-r', str(requirements)], check=True)
        stamp.write_bytes(requirements.read_bytes())
    backend = command + [str(release / 'tools/talkapp_harness.py')]
    subprocess.run(backend + ['--install-opencode-plugin'], check=True)
    installed.write_text(json.dumps(dict(version=version, sha256=digest)), encoding='utf8')
    if not args.install_only:
        subprocess.run(backend + [str(args.directory.resolve()), '--connect-current'], check=True)


if __name__ == '__main__':
    main()
