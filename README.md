# Mihomo Proxy Stack

一个基于 `mihomo + MetaCubeXD + Sub-Store` 的单机代理管理项目。

专门为无界面的Linux操作系统使用，市面上主要都是客户端软件导致没法在无界面的操作系统上运行，故做了web版本以保证跨平台的兼容性。

启动后直接打开 `3001` 面板即可使用。导入订阅、更新订阅、切换配置这些操作，都可以在面板左侧的 `订阅` 页面完成。

## 组件

- `mihomo`：代理核心
- `MetaCubeXD`：主控制面板
- `Sub-Store`：订阅源管理与导出
- `mihomo-sync`：订阅同步、流量缓存、面板管理 API

当前组件版本（2026-12-24）：

| 组件 | 版本 |
| --- | --- |
| Mihomo | 1.19.35 |
| MetaCubeXD | 1.281.1 |
| Sub-Store | 2.45.0 |
| Nginx | 1.31.11 |
| Python | 3.12.16 |
| Requests | 2.34.2 |

外部镜像和 Python 依赖使用固定版本。升级组件时同步修改 Compose、Dockerfile 和远程脚本中的镜像版本；
部署脚本会拉取指定镜像，并通过 `docker compose build --pull` 刷新基础镜像，构建成功后再重建服务。

## 当前使用方式

启动后访问：

- 面板地址：`http://<你的主机IP>:3001`

进入面板后：

1. 在左侧导航点击 `订阅`
2. 在订阅页直接填写订阅链接
3. 点击 `下载并应用`
4. 后续可以在同一页完成：
   - 更新当前订阅
   - 切换已有订阅
   - 删除订阅
   - 查看已用 / 总量、有效期、订阅更新时间

手机接入时，在 `订阅` 页顶部的「手机自动代理」中点击「复制自动代理地址」，
展开「iPhone 设置方法与地址调整」即可查看手机上的设置步骤。

## 快速启动

首次启动或升级后启动，直接运行本地一键脚本：

```bash
scripts/upgrade-local-mihomo.sh
```

该脚本会执行完整打包启动流程：

1. 校验本地工具和 MetaCubeXD 面板资源
2. 拉取指定版本的镜像、刷新构建基础镜像，构建成功后重建整个 stack
3. 等待 `3001` 面板可用
4. 校验 MetaCubeXD 版本和本项目注入内容

首次启动和后续升级都走这个脚本，不需要手动执行 Docker Compose 启动命令。启动完成后访问：

```text
http://<你的主机IP>:3001
```

## 远程一键部署

先复制本地配置模板并填写远程服务器信息：

```bash
cp scripts/upgrade-remote-mihomo.local.env.example scripts/upgrade-remote-mihomo.local.env
```

然后执行：

```bash
scripts/upgrade-remote-mihomo.sh
```

远程脚本会在本地构建项目自定义镜像，同步当前项目文件和镜像到目标目录，并在远程重建整个 stack。`scripts/upgrade-remote-mihomo.local.env` 包含远程账号等敏感配置，已被 `.gitignore` 忽略，不要提交。

`REBUILD=0` 只跳过外部镜像拉取，仍会在本地构建项目自定义镜像并重启远程 stack，确保面板注入脚本和同步服务代码生效。

查看远程服务状态：

```bash
scripts/upgrade-remote-mihomo.sh status
```

## Ping0 IP 纯净度检测

在自定义策略组里点 `测试已选（延迟 + Ping0）`，每个已选节点会测出延迟和 Ping0 风控值/纯净度。

检测按顺序尝试这些链路，**默认不需要人工做任何事**：

1. **直连抓取**（默认首选）：把出口切到目标节点后直接拉 `ping0.cc` 首页，读服务端渲染
   出来的数据（多数节点直连一次就成功，约 2 秒出结果）。
2. **借道查询指定 IP 页**：如果当前出口访问首页被 Cloudflare 拦截，会尝试借默认出口
   （或 `PING0_LOOKUP_VIA` 指定的节点）查询 `https://ping0.cc/ip/<ip>`。
3. **备用数据源**：上面都走不通时改用不需要验证码的公开接口
   （`ip-api.com`）。它给不出 ping0 的风控百分比，但「是不是机房 IP、是不是已知代理
   出口、ASN、位置」这些纯净度的硬指标能确定，面板会标注`风控待定`并说明原因。

说明：

- **同一出口 IP 的结果会复用**：多个节点常常共用同一个出口（机场 NAT 出口、故障转移落到
  同一台机器），检测前先用一次轻量请求确认出口 IP（`ipv4.ping0.cc`），命中缓存就直接返回。
  缓存按出口 IP 索引，落在 `.ping0-cache.json`，重启后仍然有效；
  面板里会标注「复用 N 分钟前的结果」，并有「重新检测（忽略缓存）」按钮强制刷新一次。
- **整份缓存可以一键清掉**：「已选节点顺序」标题栏里的`清除 Ping0 缓存`（节点详情面板里
  也有`清除全部缓存`）会清空后端全部条目并提示清了几条。
- **请求频率是最关键的变量**：密集检测会把整段出口打成高风险，默认已带节流与冷却重试。

相关配置（`config/stack.local.env`）：

```text
PING0_FALLBACK_SOURCE="ip-api"       # 被挡时的备用数据源，填 off 表示禁用
PING0_MIN_INTERVAL_SECONDS="2"       # 两次访问 ping0.cc 的最小间隔，别把出口打成高风险
PING0_AUTO_RETRY="1"                 # 被 Cloudflare 挡住后自动冷却重试的次数
PING0_RETRY_COOLDOWN_SECONDS="20"    # 每次重试前冷却的秒数
PING0_CACHE_TTL_SECONDS="21600"      # 出口 IP 结果复用有效期（秒），填 0 表示每次都重测
```

## 红果短剧直连

`config/direct-rules.list` 保存红果短剧及其共用的番茄接口、图片和视频域名。
同步程序会把这些域名的 `DIRECT` 规则放在订阅规则之前；面板更新订阅、切换本地快照、
自动同步或回退缓存时都会重新应用，避免被订阅覆盖。共用这些域名的番茄服务也会直连。

在面板中使用 **规则模式**；全局模式不会执行域名分流。修改列表后，在面板中更新当前订阅即可应用。
手机通过 Wi-Fi 手动设置代理时，这里的直连表示由 Mihomo 主机直接访问目标服务。
如果 App 本身拒绝系统 HTTP 代理，服务端直连规则无法改变手机的代理设置，需要在手机端配置代理例外。

iPhone 可以将「设置 → Wi-Fi → 当前网络 → 配置代理」改为「自动」，URL 填写：

```text
http://<你的主机IP>:3001/manage-api/proxy.pac
```

在面板 `订阅 → 手机自动代理` 中可以直接复制这个地址。页面保留当前面板的主机和端口；
从 `localhost` 或 `127.0.0.1` 打开时，会尝试使用主机的局域网 IP。
如果主机有多个网卡或端口映射，可在展开的说明中调整「手机可访问的面板地址」后再复制。
局域网 HTTP 面板也支持复制，浏览器不允许自动复制时会选中地址供手动复制。

保存后重新连接 Wi-Fi，并彻底关闭后重新打开 App。自动代理使用同一份域名列表，
匹配的红果请求由手机直接访问，其余请求继续通过当前主机的 Mihomo 混合代理端口。
需要使用手机能访问的主机 IP 或域名，不能填写 `localhost`。
这只能绕过代理；如果同一 Wi-Fi 在关闭代理后仍无法访问，仍需检查该网络或手机的 DNS 等设置。

## Windows 单文件版（免 Docker）

项目支持打包为**真正的单文件** `MihomoStack.exe`（Windows x64），直接放桌面双击即可运行，无需在旁边放任何配套文件夹，也无需安装 Python / Node / Docker：

- 内置组件：Go 启动器（无黑框 + 系统托盘 + Windows Job Object 退出自动清理子进程 + 单实例互斥 + 本地反代，完整兼容 `/backend/` WebSocket、`/manage-api/` 和 `/substore/` 路径重写），以及内嵌压缩包 overlay 中的官方 `mihomo.exe`、精简便携 `python.exe`（共用同一份 `scripts/auto_sync.py`）、精简便携 `node.exe` + Sub-Store、已注入补丁的 MetaCubeXD 静态前端与 Geo 数据。
- 首次运行与升级：双击后先亮出系统托盘图标并静默释放运行时到 `%LocalAppData%\MihomoStack`，之后每次双击直接复用秒开；替换为新版 `MihomoStack.exe` 时会自动校验 SHA-256 指纹并原子更新运行时与默认模板，**严禁覆盖** `config\stack.local.env`、`config\proxy-group-overrides.local.json`、`config\generated.yaml`、`config\*.local.*`、`sub-store-data\`、`logs\` 等个人配置与数据。若同目录已有完整 `bin\mihomo.exe` 与 `scripts\auto_sync.py`，则自动切换为便携目录模式。
- 默认仅监听 `127.0.0.1` 以避免防火墙弹窗；如需局域网/手机接入，可在托盘右键「打开配置目录」后，在 `stack.local.env` 中设置 `LISTEN_HOST="0.0.0.0"`、`MIHOMO_ALLOW_LAN="true"`、`MIHOMO_BIND_ADDRESS="*"`、`CONTROLLER_ADDR="0.0.0.0:19090"` 并通过托盘菜单重启。
- 本地构建：

```bash
bash scripts/build-windows-portable.sh
```

- 默认产物为 `dist/MihomoStack.exe`（构建脚本会自动校验内嵌 SHA-256 并排除所有 `*.local.*`、`.env`、缓存与运行期配置）；如需同时生成绿色目录压缩包，可加 `BUILD_PORTABLE_ZIP=1`。
- 仓库同时提供了 GitHub Actions 打包工作流 `.github/workflows/build-windows.yml`，支持手动触发或推送 `v*` 标签自动产出 `dist/MihomoStack.exe`。

## 默认端口

- 面板端口：`3001`
- Sub-Store 原始端口：`3002`（Windows 便携版内部后端端口：`3012`）
- Mihomo 控制端口：`19090`
- Mihomo 混合代理端口：`7890`

## 常用命令

```bash
scripts/upgrade-local-mihomo.sh
scripts/upgrade-local-mihomo.sh status
docker compose ps
docker compose logs -f mihomo
docker compose logs -f mihomo-sync
docker compose logs -f sub-store
docker compose logs -f metacubexd
```

## 说明

- 真实订阅地址、节点数据和缓存都会保留在本地
- 仓库内静态基线配置是 `config/base.yaml`
- 运行期生成的订阅配置是 `config/generated.yaml`，该文件不会纳入版本控制
- 一键部署脚本会先拉取外部镜像，拉取失败会停止部署，避免复用旧镜像。默认不限制拉取时长；需要强制限制时可用 `PULL_TIMEOUT_SECONDS=300 scripts/upgrade-local-mihomo.sh`
- 自定义注入文件位于 `ui-overrides/metacubexd/`，镜像构建时会覆盖到 Nginx 静态目录并 patch `index.html`
- 如果浏览器没有立刻看到最新界面，强刷 `3001` 页面即可
