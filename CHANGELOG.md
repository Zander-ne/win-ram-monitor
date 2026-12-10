# CHANGELOG

本文件记录本仓库的每一次改动。新条目加在最上面，已有条目不要修改。

---

## 格式约定

每条包含四项：
- **执行者**
- **原因**
- **改动**
- **验证**

---

## 2026-12-10（续2）· 曜石黑重构、三态自适应拉伸、60s 走势图、磁吸贴边与透明度调节

**执行者**：AI Assistant（按自适应拉伸、透明度及视觉质感需求升级）

**原因**：
- 初版底部的中文警示句子视觉较乱且整块染色偏浑；需要保留高价值极简微文字（剩余 GB、CPU%、涨速 `↑+X.XG/分`），改用曜石黑统一底色 + 局部色条/徽章提升观感；
- 需要支持四边/四角自由拉伸并随高度切换 3 种形态、支持透明度调节、多屏磁吸贴边，以及升级悬停详情面板。

**改动**：
- `src/ram_monitor.pyw`：
  - 新增纯函数 `choose_morphology`（`slim` / `standard` / `card`）、`compute_slope_gb_per_min`、`detect_resize_edge`、`compute_resized_geometry`、`snap_to_edges`、`clamp_alpha` 与多屏工作区查询 `get_monitor_workarea_for_rect`；
  - 改版 `RamMonitorApp` 为曜石黑底色 + 左侧状态光条 + 悬停微亮按钮 + 右下角 `⌟` 缩放角标；大卡片态绘制 `spark_canvas` 60 秒内存走势折线与 90% 红色虚线；支持 `Ctrl + 滚轮` 与右键菜单调整透明度及「恢复默认大小」；
  - 升级悬停面板为结构化布局，为 Top 3 进程增加迷你占比进度条。
- `src/test_ram_monitor.py`：新增 `test_clamp_alpha`、`test_choose_morphology`、`test_compute_slope_gb_per_min`、`test_resize_edge_detection_and_clamping` 与磁吸/配置透明度测试。
- `README.md`：更新三态说明与 `Ctrl + 滚轮` 透明度操作指南。

**验证**：
- 运行 `python ram_monitor.pyw --selftest`、`python -m unittest test_ram_monitor.py -v` 与 4K 150% DPI 三态 GUI 联调检查（见运行输出）。

---

## 2026-12-10（续）· 修复 4K 高 DPI 缩放裁切与双屏坐标边界，统一百分比精度

**执行者**：AI Assistant（根据 4K 实机截图反馈修复）

**原因**：
- 初版硬编码了固定像素宽高 `264×60`，在 4K（150% DPI）下文字按系统缩放放大后导致 `⇄` 按钮和底部状态栏被裁掉；
- 原百分比取整 `:.0f%` 会把 `84.9%` 显示为 `85%` 却仍呈橙色，引起视觉误判；
- 仅按主屏宽高夹紧坐标，1080P + 4K 双屏场景下无法拖到副屏，且托盘图标固定 16×16 在 4K 下偏模糊。

**改动**：
- `src/ram_monitor.pyw`：改为按 `winfo_fpixels('1i') / 96` 与 `outer.winfo_reqwidth/height` 自适应计算尺寸（并在文字切换后自动扩宽），`btn_hide`/`btn_switch` 优先向右停靠防挤压；使用 `GetSystemMetrics` 虚拟桌面坐标（`SM_XVIRTUALSCREEN` 等）与 `SPI_GETWORKAREA` 支持 1080P/4K 双屏拖动；`create_dynamic_tray_icon` 按 `SM_CXSMICON`/`SM_CYSMICON` 绘制高分图标；主读数改为 `:.1f%` 与阈值颜色一致。
- `src/test_ram_monitor.py`：更新 `clamp_position` 测试覆盖负坐标副屏场景。

**验证**：
- 在 4K 150% DPI 本机运行 `python ram_monitor.pyw --selftest`（14 项全过）与 `python -m unittest test_ram_monitor.py -v`（9 项全过）；
- 实机 GUI 几何检查：`DPI_SCALE=1.5` 下 `OUTER=608×102` 大于等于 `REQ=599×98`，`BTN_SWITCH (x=506, w=36)`、`BTN_HIDE (x=542, w=34)` 与 `LBL_SUB (h=27 == REQ_H)` 全部完整显示无裁切。

---

## 2026-12-10 · 初始化零依赖 Windows 内存/CPU/网速悬浮监控工具

**执行者**：AI Assistant（按需求创建独立仓库）

**原因**：
- 需要一个零第三方依赖、可直接拷贝运行、常驻直观显示已用 GB 与百分比且带 90% 警戒线的系统监控工具；
- 要求支持自由拖动、一键最小化隐藏到托盘、按钮/右键菜单切换「内存」与「CPU+实时网速」视图、悬停查看详情与 Top 3 进程，并具备 85% 预警弹出与黑匣子日志。

**改动**：
- `src/ram_monitor.pyw`：实现单实例互斥锁、Win32 `GlobalMemoryStatusEx` / `GetSystemTimes` / `GetIfTable2`（过滤 NDIS 滤镜层与回环接口）/ `CreateToolhelp32Snapshot` 采样、`tkinter` 可拖拽无边框置顶悬浮条（Win11 自动圆角）、悬停详情卡片、GDI 动态数字托盘图标与右键菜单、开机自启（Startup `.vbs`）及 85% 异常日志 `ram_alerts.log`。
- `src/启动.bat`：提供无黑框双击启动脚本，自动检测 `pythonw` / `pyw`。
- `src/test_ram_monitor.py`：新增纯逻辑与 Win32 API 单元测试。
- `README.md`：补充安装前提、交互说明与自检命令。

**验证**：
- 运行 `python ram_monitor.pyw --selftest`：13 项检查全部通过（`13 checks, 0 failed`）；
- 运行 `python -m unittest test_ram_monitor.py -v`：9 项单元测试全部通过（`Ran 9 tests ... OK`）；
- 实机 GUI + 托盘联调冒烟测试：正常启动浮窗与 Win32 托盘图标、切换视图（`cpu_net`）、隐藏/恢复及抓取 Top 3 进程均无异常并干净退出。
