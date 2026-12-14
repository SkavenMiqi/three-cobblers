"""Public setup instructions readable over an already-authorized ADB link."""
from pathlib import Path

FILENAME = 'harness-first-setup.txt'
BUNDLE = 'talkapp-harness-backend.zip'
BUNDLE_ASSET = 'talkapp-harness-backend.harnessbundle'
ADB_READ = f'adb shell run-as org.skaven.talkapp cat files/{FILENAME}'

VERSION = 5
FIRST_SETUP = f'''TalkApp · Harness 首次连接清单（版本 {VERSION}）

推荐：手机首页 Harness → 下载电脑迷你包。新电脑打开手机显示的局域网地址，查看版本和下载地址，核对手机显示的 SHA-256 后，在目标 OpenCode 会话的工程目录执行：
    python -X utf8 "下载的 {BUNDLE}" .
无需提前安装插件或解压。安装器创建独立环境、安装依赖与 OpenCode 插件，并启动配对后台。保持后台运行，扫码后自动绑定发起安装的电脑会话。已有配对可复用；更新前关闭旧后台，重新运行新版包。安装完成后可删除下载文件。

以下为备用手动流程：

1. 确认手机和电脑在同一局域网、TalkApp 已打开、ADB 已连接到用户授权的手机（adb devices -l）。任何能运行 ADB 的 Harness 都可协助首次设置。若电脑和手机已配对，优先复用原后台和配对，跳过无线调试和扫码。
2. 确认用户要用的执行后台和工程目录。手机附带的是 OpenCode V2 适配器；其他执行后台须有兼容的 TalkApp 适配器。使用 OpenCode 时，打开 OpenCode 并用 opencode api get /api/info 确认本机服务可用。Windows 桌面版如未加入 PATH，可使用安装目录 resources 下的 opencode-cli.exe。
3. 电脑没有后台或需要更新双向回执功能时，Harness 可直接从手机提取附带的迷你包，无需用户手动传文件（用 cmd、bash，或任何保留原始字节的方式重定向；多台设备时用 adb -s <序列号> 选定手机）：
   adb exec-out run-as org.skaven.talkapp cat files/{BUNDLE} > {BUNDLE}
   python -m zipfile -e {BUNDLE} talkapp-harness
   cd talkapp-harness
   使用 Python 3.10 或更新版本，建虚拟环境并用对应的 Python 安装依赖：python -m pip install -r requirements-harness.txt。已有可用环境就复用，不需要 PC 版 TalkApp。
4. 运行 python -X utf8 -u tools/talkapp_harness.py "用户确认的工程目录"，保留终端运行。已有配对会直接等待重连；新配对时让用户在手机首页点「Harness → 扫码连接」，扫描终端显示的二维码。后台只监听局域网，不开放公网端口，不修改 OpenCode 权限。
5. 看到「已连接 · 自动配置完成」后回到普通对话。可在电脑的 TalkApp 数据目录（默认 ~/.talkapp）的 harness-host 文件夹核对 client-config.json 和 chat-*.json 的更新时间。普通对话的近期文字会被动同步，不调用电脑上的模型；临时对话不做同步。验证后可关无线调试，日常只走局域网。
6. 用第 3 步安装依赖的同一个 Python 注册 OpenCode V2 的回执工具：
    python -X utf8 tools/talkapp_harness.py --install-opencode-plugin
    在要接收手机任务的 OpenCode 会话里执行 python -X utf8 tools/talkapp_harness.py --bind-current。后续可在同工程另一会话说「接管手机委派」切换。手机不会自动新建电脑会话。
   安装器会记录此解压目录和当前 Python 的绝对路径。请保留解压目录与虚拟环境。若工具列表未刷新，在 OpenCode 执行 /reload。
7. 用户明确说「让手机看一下刚做的工作」时，OpenCode 才调用 talkapp_send_work_report。回执写明做了什么、验证结果和待办，不发送密钥或整份日志。排队不等于送达；手机收到后直接显示在对应聊天里，不需要打开收件箱，也不会自动调用模型。
   如需手动排障，可运行：
   python -X utf8 tools/talkapp_harness.py --list-conversations
   python -X utf8 tools/talkapp_harness.py --send-to <会话scope> --kind completed --text "工作完成，验证通过"
   发送工具自动使用后台登记的工作目录，与当前 OpenCode 会话所在的目录无关。
'''


def publish(root):
    """Export the bundled backend and fixed instructions, without user data."""
    bundle = Path(__file__).with_name(BUNDLE_ASSET)
    if bundle.is_file():
        _publish_file(root / BUNDLE, bundle.read_bytes())
    _publish_file(root / FILENAME, FIRST_SETUP.encode('utf-8'))


def share_bundle(root, address):
    """Temporarily serve just the public installer and its manifest, never app data."""
    import hashlib
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from .lan_pairing import lan_address
    data = (root / BUNDLE).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    expires = time.monotonic() + 300

    class Download(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if time.monotonic() >= expires or self.path not in ('/', '/manifest.json', '/' + BUNDLE):
                return self.send_error(404)
            package = self.path == '/' + BUNDLE
            content = data if package else manifest
            self.send_response(200)
            self.send_header('Content-Type', 'application/zip' if package else 'application/json; charset=utf-8')
            if package:
                self.send_header('Content-Disposition', f'attachment; filename="{BUNDLE}"')
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer((lan_address(address), 0), Download)
    url = f'http://{address}:{server.server_port}/'
    manifest = json.dumps(dict(version=VERSION, sha256=digest, download=url + BUNDLE,
        install=f'python -X utf8 "{BUNDLE}" .', instructions=FIRST_SETUP.split('以下为备用')[0]),
        ensure_ascii=False, indent=2).encode()
    def serve():
        with server:
            server.timeout = .25
            while not closed.is_set() and time.monotonic() < expires:
                server.handle_request()
    closed = threading.Event()
    threading.Thread(target=serve, daemon=True).start()
    return url, digest, closed.set


def _publish_file(path, content):
    try:
        if path.read_bytes() == content:
            return
    except FileNotFoundError:
        pass
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_bytes(content)
    temporary.replace(path)
