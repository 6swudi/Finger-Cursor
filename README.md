# 指·标（FingerCursor）

隔空手势鼠标：Windows 10 / 11 + 普通摄像头，对着镜头做手势控制电脑光标。

识别全部在本机完成，画面不保存、不上传。

![HUD 效果预览](screenshots/HUD效果预览.png)

> 基于开源项目 Gesture Mouse（MIT）二次开发；上游原始 README 保留在 `README.upstream.md`，许可证见 `LICENSE`。

## 安装 / 运行

需要 Python 3.9 ~ 3.12（MediaPipe 暂无 3.13+ 轮子）。

**一键安装（推荐）**——创建 `.venv`、装依赖、写入开机自启、立即启动：

```bash
python install.py
```

**手动运行**：

```bash
pip install -r requirements.txt
python finger_cursor.py
```

- 右下角托盘图标：蓝色 = 追踪中，橙色 = 已暂停；托盘右键有 Show preview / Hide preview / Quit 指·标。
- 停止：托盘右键 → Quit 指·标；或结束命令行里带 `finger_cursor.py` 的 pythonw 进程。
- 运行日志：`finger_cursor.log`（与主程序同目录）。
- 可选：`python create_shortcut.py` 在开始菜单创建「指·标」快捷方式（`--remove` 删除）。

## 手势一览

| 动作 | 效果 |
|---|---|
| 张开手掌 | 移动光标（跟着食指尖走；手放下停在原地，再举手不跳屏） |
| 拇指 + 小指 捏一下 | 冻结光标开关：捏一次冻结，再捏一次解除（冻结时只有光标不能动，点击/滚动/按住等照常） |
| 拇指 + 中指 捏一下 | 左键；快捏两下 = 双击（第二下在约 0.6 秒内到达即发标准双击，单击延迟约 0.18 秒发出） |
| 拇指 + 无名指 捏一下 | 右键 |
| 拇指 + 中指 + 无名指 同时捏住 | 按住左键（按住时移动食指 = 拖选 / 拖拽，松开 = 抬起） |
| 握拳竖拇指朝上，保持 0.2 秒 | 向上滚动；手往上推加速（约 1 秒到 5 倍速），手停保持速度，反向减速 |
| 握拳倒拇指，保持 0.2 秒 | 向下滚动（规律同上） |
| 拇指放下 / 手移开 | 立刻停止滚动并重置 |
| 张掌约 0.1 秒 → 握拳 0.15~1 秒后松开 | 空格（媒体播放 / 暂停） |
| 张掌约 0.1 秒 → 握拳按住 ≥ 1 秒 | 暂停 / 恢复追踪（松手不误发空格） |
| 中指 + 无名指收起，拇指 / 食指 / 小指张开 | 任务视图（Win+Tab） |
| 双掌张开一开一合 | Ctrl + 滚轮缩放（间距拉大 = 放大） |
| 双手握拳 | 循环切屏：主屏 → 左上 → 左下 → 主屏，光标到屏中心；握住不放只切一次 |

## 手势悬浮小窗（HUD）

识别到手势时，程序会在**光标所在屏幕右下角**弹出一张浅色小卡片（置顶、点击穿透、不抢焦点）：

左边是 **手绘风卡通手势图**（奶油色填充 + 深棕描边，由代码绘制后预渲染成 `hud_icons/*.png`），右边两行文字：
手势名 + 当前操作（如 `拇指 + 中指 一捏` / `左键单击`；滚动加速时显示 `向上滚动 ×2.4`）。

- 一次性动作（左键/右键/空格/任务视图/暂停·恢复/切屏）：弹出约 0.8~1.6 秒后淡出；
- 持续状态（移动光标 / 冻结 / 按住左键 / 滚动 / 缩放 / 握拳保持）：跟随手势显示，手势结束后约 0.35 秒淡出；
  握拳按住时显示 `握拳保持 / 松开空格 · 1秒暂停`，满 1 秒后换成 `已暂停追踪`；
- 移动手势显示张开手掌图标（`hand_open`）；
- 托盘右键新增 `Hide gesture HUD` / `Show gesture HUD` 可随时开关；
- 相关开关（`finger_cursor.py` 顶部）：`SHOW_GESTURE_HUD = True`（关掉则不创建小窗）、
  `GESTURE_HUD_ON_START = True`（启动时是否显示）；
- 实现：`hud_overlay.py`（Pillow 绘制 + Win32 分层窗口 `UpdateLayeredWindow`，纯 ctypes，无需 tkinter）；
  手型图标放在 `hud_icons/`（12 个 240×240 PNG，由 `hud_overlay.py` 的 `_HandPainter` / `_POSES` 绘制代码生成）；
  某张 PNG 被删时自动用同一套绘制代码现场补画，不依赖系统字体或 emoji；改姿势后跑 `make_hud_icons.py` 重绘 PNG；
  图标映射（`ACTIONS` 的 `icons` 字段）：`hand_open` = 移动光标（`hand_point` 图标保留备用），`hand_stop` = 冻结（拇指+小指捏成圈），
  `pinch_small` = 左键（拇指+中指捏圈），`ok_sign` = 右键（拇指+无名指捏圈），`pinch_hold` = 按住左键（三指捏圈），
  `thumb_up` / `thumb_down` = 滚动，`fist` = 空格/暂停，`love_you` = 任务视图，`open_hands` = 缩放（双掌），`raised_hands` = 切屏（双拳）。
  该文件缺失或被删时程序照常运行，只是没有小窗。

## 常用参数（`finger_cursor.py` 顶部）

| 参数 | 当前值 | 含义 |
|---|---|---|
| `SENSITIVITY` | 0.70 | 光标移动灵敏度 |
| `MOVE_DEADZONE` | 0.0025 | 静止防抖死区 |
| `SMOOTHING` | 0.78 | 平滑程度（越大越稳、越慢） |
| `ACTIVE_REGION` | (0.20, 0.15, 0.80, 0.65) | 画面有效活动区 |
| `PINCH_PINKY_ON / OFF` | 0.26 / 0.38 | 冻结开关捏合阈值（带回差，捏一次翻转一次） |
| `PINCH_FINGER_ON / OFF` | 0.32 / 0.48 | 捏合点击阈值（带回差） |
| `LEFT_CLICK_DELAY` | 0.18 | 左键缓冲时长（秒）：等第二下捏合凑成双击 |
| `PINCH_PAIR_MARGIN` | 0.15 | 拇指到中指/无名指距离差超过此值只认更近的那根（防误按住） |
| `MAIN_SCALE_MIN_RATIO` | 0.62 | 手掌比主手小这么多倍 = 远处/背景手，直接忽略 |
| `MAIN_LOCK_LOST_SECONDS / MAIN_SWITCH_FRAMES` | 0.8 / 6 | 主手离开这么久后，另一只稳定的手才可接管 |
| `ZOOM_STEP_RATIO` | 0.07 | 双掌缩放步进：双手间距变化超过此比例滚一格 |
| `THUMB_HOLD_SECONDS` | 0.20 | 竖拇指启动滚动前需保持的时间 |
| `THUMB_SCROLL_STEP` | 20 | 1 倍速每批滚动格数 |
| `THUMB_SCROLL_INTERVAL` | 0.09 | 每批间隔（秒） |
| `THUMB_ACCEL_SECONDS` | 1.0 | 手沿滚动方向移动达到最高速所需时间 |
| `THUMB_SCROLL_MAX_MULT` | 5.0 | 最高加速倍率 |

改完保存，重启主程序生效。

## 干跑验证（不需要摄像头、不真的动鼠标）

```bash
python verify_v6.py
```

期望 46 项全部 `OK`，最后一行 `RESULT: ALL PASS`。

## 目录说明

| 文件 | 说明 |
|---|---|
| `finger_cursor.py` | 主程序 |
| `hud_overlay.py` | 手势悬浮小窗：卡通手图标绘制代码 + 读取 `hud_icons/` PNG + 分层窗口显示 |
| `hud_icons/` | 12 个卡通手势图标 PNG（240×240，由 `hud_overlay.py` 代码生成） |
| `make_hud_icons.py` | 按 `hud_overlay.py` 的绘制代码重新生成 `hud_icons/*.png` |
| `zhibiao.ico` | 应用图标（16~256 多尺寸，黄底 + 卡通手；开始菜单快捷方式 / 安装程序用） |
| `app_icon.png` | 托盘图标（256×256；暂停时自动变暗并叠暂停条） |
| `make_app_icon.py` | 用 `hud_overlay.py` 的手型代码重绘 `zhibiao.ico` 与 `app_icon.png` |
| `create_shortcut.py` | 在开始菜单创建「指·标.lnk」（`--remove` 删除；纯 ctypes，无第三方依赖） |
| `verify_v6.py` | 46 项干跑验证（改完必跑） |
| `install.py` / `requirements.txt` | 一键安装脚本 / 依赖清单 |
| `docs/` | 使用说明、手势说明书（HTML + 长图 PNG） |
| `screenshots/` | HUD 效果预览、手势说明书 16:9 切片 |
| `LICENSE` / `README.upstream.md` | 上游开源许可证与原始说明 |

## 已知限制

- 只支持 Windows（用到 Win32 分层窗口、SendInput、托盘）。
- 需要手离镜头约一臂距离、光线充足；太远手掌太小会被「主手锁定」忽略。
- 舍友坐在和你差不多远的位置、手贴在你手旁边时，仅靠手掌大小分不出是谁。
- 左键单击会延迟约 0.18 秒生效（为了把第二下捏合凑成双击）。
