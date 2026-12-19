"""Run the dedicated TalkApp LAN endpoint without opening the desktop app."""
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from talkapp.harness_lan import HarnessHost
from talkapp.harness_events import KINDS, enqueue
from talkapp.lan_pairing import _load
from talkapp.lan_pairing import local_address
from talkapp.storage import data_dir


def install_opencode_plugin():
    template = Path(__file__).with_name('opencode') / 'talkapp-harness.js'
    source = template.read_text(encoding='utf-8')
    script_line = 'const bundledScript = fileURLToPath(new URL("../talkapp_harness.py", import.meta.url));'
    python_line = 'const bundledPython = "python";'
    if source.count(script_line) != 1 or source.count(python_line) != 1:
        raise ValueError('OpenCode 插件模板不匹配，请重新提取迷你包')
    source = source.replace('import { fileURLToPath } from "node:url";\n', '')
    source = source.replace(script_line, f'const bundledScript = {json.dumps(str(Path(__file__).resolve()))};')
    source = source.replace(python_line, f'const bundledPython = {json.dumps(sys.executable)};')
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    target = config / 'opencode' / 'plugins' / template.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        current = target.read_bytes()
        if current == source.encode('utf-8'):
            return target
        if b'id: "talkapp.harness"' not in current:
            raise ValueError('存在同名的其他 OpenCode 插件，未覆盖')
    from talkapp.lan_pairing import _save
    _save(target, source.encode('utf-8'))
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path, nargs='?', help='只允许接管此工作目录的电脑会话')
    parser.add_argument('--forget', action='store_true', help='解除以前绑定的手机')
    send = parser.add_mutually_exclusive_group()
    send.add_argument('--connect-current', action='store_true', help='启动后台并在配对后接管手机委派')
    send.add_argument('--bind-current', action='store_true', help='将手机委派绑定到发起此命令的 OpenCode 会话')
    send.add_argument('--list-conversations', action='store_true', help='列出当前工作目录下从已配对手机同步的会话 scope')
    send.add_argument('--send-to', metavar='SCOPE', help='向指定手机会话排队发送一条消息')
    send.add_argument('--install-opencode-plugin', action='store_true', help='用当前 Python 环境注册电脑端工作回执工具')
    parser.add_argument('--kind', choices=KINDS, default='message')
    parser.add_argument('--text', help='消息正文；省略时从标准输入读取')
    args = parser.parse_args()
    if args.install_opencode_plugin:
        if args.forget:
            parser.error('安装插件时不能解除配对')
        try:
            print(f'OpenCode 插件已就绪：{install_opencode_plugin()}')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return
    root = data_dir() / 'harness-host'
    root.mkdir(exist_ok=True)
    if args.directory is None and (args.send_to or args.list_conversations or args.bind_current):
        endpoint = _load(root / 'active-workspace.json') or {}
        directory = endpoint.get('directory')
        if isinstance(directory, str):
            args.directory = Path(directory)
    if args.directory is None:
        parser.error('未找到后台登记的工程目录，请先启动新版 Harness 后台')
    if args.forget and (args.send_to or args.list_conversations or args.bind_current):
        parser.error('不能同时发送或查询会话并解除配对')
    directory = args.directory.resolve()
    if args.bind_current:
        from talkapp import opencode_tasks
        from talkapp.harness_lan import bind_session, model_label
        cli = opencode_tasks.executable()
        try:
            info = bind_session(root, directory, os.environ.get('OPENCODE_SESSION_ID'),
                lambda method, route: opencode_tasks.api(cli, method, route)['data'])
        except (KeyError, OSError, ValueError) as exc:
            parser.error(str(exc))
        print('手机委派已绑定：', info.get('title'), info['id'], model_label(info.get('model')))
        return
    if args.list_conversations:
        peer = _load(root / 'lan-phone.json') or {}
        configs = sorted(root.glob('chat-*.json'), key=lambda path: path.stat().st_mtime, reverse=True)
        for file in configs:
            state = _load(file) or {}
            if (state.get('directory') == str(directory) and peer
                    and state.get('observed_peer') == peer.get('token_hash')):
                print(file.stem[5:])
        return
    if args.send_to:
        try:
            mid = enqueue(root, directory, args.send_to, args.kind,
                          args.text if args.text is not None else sys.stdin.read(4001))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        print(f'已排队：{mid}；手机保存前不算送达。')
        return
    host = HarnessHost(root, local_address(), args.directory)
    try:
        from talkapp.lan_pairing import _save
        _save(root / 'active-workspace.json', json.dumps({'directory': host.directory}).encode('utf-8'))
        if args.forget:
            host.forget()
        if not host.paired():
            import qrcode
            qr = qrcode.QRCode(border=2)
            qr.add_data(host.invitation())
            qr.print_ascii(tty=False, invert=True)
            print('请用 TalkApp 首页「Harness → 扫码连接」扫码，有效期 5 分钟。')
        print('Harness 后台正在运行；关闭此窗口即断开。', flush=True)
        connect = args.connect_current
        while True:
            if connect and host.paired():
                from talkapp.harness_lan import bind_session, model_label
                connect = False
                try:
                    info = bind_session(root, directory, os.environ.get('OPENCODE_SESSION_ID'), host.request)
                    print('手机委派已绑定：', info.get('title'), model_label(info.get('model')), flush=True)
                except (ValueError, OSError, KeyError):
                    print('已配对。请在目标工程的 OpenCode 会话说「连接手机」接管委派。', flush=True)
            try:
                host.deliver_pending()
            except (sqlite3.Error, OSError):
                pass  # A temporarily busy outbox must not stop the LAN service.
            time.sleep(3)
    except KeyboardInterrupt:
        pass
    finally:
        host.close()


if __name__ == '__main__':
    main()
