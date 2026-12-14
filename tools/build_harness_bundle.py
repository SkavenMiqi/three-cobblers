"""Build the source-only Harness backend included in the Android app."""
import json
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from talkapp.harness_setup import BUNDLE_ASSET, FIRST_SETUP, VERSION

FILES = (
    'talkapp/__init__.py',
    'talkapp/chat_sync.py',
    'talkapp/client.py',
    'talkapp/harness_events.py',
    'talkapp/harness_setup.py',
    'talkapp/harness_lan.py',
    'talkapp/lan_pairing.py',
    'talkapp/opencode_chat.py',
    'talkapp/opencode_tasks.py',
    'talkapp/output_modes.py',
    'talkapp/progress_sync.py',
    'talkapp/storage.py',
    'tools/talkapp_harness.py',
    'tools/opencode/talkapp-harness.js',
)


def build(destination):
    with ZipFile(destination / BUNDLE_ASSET, 'w', compression=ZIP_DEFLATED) as bundle:
        bundle.write(ROOT / 'tools/harness_install.py', '__main__.py')
        bundle.writestr('manifest.json', json.dumps({'version': VERSION, 'plugin': 'talkapp.harness'}))
        for name in FILES:
            bundle.write(ROOT / name, name)
        bundle.writestr('requirements-harness.txt', 'certifi\ncryptography\nPillow>=10.4,<13\nqrcode==8.2\n')
        bundle.writestr('README-first-setup.txt', FIRST_SETUP)


if __name__ == '__main__':
    build(Path(sys.argv[1]))
