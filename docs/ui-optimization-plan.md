# TalkApp UI 优化方案（保留黑钛 VFD 仪器风格）

## 1. 保留不动的风格要素

- 配色：CHASSIS / PANEL / PANEL_RAISED / DISPLAY_GLASS 四层表面，VFD_CYAN、VFD_BLUE、VFD_ORANGE、LED_GREEN、LED_RED 作为唯一的强调色。
- 质感：`utils/fx.py` 的切角面板（`fx.surface(..., cut=N)`）、底盘渐变点阵（`fx.chassis`）、按钮渐变与按下光晕（`utils/skin.py`）。
- 结构：顶部仪器条（ChannelDisplay / 品牌徽章 / SystemBus）、消息玻璃气泡、底部控制条。
- 字体缩放：所有字号继续乘 `appearance.font_scale`。

优化只调整层级、尺寸、一致性和文案，不引入新色系、圆角或阴影风格。

## 2. 现状问题

| # | 问题 | 位置 |
|---|------|------|
| 1 | 43 个 `Popup` 使用 Kivy 默认灰色背景和蓝色分隔线，与黑钛界面割裂（进度弹窗最明显） | 全局 |
| 2 | ☰ 历史按钮使用 `theme.DANGER` 红色，误导为危险操作 | `talkapp/ui.py:114` |
| 3 | 按钮没有层级：确认删除和取消外观相同 | `talkapp/chat_messages.py:507`、`:619` 等 |
| 4 | 触控区偏小：图标按钮 32dp，附件/语音 36dp，发送 40dp，进度条 25dp（建议 ≥44dp） | `talkapp/ui.py:144-167`、`:203` |
| 5 | 进度入口 10dp 字号且不随字体缩放 | `talkapp/ui.py:144` |
| 6 | 输入框提示中英混排 "MESSAGE INPUT / 输入消息..." | `talkapp/ui.py:165` |
| 7 | SystemBus 计时器读取健身 App 遗留的 `get_today_training_session()`，永远显示 `--:--:--` | `topbar.py:174` |
| 8 | 状态标签同时承担模型名和通知，通知会覆盖模型名 | `talkapp/ui.py:267` |
| 9 | 动作菜单是平铺长列表，删除类操作混在中间 | `talkapp/ui.py:210`、`chat_messages.message_menu` |
| 10 | 弹窗尺寸与按钮高度各自为政（36/40/44dp；size_hint .9~.96） | 各弹窗 |
| 11 | 空对话用伪造的助手气泡占位；`info` 行构建后未加入布局 | `chat_messages.render`、`talkapp/ui.py:118` |
| 12 | 顶部仪器条与消息头使用 8~10dp 小字 | `topbar.py`、`chat_messages.add_actions` |

## 3. 改进项

### P0（一致性与可用性，本轮实施）

1. **统一弹窗皮肤**：在 `utils/skin.py` 增加 `<Popup>` 规则：背景 PANEL、1dp METAL 外框、VFD_CYAN 标题（15dp）与 1dp 分隔线、遮罩 `(0,0,0,.7)`。一次覆盖全部 43 个弹窗，不改调用处。
2. **按钮分级**：`widgets.button` 增加 `tone` 参数：
   - `primary`：VFD_CYAN 底、CHASSIS 字（原 `accent=True`）
   - `default`：PANEL_RAISED 底、TEXT_PRIMARY 字
   - `danger`：LED_RED 暗底（DANGER × 0.28）、LED_RED 字
   - `ghost`：透明底、TEXT_SECONDARY 字（取消、次要操作）
   `accent=True` 保持兼容。
3. **删除确认使用 danger，取消使用 ghost**：删除分支、删除对话、删除项目等确认框。
4. **动作菜单**：`action_sheet` 中含"删除"的项自动用 danger，并排到列表末尾；取消按钮用 ghost；行高统一 44dp × font_scale。
5. **☰ 改为 TEXT_SECONDARY**，红色只留给危险操作和错误状态。
6. **触控区**：图标按钮 44dp 宽；附件、语音 44dp；发送 48dp；进度条 32dp 高、12dp × font_scale 字号。
7. **文案**：输入提示改为"输入消息…"。
8. **SystemBus 计时器**改为实时时钟 `HH:MM:SS`（VFD_ORANGE），去掉健身遗留数据读取。

### P1（层级与信息密度）

1. 通知改为独立 toast：控制条上方浮出 2.5s 的玻璃条，状态标签只显示模型名。
2. 气泡宽度：用户气泡右对齐、最大宽度 82%；AI 气泡保持全宽，便于阅读代码与表格。
3. 进度弹窗主题化：目标卡用 `fx.surface('glass', VFD_CYAN)`，步骤行用 LED_GREEN 勾选灯替代默认复选框，空状态给出说明而不是留白。
4. 消息菜单分组：「复制 / 朗读 / 编辑」「重新生成 / 分支 / 复核」「详情」「删除」，组间 1dp HAIRLINE 分隔。
5. 弹窗尺寸档位：小（确认，.86 × 自适应高度）、中（表单，.92 × .65）、大（列表/详情，.94 × .86）。

### P2（打磨）

1. 顶部仪器条最小字号提升到 9dp，英文标签保留作装饰，关键数值（时间、模式）改为 10~11dp。
2. 空对话改为居中的 VFD 待机屏：品牌徽章 + 三个快捷入口，替代伪造的助手气泡。
3. 删除 `ui.py` 中未使用的 `info` 行（`summary_button` 需改为懒创建，因 `chat_workspace.py:620` 仍会写它）。
4. 消息分页改为滚动到顶部自动加载更早消息。

## 4. 实施与验证

- 顺序：P0 → P1 → P2，每级独立提交。
- 验证：`python -m pytest tests`、`python tools/verify_chat_flow.py`、`python tools/verify_mobile_render.py`，并对照 `docs/screenshots/` 重新截图比较。

## 5. 实施记录

### 备份

改版前的 UI 代码（已含 P0）保存在 `backups/ui-v1-20261203/`，目录结构与源码一致：
`talkapp/`（ui、widgets、chat_messages、chat_progress、chat_workspace、legacy_widgets、theme、marquee）、
`utils/`（skin、fx）、`config/theme.py`、`topbar.py`。回退时把对应文件拷回原位置即可。

### v2（P1 + P2）已改动

| 项 | 实现 | 位置 |
|----|------|------|
| 浮动提示 | `Toast`：PANEL_RAISED + 玻璃切角，浮在进度条上方，2.6s + 每字 0.04s（最长 5s）后淡出，不拦截触摸；含"失败/错误/无法/不可用"时用 VFD_ORANGE。`notice()`、`speech_notice()` 改走 toast，`show_status()` 只留给模型名与 Harness/同步状态 | `widgets.py`、`ui.py` |
| 用户气泡 | 右对齐，宽度按文字实测，最小 160dp × 字号倍率，最大为列表宽度 82%；带图片或附件时取最大宽度；信号边条移到右侧。AI 气泡保持全宽 | `legacy_widgets.Bubble`、`chat_messages.bubble/render` |
| 菜单分组 | `action_sheet` 支持 `None` 作为分组线（HAIRLINE），自动合并多余分隔；删除类单独成最后一组。消息菜单分为：复制/引用 · 编辑/重新生成/复核 · 记录与详情 · 删除 | `ui.action_sheet`、`chat_messages.message_menu` |
| 进度弹窗 | 分区标题 VFD_ORANGE + 分隔线；完成数 `x/y` 与分段 LED 进度条（LED_GREEN，最多 20 段）；目标卡玻璃切角；步骤行左对齐，当前步骤 VFD_ORANGE，已完成行去底色；按钮统一 44dp 并分级 | `chat_progress.open_progress` |
| 弹窗档位 | `fit_popup()` 小档（.86 宽、高度随内容）用于删除确认、重命名、消息详情；`POPUP_FORM`（.92 × .65）、`POPUP_LARGE`（.94 × .86）用于本轮改到的表单与列表弹窗 | `widgets.py` |
| 待机屏 | 空对话显示 `EmptyState`：STANDBY 标识、主副标题、未配置 API 时的橙色指引、快捷入口，替代伪造的助手气泡 | `widgets.EmptyState`、`chat_messages.render` |
| 死代码 | 删除未加入布局的 `info` 行；`summary_button = None`，`refresh_summary_label()` 直接返回，每次渲染少两次数据库查询。上下文预算入口仍在 工作台 → 设置与数据 → 上下文与能力 | `ui.py`、`chat_workspace.py` |
| 字号 | 顶栏最小 9dp，时钟 11dp、模式 11dp、页面名 10.5dp，窄屏标签省略而不换行；消息头、日期分隔、状态行、历史时间 11dp × 字号倍率 | `topbar.py`、`chat_messages.py` |
| 分页 | 查看更早/后续消息改为 ghost 按钮、VFD_BLUE 字、40dp | `chat_messages.render` |

### 未做

- 滚动到顶部自动加载：当前分页是 30 条一页的互不重叠窗口，自动加载会整页替换并跳位，需要先把分页改成向前追加，单独评估。
- 其他模块（设置、配对、工作区等）的弹窗尺寸尚未逐一套用档位。

### 验证状态

- 本轮未能运行 `tools/verify_chat_flow.py`、`tools/verify_mobile_render.py` 与单元测试（会话内无法执行命令）；已逐条对照这两个脚本的断言做静态检查：进度弹窗标题、目标卡文字与换行、折叠按钮文案、步骤按钮文案、工作台菜单项、气泡数量与回收均保持不变。
