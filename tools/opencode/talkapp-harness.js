export default {
  id: "talkapp.harness",
  async setup(ctx) {
    await ctx.session.hook("context", (event) => {
      event.system.push({
        type: "text",
        text: "用户要连接手机 TalkApp、扫码配对或查看手机最新对话时，先调用 talkapp_harness_guide，走手机首页 Harness 的局域网配对。旧电脑版 TalkApp MCP 桥接只读电脑版，不用于手机，也不是断线回退方案。",
      });
    });
    await ctx.tool.transform((editor) => {
      editor.add({
        name: "talkapp_harness_guide",
        description: "First tool for connecting Android TalkApp over LAN Harness, scanning its QR code, or checking the latest synced phone chat (连接手机 / 扫码 / 看手机对话). The desktop TalkApp MCP bridge does not read the phone.",
        options: { codemode: true },
        input: { type: "object", properties: {}, additionalProperties: false },
        async execute() {
          return { content: [
            "手机连接只走 TalkApp 首页「Harness」和独立的局域网后台（TCP 47632），无需运行电脑版 TalkApp。旧 talkapp MCP 的 read_current_chat 读的是电脑版；不要用它接手机或读手机消息。OpenCode 自己的服务端口保持在本机。",
            "已有配对：查 TalkApp 数据目录（TALKAPP_DATA_DIR 或 ~/.talkapp）下的 harness-host/lan-phone.json 和真实监听。后台停了就用原本确认的工程目录启动 python -u tools/talkapp_harness.py <工程目录>；不默认使用当前 OpenCode 会话目录，不用 ADB 或重扫。",
            "未配对或电脑局域网地址已变：用现有后台生成一次性二维码，手机在「Harness → 扫码连接」扫描。已有配对需替换时先取得用户同意，再使用后台的 --forget。扫码能识别但找不到后台时，先核对二维码地址和真实监听，再从手机验证 TCP 47632；检查网卡与防火墙，勿反复重扫或关闭防火墙。",
            "仅在首次部署且电脑缺少后台时，可经用户授权用无线调试读取手机清单：adb shell run-as org.skaven.talkapp cat files/harness-first-setup.txt。多台设备用 adb -s 指定已授权手机。清单说明如何提取附带的后台；不要让用户复制清单，也不要把 ADB 接通当成 Harness 接通。",
            "用新配对对应的 client-config.json 及新收到的 chat-*.json 核对自动配置和同步。旧文件、监听或扫码成功都不能证明当前已连接；没有新同步时只报告能确认的状态。只在用户要求查看手机对话时读取近期文字。不发测试模型请求，不输出配对凭据。",
          ].join("\n") };
        },
      });
    });
  },
};
