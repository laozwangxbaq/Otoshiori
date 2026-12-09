# 音栞 · Otoshiori

轻量级 **TikTok LIVE** 开播监控与双引擎录制桌面工具（Windows / PySide6）。  
支持 **本地静默录制（MP3 / MP4）** 与 **OBS Studio 联动录制**，绿色便携、低内存占用、中/日双语界面。

---

## 主要功能

- **开播监控与真实已播时长**：自动检测主播开播/暂离/下播状态，识别 TikTok 真实开播时间并实时显示已播时长，支持下播宽限防抖（默认 45 秒）。
- **双引擎录制**：
  - **本地 MP3**：后台静默 FFmpeg 拉流转码 192k MP3。
  - **本地 MP4**：后台静默 FFmpeg 无损拷贝流，结束自动封装为快速起播 MP4（断流支持分段无损合并）。
  - **OBS 联动**：通过 OBS WebSocket 自动打开直播间、切换指定 OBS 配置文件并启停录制，支持双向状态同步与静音/黑屏熔断保护。
- **自动归档与管理**：按 `<保存目录>\<主播名称>\` 自动建立子文件夹保存录播；支持主播分组、置顶、手动/自动录制、录制历史一键定位文件。
- **桌面悬浮窗与托盘驻留**：实时展示所有直播中/录制中主播，一键启停录制；关闭主窗口最小化至系统托盘低内存运行。
- **界面体验**：深色 / 浅色 / 跟随系统主题，中文 / 日本語 实时切换。

---

## 快速开始

### 方式一：绿色版 EXE（推荐，免安装）

1. 前往本仓库右侧的 **[Releases 页面](https://github.com/laozwangxbaq/Otoshiori/releases)** 下载最新版 `Otoshiori.exe`，放到任意文件夹（无需安装，不会写入系统目录）。
2. 如需使用**本地 MP3 / MP4 录制**：
   - 若系统已配置 FFmpeg 环境变量，可直接运行；
   - 或将 `ffmpeg.exe` 放到 `Otoshiori.exe` 同级的 `bin\` 文件夹中（即 `bin\ffmpeg.exe`）。
3. 双击 `Otoshiori.exe` 即可使用。所有配置、主播列表与缓存均保存在同级 `data\` 和 `cache\` 目录中，拷贝整个文件夹即可迁移。

### 方式二：Python 源码运行

环境要求：**Windows 10/11**、**Python 3.10+**。

```bash
# 1. 克隆仓库
git clone https://github.com/laozwangxbaq/Otoshiori.git
cd Otoshiori

# 2. 安装依赖
pip install -r requirements.txt

# 3. 启动程序（或直接双击 run.bat）
python main.py
```

---

## 使用教程

### 1. 基础设置（右上角齿轮图标）
- **保存目录**：录制文件的根目录，程序会自动为每位主播创建独立子目录。
- **代理地址**：留空默认**自动跟随 Windows 系统代理**；也可手动填写（如 `http://127.0.0.1:7890`），填 `direct` 表示直连。
- **OBS 端口 / 密码**：仅 OBS 模式需要。在 OBS 顶部菜单 `工具 -> WebSocket 服务器设置` 中开启服务并填入对应端口（默认 `4455`）与密码。
- **浏览器**：仅 OBS 模式打开直播间或右键“打开直播间”时使用，程序会自动扫描本机浏览器。
- **下播宽限（秒）**：主播短暂断流/暂离时的等待时间，默认 `45` 秒内恢复不中断当前录制。

### 2. 添加与监控主播
1. 点击右上角 **`+ 添加主播`**，输入 TikTok 账号（支持 `@username`、`username` 或完整主页/直播间链接）。
2. 备注昵称留空将自动抓取主播昵称与头像。
3. 选择默认录制模式（`本地 MP3` / `本地 MP4` / `OBS`），开启 **监控**（及按需开启 **自动录制**）。
4. 主播开播后，卡片状态胶囊会显示 `已播 HH:MM:SS`，可直接点击 **`开始录制`** 或等待自动录制启动。

### 3. 录制记录
- 切换到顶部 **`录制记录`** 标签页，可查看所有历史录播。
- **双击条目**直接播放文件，点击 **`打开目录`** 在资源管理器中定位并高亮该文件。

---

## 自行打包便携 EXE

如需从源码重新构建单文件绿色版 `dist\Otoshiori.exe`：

```bash
pip install pyinstaller pillow
python build_exe.py
```

打包完成后，便携程序位于 `dist\Otoshiori.exe`。

---

## 目录结构

```text
Otoshiori/
├── main.py                  # 程序入口
├── run.bat                  # Windows 快捷启动脚本
├── build_exe.py             # PyInstaller 单文件便携 EXE 构建脚本
├── requirements.txt         # Python 依赖列表
├── assets/
│   └── otoshiori.ico        # 应用图标
└── otoshiori/
    ├── main_window.py       # 主窗口与交互逻辑
    ├── floating_widget.py   # 桌面悬浮窗
    ├── widgets.py           # 自定义 UI 控件
    ├── dialogs.py           # 添加主播 / 设置 / 提示弹窗
    ├── monitor_engine.py    # 后台单循环监控与调度引擎
    ├── tiktok_client.py     # TikTok 状态 / 开播时间 / 头像抓取客户端
    ├── recorder_local.py    # 本地 FFmpeg MP3/MP4 录制引擎
    ├── recorder_obs.py      # OBS WebSocket 联动录制引擎
    ├── fsm.py               # 45 秒暂离防抖状态机
    ├── db.py                # SQLite 本地持久化
    ├── models.py            # 数据模型与 Windows 路径处理
    ├── browser_scanner.py   # 本机浏览器自动扫描
    ├── net_speed.py         # 轻量级下行/录制速率采样
    ├── theme.py             # 深浅主题与 DWM 标题栏适配
    └── i18n.py              # 中/日双语词条
```

---

## 常见问题

- **为什么提示未检测到 FFmpeg？**  
  请下载 Windows 版 FFmpeg，将 `ffmpeg.exe` 放入程序同级 `bin\` 目录，或将其所在路径加入系统 `PATH`。
- **为什么部分未开播主播刷新较慢？**  
  TikTok 对单个出口 IP 的匿名接口查询存在频率限制；一旦检测到开播后，后续状态刷新与本地录制均走独立接口，不受此影响。切换更干净的代理节点可加快首次检测。
- **关闭窗口后程序还在运行？**  
  默认最小化至右下角系统托盘以保持后台监控；如需完全退出，请右键托盘图标选择 **退出**。
