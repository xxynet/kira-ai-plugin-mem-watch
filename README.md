# kira-ai-plugin-mem-watch 内存监控插件

当前版本：**1.1.0**。

KiraAI v3 插件：定时采样进程内存指标（RSS / USS / 线程数 / gc / tracemalloc 可选），
落盘 SQLite，提供 WebUI 趋势曲线页（基线 / 峰值 / 增长速率 / 阈值告警），
用于长期排查 Docker 小内存机器上的内存缓慢上涨与疑似泄漏。

## 目录结构

```
kira-ai-plugin-mem-watch/
├── .gitignore         # 排除运行数据、数据库、日志和测试缓存
├── manifest.json      # 插件元信息（plugin_id / core_version 等）
├── schema.json        # 配置 schema（WebUI 自动生成配置界面）
├── main.py            # 插件主类：采样任务、API 路由、页面注册、告警
├── metrics.py         # 指标采集（/proc 优先，psutil 兜底，读不到降级为 None）
├── memory_trim.py     # Linux/glibc 支持检测及手动 malloc_trim(0) 前后测量
├── storage.py         # SQLite 存储与自动清理（线程中执行，不阻塞事件循环）
├── web/               # 插件自带 WebUI 页面（零依赖、离线可用）
│   ├── index.html
│   ├── style.css      # 深色主题，贴近后台面板风格
│   ├── app.js         # 手写 canvas 折线图，无 CDN 依赖
│   ├── events.js      # 生命周期记录及中英文翻译
│   ├── feedback.js    # 页内错误提示及中英文翻译
│   └── trim.js        # 手动释放按钮、历史记录及中英文翻译
└── tests/
    ├── test_mem_watch.py
    ├── test_lifecycle_records.py
    ├── test_memory_trim.py
    ├── test_trim_ui.cjs
    ├── test_events_ui.cjs
    └── test_page_recovery.cjs
```

## 安装

1. 拷贝整个 `kira-ai-plugin-mem-watch/` 文件夹到 KiraAI 实例的 `data/plugins/` 目录
   （或在 WebUI「插件」→「添加插件」上传 ZIP）。
2. 在 WebUI「插件」页启用插件，无需额外依赖（仅用标准库；psutil 已是 KiraAI 常见依赖，可选）。
3. 启用后侧边栏出现「内存监控」页面（`/page/plugin/kira-ai-plugin-mem-watch/dashboard`）。
4. 修改配置后点「重载」即可热重载生效。

插件根目录下应直接包含 `main.py`、`manifest.json`、`schema.json` 和 `web/`，不要再嵌套一层同名文件夹。
升级插件后重载一次插件，并按 `Ctrl+F5` 强制刷新页面；仅更新前端不会让旧后端开始记录生命周期事件。
插件页面的中英文文案均在插件自己的 `web/` 文件中维护，无需修改或构建 KiraAI 本体前端。

Linux 优先通过 `/proc` 读取内存指标；Windows 上建议确认宿主环境已有 `psutil`，否则部分指标可能不可用。

## 配置项（schema.json）

| 配置项 | 默认 | 说明 |
|---|---|---|
| `sample_interval` | 300 | 采样间隔（秒），最小 30 |
| `enable_tracemalloc` | false | Python 层分配追踪（有开销，需插件重载时开启才生效） |
| `enable_gc_objects` | false | 每隔 N 倍采样周期做一次 `len(gc.get_objects())` |
| `gc_objects_interval` | 6 | gc 对象计数的低频倍数 |
| `max_rows` | 100000 | 最大保留条数，超出自动删最旧（0=不限） |
| `max_days` | 30 | 最大保留天数（0=不限） |
| `alert_enabled` | false | 阈值告警开关 |
| `alert_session` | "" | 告警推送目标会话 SID（如 `qq:gm:123`） |
| `alert_rss_mb` | 600 | RSS 绝对告警阈值（MB） |
| `alert_growth_mb_h` | 10 | 相对基线的增长速率告警阈值（MB/小时） |
| `alert_cooldown_min` | 60 | 告警冷却（分钟），防刷屏 |

## WebUI 页面

- RSS / USS / Python(tracemalloc) 折线趋势图，横轴时间，支持 6h / 24h / 7d / 全部。
- 统计卡片：当前值、基线值、峰值、增长速率（MB/h）、运行时长、线程数与 gc。
- 加载或采样失败时显示页内提示，保留卡片和图表，不覆盖整页；自动刷新继续运行，恢复后清除提示。
  若旧后端响应尚未提供 `events` 字段，生命周期区按空记录显示，其余内存数据仍正常加载。
- 「立即采样一次」按钮（POST `/api/plugin/kira-ai-plugin-mem-watch/sample-now`）。
- 侧边栏使用芯片图标（`Cpu`）；「手动释放空闲内存」区域提供 `malloc_trim(0)` 按钮。
  仅在 Linux 且当前进程提供 glibc 接口时启用；Windows、musl 等不支持的环境禁用按钮并解释原因。
  此操作只尝试归还分配器的空闲页，不执行 `gc.collect()`，也不会清空消息、缓存或存活对象。
  每次记录执行时间、PID、RSS/USS 前后值、观测减少量、原生返回值及调用耗时，支持中英文。
  减少量按「执行前减执行后」计算；内存上涨会显示「增加」，读不到指标显示「不可用」，不会虚报释放量。
  并发任务可能影响测量结果；原生返回 0 表示没有归还空闲页，不是调用失败，返回 1 也不是释放字节数。
  记录存入同一个 `samples.db` 的 `trim_records` 表，刷新页面或重启后仍保留，按所选时间范围展示最近 1000 条。
  旧数据库自动新增此表，保留已有采样和生命周期事件，三类记录分别遵循 `max_rows` / `max_days` 限制。
  接口为 GET `/api/plugin/kira-ai-plugin-mem-watch/trim`（支持情况和记录）及 POST 同路径（手动执行）。
  执行过程在线程中完成，防止重复点击并拒绝重叠请求；插件停止时等待在途操作记录完成后再关闭数据库。
  若数据库写入失败，页面保留本次测量并显示完整错误，项目日志也会记录测量结果；该记录不会因此自动重试执行。
  释放没有固定收益，频繁执行可能增加后续分配开销；当前不提供定时自动执行。
- 页面下方显示生命周期记录，随时间范围切换和刷新同步更新，最多展示范围内最近 1000 条。
  包含插件初始化 `initialized`、系统全部插件加载完成 `loaded`、实例内重新初始化 `reload`、
  系统开始关闭 `shutdown`、插件停止 `terminated`，记录时间、PID、RSS 和进程运行时长。
  WebUI 重载会停止旧实例并创建新实例，因此对应 `terminated` → `initialized` 两条记录。
  `initialized` 表示监控插件初始化，并不代表系统所有模块都已就绪。
  正常系统关闭只记录 `shutdown`，不会再重复记录插件停用；强杀、崩溃或断电无法触发关闭钩子。
  记录持久化于 `ctx.get_plugin_data_dir()` 下的 `samples.db`，重新启动后仍可查看。
  旧数据库自动新增事件表，保留已有内存采样；历史生命周期事件不会补录。
  事件与采样分别遵循现有 `max_rows` / `max_days` 保留限制。
- 图表为手写 canvas，不依赖任何 CDN，离线环境不会白屏；数据接口优先走宿主
  `window.PluginPageContext.api.get/post`（bridge 由 WebUI 自动注入，`ready()` 返回的
  只是 context 数据对象，api 方法挂在 `window.PluginPageContext.api` 上），bridge
  不可用时降级直连同源 `/api/plugin/...`（页面底部显示「直连 API 模式」）。

## 设计要点

- 采样全部通过 `asyncio.to_thread` 执行，不阻塞事件循环；单个指标读取失败只记 None。
- **gc_counts 类型契约**：SQLite 存储与 `collect_sample()` 内部为逗号拼接字符串（紧凑）；
  API 响应（`/current`、`/gc_detail`）统一转为 **int 数组**（`metrics.parse_gc_counts`），
  前端 `parseGcCounts` 对字符串/数组两种形式都兼容（旧响应也能正常显示），无效输入返回
  null 不抛错。`/gc_detail` 空表时 `threads`/`gc_counts` 均为 null，前端安全。
- SQLite 连接带锁 + WAL；超过 `max_rows`/`max_days` 自动清理，freelist 大时 VACUUM。
- 插件 `terminate()` 取消采样任务并等待退出、关闭连接；配置热重载会先干净地停止旧任务。

## 验证

在 KiraAI 项目根目录，使用已安装项目依赖和 `pytest` 的 Python 环境运行：

```bash
python -m pytest data/plugins/kira-ai-plugin-mem-watch/tests -v
```

前端回归测试使用 Node.js 18+，只依赖 Node.js 内置模块，无需 `npm install`：

```bash
node --test data/plugins/kira-ai-plugin-mem-watch/tests/test_events_ui.cjs data/plugins/kira-ai-plugin-mem-watch/tests/test_page_recovery.cjs data/plugins/kira-ai-plugin-mem-watch/tests/test_trim_ui.cjs
```

测试使用临时数据库或模拟页面，不会启动 KiraAI 服务，也不会修改实际采样记录。

## 运行数据与发布

正常运行的数据由宿主通过 `ctx.get_plugin_data_dir()` 提供，保存在 KiraAI 的
`data/plugin_data/kira-ai-plugin-mem-watch/` 下。更新插件时保留此目录即可保留历史采样和事件。

插件 `.gitignore` 排除了本地 `data/`、SQLite 数据库及其 WAL/SHM/journal 文件、日志、
Python 字节码、测试缓存、虚拟环境和 `.env` 本地配置，不会排除源码、WebUI 静态资源、配置 schema 或测试文件。
已有的本地数据不会被删除；`.gitignore` 也不会自动取消已被 Git 跟踪的文件。

发布 ZIP 时仅打包源码、`manifest.json`、`schema.json`、`web/`、README 和所需的测试文件，
不要包含运行数据、日志、数据库或缓存。`.gitignore` 仅影响 Git，不会自动过滤手工生成的 ZIP。
