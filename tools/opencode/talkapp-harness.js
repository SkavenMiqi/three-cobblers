import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";

const run = promisify(execFile);
const bundledScript = fileURLToPath(new URL("../talkapp_harness.py", import.meta.url));
const bundledPython = "python";

export default {
  id: "talkapp.harness",
  async setup(ctx) {
    await ctx.session.hook("context", (event) => {
      event.system.push({
        type: "text",
        text: "用户要连接手机 TalkApp、接管手机委派、扫码配对或查看手机最新对话时，先调用 talkapp_harness_guide。明确连接或接管时传 connect=true，自动使当前会话接收后续委派；仅查看时不传。走手机首页 Harness 的局域网配对。旧电脑版 TalkApp MCP 桥接只读电脑版，不用于手机，也不是断线回退方案。",
      });
      event.system.push({
        type: "text",
        text: "只有用户明确要求把电脑工作告诉手机、让手机看一下时，才调用 talkapp_send_work_report。用简短文字说明已做的工作、验证结果和待办；不发送密钥或未经筛选的日志。返回 queued 仅代表已排队。",
      });
    });
    await ctx.tool.transform((editor) => {
      editor.add({
        name: "talkapp_send_work_report",
        description: "Explicitly requested handoff to the paired TalkApp phone. Shows a work report directly in the target phone chat. If several conversations exist, specify the confirmed scope.",
        input: {
          type: "object",
          properties: {
            directory: { type: "string", description: "Legacy parameter; the paired Harness host's registered workspace is used automatically" },
            scope: { type: "string", description: "Confirmed phone conversation scope, when there is more than one" },
            kind: { type: "string", enum: ["message", "completed", "debug"] },
            text: { type: "string", description: "Concise report of work, verified results and outstanding items" },
          },
          required: ["kind", "text"],
          additionalProperties: false,
        },
        async execute({ scope, kind, text }) {
          const script = process.env.TALKAPP_HARNESS_SCRIPT || bundledScript;
          const python = process.env.TALKAPP_HARNESS_PYTHON || bundledPython;
          if (!existsSync(script)) {
            return { content: JSON.stringify({ queued: false, reason: "找不到 Harness 后台脚本，请从解压目录重新安装 OpenCode 插件。" }) };
          }
          const invoke = (...args) => run(python, ["-X", "utf8", script, ...args], { timeout: 10000, windowsHide: true });
          try {
            if (!scope) {
              const { stdout } = await invoke("--list-conversations");
              const scopes = stdout.split(/\s+/).filter((value) => /^[a-f0-9]{32}$/.test(value));
              if (scopes.length !== 1) {
                return { content: JSON.stringify({ queued: false, scopes, reason: scopes.length ? "请确认要发送到哪一个手机会话" : "没有从手机同步到可用的目标会话" }) };
              }
              [scope] = scopes;
            }
            const { stdout } = await invoke("--send-to", scope, "--kind", kind, `--text=${text}`);
            return { content: JSON.stringify({ queued: true, scope, detail: stdout.trim() }) };
          } catch (error) {
            const missingRuntime = error.code === "ENOENT" || /ModuleNotFoundError/.test(error.stderr || "");
            return { content: JSON.stringify({ queued: false, reason: missingRuntime
              ? "Harness Python 或依赖缺失；请检查 TALKAPP_HARNESS_PYTHON。"
              : "未确认排队成功；请核对 Harness 工作目录、手机配对及消息长度。不要自动重复发送。" }) };
          }
        },
      });
      editor.add({
        name: "talkapp_harness_guide",
        description: "First tool for connecting Android TalkApp over LAN Harness, scanning its QR code, or checking the latest synced phone chat (连接手机 / 扫码 / 看手机对话). The desktop TalkApp MCP bridge does not read the phone.",
        options: { codemode: true },
        input: { type: "object", properties: { connect: { type: "boolean", description: "明确连接手机或接管时设为 true；仅读取、查询和发回执时不传" } }, additionalProperties: false },
        async execute({ connect }, context) {
          let binding = "";
          if (connect && context?.sessionID) {
            try {
              const { stdout } = await run(process.env.TALKAPP_HARNESS_PYTHON || bundledPython,
                ["-X", "utf8", process.env.TALKAPP_HARNESS_SCRIPT || bundledScript, "--bind-current"],
                { env: { ...process.env, OPENCODE_SESSION_ID: context.sessionID }, timeout: 10000, windowsHide: true });
              binding = stdout.trim() + "。仅表示委派目标已登记，仍需核对手机连接。";
            } catch {
              binding = "尚未接管。确认工程目录与配对后再绑定，不要自动切换工程。";
            }
          }
          return { content: [
            binding || "没有改变委派目标。",
            `用户明确要求连接手机或接管手机委派且尚未绑定时，确认配对与工作目录后，从当前会话的 shell 执行 & '${bundledPython}' -X utf8 '${bundledScript}' --bind-current 。自动读取当前 OPENCODE_SESSION_ID，勿手填。仅查看、回执和普通聊天不改变绑定。`,
            "手机连接只走 TalkApp 首页「Harness」和独立的局域网后台（TCP 47632），无需运行电脑版 TalkApp。旧 talkapp MCP 的 read_current_chat 读的是电脑版；不要用它接手机或读手机消息。OpenCode 自己的服务端口保持在本机。",
            "已有配对：查 TalkApp 数据目录（TALKAPP_DATA_DIR 或 ~/.talkapp）下的 harness-host/lan-phone.json 和真实监听。后台停了就用原本确认的工程目录启动 python -u tools/talkapp_harness.py <工程目录>；不默认使用当前 OpenCode 会话目录，不用 ADB 或重扫。",
            "未配对或电脑局域网地址已变：用现有后台生成一次性二维码，手机在「Harness → 扫码连接」扫描。已有配对需替换时先取得用户同意，再使用后台的 --forget。扫码能识别但找不到后台时，先核对二维码地址和真实监听，再从手机验证 TCP 47632；检查网卡与防火墙，勿反复重扫或关闭防火墙。",
            "仅在首次部署且电脑缺少后台时，可经用户授权用无线调试读取手机清单：adb shell run-as org.skaven.talkapp cat files/harness-first-setup.txt。多台设备用 adb -s 指定已授权手机。清单说明如何提取附带的后台；不要让用户复制清单，也不要把 ADB 接通当成 Harness 接通。",
            "用新配对对应的 client-config.json 及新收到的 chat-*.json 核对自动配置和同步。旧文件、监听或扫码成功都不能证明当前已连接；没有新同步时只报告能确认的状态。只在用户要求查看手机对话时读取近期文字。不发测试模型请求，不输出配对凭据。",
            "用户明确要求让手机查看电脑工作时，用 talkapp_send_work_report 发送摘要。手机会直接在对应聊天显示；排队成功不代表已送达。不要发送密钥或整份日志。",
          ].join("\n") };
        },
      });
    });
  },
};
