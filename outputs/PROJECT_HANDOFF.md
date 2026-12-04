# 项目交接 · 校园跑路线规划 + iPhone 定位模拟

> 最后更新 **2026-12-04**，对应代码 **v0.14**。仓库 <https://github.com/cronaldo70/campus-run-planner>。
> 2026-11-12 那版（MVP 时代，只画线不推轨迹）已归档为 [PROJECT_HANDOFF-2026-11-12.md](PROJECT_HANDOFF-2026-11-12.md)，只在考据「最初怎么起步」时看，操作口径以本文为准。

## 0. 一句话

把「今天想在校园里跑哪一段」变成一条**真人跑出来的轨迹**，通过 `pymobiledevice3` 的 DVT 定位模拟按时间推给 iPhone，让步道乐跑当成真实 GPS 消费。

它不伪造传感器（CoreMotion 拿不到），只把**轨迹层**做到人类水平：真实路网、圆角转弯、横向漂移、配速波动、开放式不闭合、每段路只走一次。

## 1. 三十秒接手

| 我要干嘛 | 打这个 |
| --- | --- |
| 打开界面 | 双击项目根 `启动校园跑.bat` |
| 环境是否就绪 | `启动校园跑.bat check`（Python / 依赖 / 底图 / 手机连接逐项打勾） |
| 界面起不来、要看报错 | `启动校园跑.bat debug`（前台跑，栈留在控制台） |
| 只想画路线、不连手机 | `启动校园跑.bat planner` |
| 改完代码跑回归 | 见 [§10](#10-测试) |
| 打新版本包 | `powershell -ExecutionPolicy Bypass -File tools\pack_release.ps1 -Version v0.14` |

本机环境：Windows 11 x64、Python **3.12.15**（Astral，venv 在 `work\.venv`）、`pymobiledevice3==11.52.1`、Apple Devices `1.1792.39682.0`、Tk 8.6。

## 2. 设备现状（2026-11-25 22:20）

| 项 | 值 |
| --- | --- |
| 当前在线 | iPhone15,5（iPhone 15 Plus）/ iOS **27.0.1**（`24A446`）/ UDID `00008120-000A596A2605A01E` / USB 已配对 |
| 开发者模式 | **false —— 卡在这里**。`amfi enable-developer-mode` 被拒：`Cannot enable Developer Mode while the device has a passcode set.` 必须在手机上手动开（设置 → 隐私与安全性 → 开发者模式 → 打开 → 重启 → 解锁后确认） |
| 步道乐跑 | 已在（`com.lepao.lptiyu`），元数据可查 |
| 上一台机 | iPhone15,3 / iOS 27.2.1（`24B156`）/ UDID `00008120-001204860188C01E` / **已离线**。DVT 在 27.2 与 27.2.1 上都实测可用（4 点回放，`stopLocationSimulation` 正常收尾） |
| 上一台机遗留 | 步道乐跑里一条 **2.50 公里 / 5'25" / 13:33 / 已打卡 2** 的记录停在「跑步记录未上传」，换机后随旧机走，补不了 |

开发者模式关着时 DVT 全部不可用，`dvt screenshot` 会报 `Apple removed this service` 并提示 `sudo pymobiledevice3 remote tunneld`——**这不是 bug，是 DDI 挂不上**。开完开发者模式立刻恢复。

## 3. 一次完整的跑（顺序不能换）

1. USB 连线、手机点「信任此电脑」、开发者模式开着。
2. 手机打开步道乐跑，停在「乐跑」准备页——**打卡点列表在开跑前就可见**（体育馆大门、文典阁西门…）。
3. 界面上点 **「读取手机打卡点（自动规划）」**：截图 → OCR → 名字 → 坐标。
4. 点 **「读取真实起点（自动）」**：脚本先清一次模拟定位、等 3 秒，再截图，用「距你 N 米」反解位置。
5. 填**目标配速 4:40**、最低里程 2.5 公里。填 4:40 是因为 App 会平滑轨迹、起步给得保守，实测手机显示会比规划慢约 **20 秒/公里**（4:40 → 显示 5:00 左右）。
6. 点 **「模拟跑这条路线（手机不用动）」**，窗口开始 5 秒倒计时——倒计时里在手机上点 **「开始乐跑」**。时间对齐实测只差 4 秒（GPX 13:34:23 / App 起录 13:34:27）。
7. 跑完脚本自动发 `stopLocationSimulation`、手机回到真实定位。手机上等记录页弹出 → 点 **「立即上传」**。

**三条铁律**

- 跑步全程手机保持乐跑页面在前台，**别切 App**（后台 10 分钟那次成绩就没存上）。
- **不要用 `dvt launch` 去「拉前台」**——它在会话进行中会把 App 重启，等于打断跑步。
- 「开始乐跑」「立即上传」两个按钮**必须人点**：USB 通道没有触屏注入能力。

## 4. 数据流

```
iPhone 屏幕 ──dvt screenshot──> PNG
                                  │
                    Windows.Media.Ocr (zh-Hans-CN)，行号×10
                                  ▼
                       read_checkpoints.checkpoint_rows()
                         ├ 表头「自由打卡」；表头被吞时靠「距你 + N 米」兜底
                         ├ resolve(): 精确 → ALIASES → 去方向后缀 → 补 楼/馆/园/场/中心/大楼 → difflib 0.78
                         └ 名字 ──> campus.json.labels[name] = (x, y)
                                  │
                  地图带 ──> real_position.map_anchor()：蓝点旁印的地名（如「榴园」）
                                  │
campus.json：3015 节点 / 380 段可走路 / 427 个建筑与水域多边形 / 570 个打卡点名
                                  ▼
        pedestrian_routes.Network.plan(start, checkpoints, via, finish, minimum=2500)
          ├ nearest(): 标点吸附到可走边（path 要比 road 近一倍才优先）
          ├ 多源 Dijkstra，edge 权重 = 1.0(road) / 6.0(path)，出校区 ×8
          ├ Held-Karp / 全排列 定访问次序（起点固定、终点自由）
          └ extension(): 环形尾巴补里程（出去一条路、回来另一条）
                                  ▼
                        路线 [(x, y)…]（局部米坐标）
                                  ▼
        real_run_sim.display(): round_corners 12 m → densify 1.5 m → wobble 1.5 m
                                  ▼
        snap_clear(): 落在水域/建筑的逐点投影回路面（max_snap 30 m）
                                  ▼
        build(): pace_profile(22 s 渐加速 / ±9% / 34 s 收尾) → 每点时间戳
                                  ▼
        save(): outputs/real-run-planner/generated/real-run-YYYYMMDD-HHMMSS.gpx
                                  ▼
        Simulation.play(): DVT setLocation 逐点推送（asyncio.sleep 按时间戳/倍速）
                                  ▼
        结束：location.service.invoke("stopLocationSimulation", expects_reply=True)
```

## 5. 坐标系统（最容易搞混的地方）

两套底图、两套用途，字段名还不一样：

| 文件 | 内容 | 坐标 |
| --- | --- | --- |
| `outputs/run-planner/campus_map.json`（194,550 B） | 旧版规划器用，13 个手工标签 | **局部米** |
| `outputs/real-run-planner/campus.json`（315,234 B） | 实跑版用，855 标签（0 楼内/水域）/ 3015 节点 / 380 段 / 427 障碍 | **局部米** |
| `outputs/real-run-planner/campus.json.bak`（282,920 B） | 只有 15 个手工标签的旧版，回滚用 | 局部米 |

投影（`work/build_labels.py` 与 `outputs/real-run-planner/build_map.py` 用同一套）：

```python
LAT0, LON0 = 31.769, 117.179
METERS_PER_DEGREE = 111195.0
X_FACTOR = METERS_PER_DEGREE * math.cos(math.radians(LAT0))
x = (lon - LON0) * X_FACTOR
y = (lat - LAT0) * METERS_PER_DEGREE
```

反算在 `outputs/run-planner/location_sim.py`：`to_wgs84(point)` **只接受一个元组参数**，`to_map(lat, lon)` 接受两个标量。

`campus.json['labels']` 是 **`[[name, [x, y]], …]` 列表不是 dict**（`checkpoint_reader.read_screen` 要的是 `dict[str, Point]`，调用方自己转）。`Ring` 只有 `.edges` / `.box`，没有 `.points`。

## 6. 源码索引

| 文件 | 作用 | 关键符号 |
| --- | --- | --- |
| `启动校园跑.bat` | 唯一入口，**必须存 GBK** | 无参 / `check` / `debug` / `planner` |
| `tools/doctor.py` | 环境自检，末尾给结论 + 5 条排查顺序 | `check_python` / `check_deps` / `check_data` / `check_device` |
| `tools/pack_release.ps1` | 打包 `dist\campus-run-planner-vX.Y.zip`（不含 venv、不含生成 GPX） | `-Version` |
| `outputs/real-run-planner/real_run.py` | 主界面：避障地图、起点反解、一键模拟跑、工具/帮助菜单 | `Planner` / `VERSION = "0.13"` / `APP_BUNDLE = "com.lepao.lptiyu"` / `note_launch()` |
| `outputs/real-run-planner/real_position.py` | 「距你 N 米」→ 坐标：两圆相交 / 最小二乘 / 镜像解打分 | `circle_pair` / `map_anchor` / `_score` / `candidates` / `resolve` / `read_and_resolve`；`BLOCK_PENALTY=600` `OUTSIDE_PENALTY=400` `MIN_RANGE=20` `MAX_RANGE=1800` |
| `outputs/real-run-planner/read_checkpoints.py` | 截图 → 打卡点名 → 570 名里容错匹配 | `HEADER=re.compile(r"自由打卡")` / `ALIASES` / `resolve` / `note_unresolved` / `MAX_CHECKPOINTS=4` |
| `outputs/real-run-planner/pedestrian_routes.py` | 步行路网：避障、小径加权、里程补足 | `Ring` / `Network.plan` / `Network._walk` / `Network.extension`；`PATH_PENALTY=6.0` `PATH_NEAREST=2.0` |
| `outputs/real-run-planner/real_run_sim.py` | 路线 → 轨迹 → GPX → 回放 | `Site` / `build` / `display` / `snap_clear` / `Simulation` / `parse_pace` / `splits_text`；`MAX_SPEED=60` |
| `outputs/real-run-planner/build_map.py` | 从 `.osm` 重建 `campus.json` | `project()` / `WALKWAYS` |
| `outputs/run-planner/location_sim.py` | 轨迹生成内核（两边共用）+ GPX + DVT 回放 | `round_corners` / `wobble` / `pace_profile` / `build_track` / `play` / `stop_simulation`；`CORNER_RADIUS=16` `WOBBLE=1.5` |
| `outputs/run-planner/checkpoint_reader.py` | 旧版 OCR + 三边定位 | `APP_ALIASES` / `match` / `locate` / `read_screen`；`PUNCH_RADIUS=50` |
| `outputs/run-planner/run_planner.py` | 旧版规划器（菜单里还能开） | `Planner` / `build_track` / `save_track` |
| `outputs/clear_location.py` | 恢复真实定位的唯一正确写法 | `invoke("stopLocationSimulation", expects_reply=True)` + `sleep 8` |
| `outputs/check_gpx.py` · `outputs/tests/test_gpx.py` | 离线校验 GPX | 10 项 unittest |
| `work/build_labels.py` | 从 OSM 生成 570 个打卡点名 | `candidates()` / `nearest_clear()`；`MAX_SPAN=420` `SIDE_MIN_SPAN=25` `SNAP_LIMIT=70` |
| `work/prepare_campus_map.py` | 旧版底图提取（`campus_map.json`） | `project()` |

## 7. 关键参数（改之前先读这一行「为什么」）

| 参数 | 值 | 为什么 |
| --- | --- | --- |
| `PATH_PENALTY` | 6.0 | 高德底图不画 OSM 的人行小径，贴着 `path` 走看着就是横穿草坪。3/6/12 三档实测 6 最优 |
| `PATH_NEAREST` | 2.0 | 吸附标点时 path 要比 road 近一倍才优先，避免标点被吸进小路 |
| `OUTSIDE_PENALTY` | 8.0（road）/ 400（position 打分） | 不出校区；旧版尾段会跳到校外干道 |
| `BLOCK_PENALTY` | 600（position 打分） | 起点不能落在楼里/水里 |
| `WOBBLE` | **1.5** m（原 2.0） | 湖边最近的可走边离水只有 2.9 m，2.0 会把轨迹推进湖里 |
| `CORNER_RADIUS` | 16 m（`location_sim`）；实跑用 12 m | 圆角内切最多 12 m，配 1.5 m 采样后最大转角 180°→48° |
| 采样步长 | 1.5 m | 相邻点位移 < 0.6 m，仍连续可跑；约 1000 点 / 2.5 km |
| 里程预算 | `minimum × 1.02 + 25` 米 | 圆角内切吃掉 1–2%，加 25 m 保证 App 侧不 shortfall |
| `pace_profile` | `warmup=22` s、`push=0.09`、`cooldown=34` s | 对齐用户真实记录 5'09 / 4'27 / 5'46 的形状 |
| `map_anchor` 权重 | ×0.5，上限 150 分 | 蓝点旁的地名是第 4 个约束，用来压掉镜像解（实测把 561.6 m 压到 29.5 m） |
| `difflib` 阈值 | 0.78（实跑）/ 0.55（旧版） | 0.78 才敢在 570 个名字里模糊匹配 |
| `MAX_CHECKPOINTS` | 4 | 实测列表最多 2–4 个；超过直接报错而不是静默漏点 |
| `snap_clear` | `max_snap=30` m | 投影超过 30 m 说明点本身不对，不该硬拽 |
| 倒计时 | 5 秒 | 够人从电脑走到手机点「开始乐跑」 |

## 8. 数据与产物

| 路径 | 说明 |
| --- | --- |
| `outputs/real-run-planner/generated/real-run-*.gpx` | 每次模拟跑一份（~90 KB / 1000+ 点），**已被 `.gitignore` 排除**，含真实轨迹 |
| `outputs/real-run-planner/generated/unresolved.txt` | 匹配不上的打卡点名，App 名单刷新后先看这个 |
| `work/last-launch.log` | 每次开界面追加「时间 + 版本 + 解释器」，窗口没出来时先看它 |
| `dist/campus-run-planner-v0.6 … v0.13.zip` | 已发布的包；v0.6 148 KB 起，v0.12 后 292 KB（含 `tools/doctor.py`） |
| `work/` | 90 个一次性探针/诊断/建图脚本，不是交付物 |

## 9. 踩过的坑（改代码前必读）

**Windows / 脚本**

- `.bat` 必须存 **GBK**（中文 Windows 默认 936）。UTF-8 + `chcp 65001` 会被 cmd 按字节切片读坏，实测报 `'d' is not recognized`、`'_ONLY'`、`'G" 2>&1'`。
- PowerShell 5.1 把无 BOM 的 UTF-8 `.py` 当 ANSI 读，`(Get-Content -Raw) -replace … | Set-Content -Encoding UTF8` 会让全文件中文变乱码且吞掉引号。**改 `.py` 只用编辑器/读写工具**。
- PowerShell 把子进程 stderr 当错误（`NativeCommandError`），`git push` 成功也 exit 1；看输出里 `old..new master -> master` 判断。
- `[System.IO.File]` / `ZipFile.OpenRead` 用**进程 CWD**（可能是 `D:\dshworkspace`），必须传绝对路径。
- `cmd /c bat | Out-String` 会挂住等 pythonw 子进程退出（管道句柄继承）；要用 `Start-Process` 或重定向到文件。
- 杀后台任务时注意 `job_kill` 会连带杀掉它启动的 GUI。

**设备 / DVT**

- **不要用 `dvt launch` 拉前台**：会话已在进行时会重启 App，直接毁掉这次跑步。
- `dvt launch` 只接受位置参数（没有 `--bundle-id`）。
- CLI **没有触屏注入**：「开始乐跑」「立即上传」必须人点。
- Apple 设备打不开 = 残留进程抢 `127.0.0.1:27015`（见过 6 个 `AppleMobileDeviceProcess` + 6 个 Launcher）。杀干净、等 3 秒、从 `shell:AppsFolder\AppleInc.AppleDevices_nzyj5cx40ttqa!App` 重开。
- 清除模拟定位只能用 `invoke("stopLocationSimulation", expects_reply=True)`；上游 `stop_location_simulation` 是 `expects_reply=False`，退出成功但位置不恢复。

**业务 / 算法**

- 步道乐跑的用词不是 OSM 的用词：它叫「体育馆」= `主体育场`，「体育馆大门」= `主体育场南门`。直接模糊匹配会挑到 270 m 外的 `磬苑体育馆东门`。
- OCR 会留空括号：`体育馆大门（）`；同时 `normalise()` 会删「西门/东门」后缀，导致 `文典阁西门` 与 `文典阁` 打平后输给字典里先出现的那个（偏 340 m）。
- 两个距离必然给两个镜像点，必须靠第 4 个约束（蓝点旁地名 / 更多打卡点 / 上一次位置）。
- App 侧里程比规划少约 3%（2.575 → 记录 2.50），配速慢约 20 s/km；这是 App 的平滑与起步保守，不是轨迹错。

## 10. 测试

```powershell
$P = 'D:\gpt\2026-11-12\codex-handoff-ios26-location-test-md'
$py = "$P\work\.venv\Scripts\python.exe"

# 1) GPX 离线校验：10 项（必须先 Set-Location 到 outputs，测试会 import 同目录的 check_gpx）
Set-Location "$P\outputs"
& $py -B -m unittest discover -s tests -v
# 2) 轨迹形状：15 项
Set-Location "$P\outputs\run-planner"
& $py -B -m unittest discover -s tests -v
Set-Location $P
# 3) 场景脚本（都打印 failures 计数，0 才算过）
& $py -B "$P\work\test_real_gui.py"           # 界面 + 菜单 + 2.575 公里断言
& $py -B "$P\work\test_real_start.py"
& $py -B "$P\work\test_auto.py"               # 3 个打卡点 → 2525 米
& $py -B "$P\work\test_road_preference.py"    # 五条 2.5 km 环线 path ≤3%
& $py -B "$P\work\test_track_water.py"        # 水域点 0
& $py -B "$P\work\test_checkpoint_alias.py"   # 别名 / 空括号 / map_anchor / 镜像压制
# 4) 分发包自检（解压到空目录，按陌生人的方式开窗口 + 跑 check）
& $py -B "$P\work\test_release_boot.py"
```

在项目根直接 `discover -s outputs\tests` 会 `Ran 1 test / FAILED (errors=1)`——因为 `test_gpx.py` 要 `import check_gpx`，顶层目录必须是 `outputs` 本身。带 `System.Management.Automation.RemoteException` 那一行是 PowerShell 把 unittest 的 stderr 当成错误，看 `OK` / `FAILED` 判定。

**已知陈旧**（下次接手顺手清）：

- `outputs/run-planner/test_wiring.py` 直接跑会 `ValueError: 请先在地图上完成路线标点。`——它用字符串键 `'start'/'a'/'b'` 塞 points，现在的 `Planner` 不是这套键。
- `python -m unittest discover -s outputs/run-planner` 报 `NO TESTS RAN`：那两个文件不是 unittest 用例，用例在 `outputs/run-planner/tests/`。

## 11. 发布

```powershell
powershell -ExecutionPolicy Bypass -File tools\pack_release.ps1 -Version v0.14
& work\.venv\Scripts\python.exe -B work\test_release_boot.py      # 先验包
gh release create v0.14 dist\campus-run-planner-v0.14.zip --title "v0.14" --notes "……"
```

`real_run.py` 的 `VERSION` 要同步改，界面横幅会显示。已发布：v0.6（读打卡点 + 开放式路线 + 不出校区）→ v0.7（实跑版）→ v0.8（去折线 + 起点反解）→ v0.9（配速对齐）→ v0.10（570 名 + 不穿湖）→ v0.11（只走真实道路）→ v0.12（一个启动器）→ v0.13（起步位置对准）→ v0.14（855 打卡点 + 像素框 OCR 锚点 + 室内起点与异常点兜底 + 未知点自动三点测距 + 侧边栏与弹窗修复）。

## 12. 故障速查

| 现象 | 先看 | 修 |
| --- | --- | --- |
| 双击没窗口 | `work\last-launch.log`、`启动校园跑.bat debug` | 看版本/解释器；缺依赖就跑 `check` |
| `check` 说 usbmuxd 没监听 | Apple 设备能不能打开 | 杀残留 Apple 进程 → 从 `shell:AppsFolder` 重开 |
| 读取打卡点卡住 | 手机是否停在乐跑准备页 | 按钮有 150 秒看门狗会回滚；换页重读 |
| 打卡点识别不到 | `generated/unresolved.txt` | 名字加进 `ALIASES`，或从 OSM 重跑 `work/build_labels.py` |
| 起点偏 500 m | 手机地图蓝点旁有没有印地名 | 有名字靠 `map_anchor`；没有就多读几个打卡点 |
| GPS 信号弱 / 位置不动 | 开发者模式、模拟是否真在跑 | 重跑；别在跑步中 `dvt launch` |
| 轨迹穿草坪 / 穿湖 | 那份 GPX 的 `path` 占比 | `PATH_PENALTY` 是否被改回 1.0；`WOBBLE` 是否 1.5 |
| 成绩没保存 | 手机是否切过后台 | 下次别切；结束立刻点「立即上传」 |
| `dvt screenshot` 报 `Apple removed this service` | `amfi developer-mode-status` | 开发者模式没开 |

## 13. 已知限制

- **无触屏注入**：手机的「开始乐跑」「立即上传」只能人点。
- **无 CoreMotion**：加速度计/陀螺仪/指南针/步数/HealthKit 都补不了。速度与 course 不是传感器读数，是 CoreLocation 从位置序列算的，所以正常。
- **iOS 17+ / Windows only**：定位隧道是 Windows 这套脚本实现的；安卓、Mac/Linux 不支持。
- **一次一台设备**：脚本按「唯一 USB 设备」取，两台手机会串；换机时拔掉另一台。
- **精度**：起点反解 ±10 m 量级（取决于 App 印的距离取整到米）；校园外不规划。
- 步道乐跑服务端的判定无法在本地验证，只能看 App 侧显示（打卡变绿、里程增长、记录页出现）。

## 14. 待办

1. **【阻塞】新 iPhone 开开发者模式**（`00008120-000A596A2605A01E`）→ 复测 `dvt screenshot` / 定位回放 / 步道乐跑是否可跑通。
2. 旧机那条 2.50 km 记录没上传，已随旧机走；新机需要重跑一次。
3. `outputs/run-planner/test_wiring.py` 陈旧：改成新 API 或删掉。
4. `campus.json` 里 10 个 legacy 标签仍落在楼体中心（文典阁/博学北楼/博学南楼/桔园餐厅/榴园餐厅/磬苑体育馆/笃行北楼/蕙园/蕙园1栋/蕙园5栋）——靠 `replan` 的 `nearest()` 兜着，可以重吸附一次。
5. 若这次交接文档算一个变更，打 **v0.14** 并写 Release 说明。

## 15. 外部依赖与许可

- 底图数据 © OpenStreetMap 贡献者，ODbL 1.0；`campus.json` / `campus_map.json` 由 `work/campus.osm`（`bbox=117.1698,31.7578,117.1893,31.7805`）生成。界面上保留署名。
- `pymobiledevice3` 11.52.1，GPL-3.0-or-later；本项目自身 MIT（见 `LICENSE`）。
- 参考产品形态：[suversal/WrapPin](https://github.com/suversal/WrapPin)（iPhone 上的虚拟定位/步行路线工具，Swift 编写，代码不可移植，只借了「单一入口 + 连接诊断 + 版本可见」的产品形态）。
- 步道乐跑合规口径见根 [README.md](../README.md#有效成绩与异常判定)：配速别低于 4:30、别在凌晨、别每天同一条路线、单次里程别总是整 3.00 km。