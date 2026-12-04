# PGA 多机部署与交接

Mac、Windows 的 WSL2、Linux 各自运行 PGA、PostgreSQL 和本机 Agent CLI。任何已经追平的节点都能继续对话。首次从已有数据的 Mac 建网，之后它可以关机。默认的 iroh 传输使用设备公钥配对。旧版 Tailscale 网络继续支持私有 HTTPS。

## 使用当前默认的 iroh 向导

Mac 和 Windows 的双击入口现已默认使用 iroh。当前部署、设备配对和 iPhone 入口见 [iroh 组网指南](iroh.md)。

## 兼容已有的 Tailscale 网络

已有 Tailscale 部署可在 Mac 上执行 `.venv/bin/python scripts/network.py --transport tailscale`，Windows 使用 `.\PGA组网.cmd -Transport tailscale`。在已有数据的节点建立网络，在新节点选择加入，登录同一 tailnet 并使用一次性配对码。iPhone 登录 Tailscale 后，通过该节点的 HTTPS 地址打开 `/mobile/`。

下列命令适用于手动部署，也可用于排查问题。

## 1. 在每个节点准备相同版本

本次部署包为 `PGA-Mesh-部署源码.zip`。在新设备解压到独立目录。Windows 安装 WSL2 Ubuntu 后，在解压出的 PGA 目录内运行 PowerShell 命令 `powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-wsl.ps1`；iPhone 要作为独立节点，则在 UTM 的 Ubuntu 24.04 ARM64 客户机里解压并运行 `bash deploy/iphone/install-utm-se.sh`。现有 Mac 的配置和数据继续使用原目录。

- 已安装的 Mac 在当前 checkout 更新源码、等待运行中的任务结束，在 PGA 目录执行 `.venv/bin/python -m alembic upgrade head`。新安装用 `bash install.sh`。
- Windows 参考 [WSL2 安装说明](../deploy/windows/README.md)。在已启用 systemd 的 Ubuntu 24.04 中运行同一版本，后续命令都在 WSL 的 PGA 目录执行。运行服务的 Linux 用户分别登录需要的 Agent CLI。
- iPhone 通常使用下面第 4 步的移动端。若需要手机本身保存 PostgreSQL、运行 CLI 并提供节点 API，使用 [UTM SE 前台 Linux 节点](../deploy/iphone/README.md)。这个方案需要在手机内安装 ARM64 Linux，尚未通过 iPhone 真机验收。
- 新加入的电脑使用新数据库和空的同步目录。已有独立数据的两套 PGA 之间没有自动合并历史的流程。安装阶段暂时不要用新节点创建自己的用户。所有节点使用相同的代码、数据库迁移版本。

## 2. 开通私网 HTTPS

在各设备登录自己的 Tailscale 网络，把对节点 HTTPS 端口的访问权限定给自己的设备。PGA 的网页可以操作本机 Agent，获准访问网页的设备具有这个权限。Mesh 密钥只保护节点复制接口。

保持 PGA 的监听地址为 `127.0.0.1`。在每台服务端运行以下命令，Windows 的命令在 Windows 主机执行。先确认本机能访问 `http://127.0.0.1:8000/healthz`。如果安装时换了端口，用实际值替换 8000。

```sh
tailscale serve --bg http://127.0.0.1:8000
tailscale serve status
```

记下各节点实际显示的 HTTPS 地址。首次启用可能需要按 Tailscale 的提示启用 HTTPS。下面的 mac 和 win 地址都是占位符。[Tailscale Serve 官方文档](https://tailscale.com/docs/reference/tailscale-cli/serve)

## 3. 配对

先在已有数据的 Mac 的 PGA 目录执行以下命令。每个节点独立生成自己的配置，不要复制整份 mesh.yaml。

```sh
.venv/bin/python -m pga.mesh init --name mac --peer https://win.example.ts.net
launchctl kickstart -k "gui/$(id -u)/local.pga.agent"
.venv/bin/python -m pga.mesh token
```

在 Windows 的 WSL2 里执行以下命令，提示输入密钥时粘贴上一条命令在 Mac 本地显示的值。

```sh
.venv/bin/python -m pga.mesh join --name win --peer https://mac.example.ts.net
systemctl --user restart pga
```

Linux 和 iPhone Linux 客户机也使用 `join`。第三台设备可向任意已上线节点加入。要让三台设备中任意两台都能在第三台离线时直接接管任务，在每台机器上补齐另两台地址，再重启该机 PGA。

```sh
.venv/bin/python -m pga.mesh add-peer --peer https://third.example.ts.net
```

使用前台部署时，用原来的启动命令重启。首次启动会在本机建立数据库同步触发器并把现有记录放进事件日志，数据较多时启动和首次文件扫描需要更久。密钥和本机节点 ID 保存于 checkout 的 `mesh.yaml`，应由运行服务的用户保存；恢复同一台机器时同时恢复其数据库、数据目录和配置。

## 4. 在手机、电脑上使用

- **电脑**打开自己的 PGA 网页。已配对的直接邻居会提供正在运行的回答、截图，待处理的 PGA 工具授权，以及当前 Agent 支持的停止和追加输入操作。运行中的 CLI 留在执行机器。需要处理该机专属的工具授权或查看原生 CLI 记录时，打开执行节点的 HTTPS 网页。
- **iPhone 移动端**在 Safari 打开任一在线节点的 `https://节点地址/mobile/`，通过分享菜单添加到主屏幕。页面默认选择节点所有者。点击对话标题进入完整工作区，点击“查看并缓存最近记录”后可在断网时阅读该对话最近 50 轮。常驻笔记支持离线编辑，恢复连接并打开页面后回写同一个节点。如果服务器版本也发生了变化，界面保留两个版本供选择。不同节点网址的手机缓存独立，待同步的草稿请先在原网址完成同步。
- **切换执行机**时先等上一轮结束，等目标机显示新回答再在目标机输入下一条。如果原机还在生成，可以在另一台电脑或手机上观察和控制它。原机关机将中断它的进程。
- **查看同步状态**可在浏览器打开该节点的 `/v1/mesh/status`。每个已连接邻居应出现在 `peers` 中，`cursor` 等于最近获取的 `head` 表示已读完那次查询时的事件，`errors` 应为空。last_file_scan 显示最近一次完整文件扫描的时间。文件写盘另有扫描周期，交接文件时也检查目标端内容。离线后先重连并观察到前一端的修改，再切换写入端。两台隔离的节点同时修改同一条记录没有自动冲突合并。

## 5. 同步范围与验证

默认每秒向各邻居独立拉取一次。原始事务和事件一并提交，失败事务或回滚的保存点不会传播。接收方把导入与游标写入同一事务，按事件 ID 去重。事件可由第三台节点转发。文件扫描记录修改和删除，日志保留当时版本的文件内容，断网后也能补齐。首次全量同步、大文件或多跳传输的时间取决于数据量与连接。

| 会复制 | 在每台机器独立维护 |
| --- | --- |
| PGA 用户、会话记录、分类、项目元数据、知识记录、页面、备忘、常驻笔记 | CLI 安装与登录、模型配置、操作系统权限、外部工具、运行中进程 |
| PGA 管理的 `state/pages`、知识上传目录、`notes/{memos,pad,timetables,inputs,knowledge}`、默认 `workspaces` 下单个不超过 32 MiB 的普通文件 | 外部项目目录、源代码 checkout、隐藏文件、符号链接、依赖目录、超限文件、浏览器本地偏好 |
| 在线的直接邻居上，PGA 自己发起的实时运行状态 | 原生 CLI 导入的历史、工作队列、配额计数、审计和机器快照 |

外部项目要在目标机准备相应目录和工具。复制数据库中的项目条目会保留外部路径。托管目录中的常见结构化路径由节点换算为本机路径。节点日志持久保留数据库与文件版本，会随编辑量增长；目前没有自动清理或缩短历史的功能。

用向导建立网络时，首台电脑保留原有后台调度，加入的电脑只启动交互 API 和本机 CLI 连接。手动建网默认关闭周期任务。迁移调度时，先在原节点停用，再在选定的一台常开节点的 mesh.yaml 设置 `background_worker: true` 并重启。手动交接前也应留意后台任务是否在修改同一项目。

**验收步骤**　在 Mac 新建对话并添加一条笔记，在 Windows 打开同一用户检查内容。在 Windows 追加内容，再到 Mac 确认。关掉 Windows 的 PGA 服务，在 Mac 修改一段内容，重启 Windows 服务后检查是否追平。最后在 iPhone 打开 `/mobile/` 缓存对话，断网重开页面，写常驻笔记，联网后在电脑核对内容。

## 6. 为下一台电脑制作部署包

在已经验证过的 PGA 源码目录执行下列命令（Python 3.11 或更高）。生成的 `PGA-Mesh-部署源码.zip` 可供多台电脑复用。每台电脑都在自己的磁盘上解压后运行入口。Windows 使用 `PGA组网.cmd`，Mac 使用 `PGA组网.command`。首台有数据的电脑创建网络，后续的新节点都选择加入。设备身份、登录和配对码在目标机上单独生成。

```sh
python3 scripts/package_mesh.py
```

部署包按清单收录程序、迁移、网页和安装脚本。打包时会验证 ZIP 并输出 SHA-256，可用来核对传输的副本。Mac 上也可以用项目的 `.venv/bin/python` 打包。

如果目标机拉取数据库镜像困难，可在装有 Docker、能访问镜像仓库的电脑上准备带数据库镜像的部署包。以下示例适用于 x64 Windows 的 WSL2，ARM64 目标机把 `linux/amd64` 换成 `linux/arm64`。使用与目标架构对应的单平台 `docker save` 归档。

```sh
docker pull --platform linux/amd64 pgvector/pgvector:pg16
docker image save --platform linux/amd64 -o pgvector-pg16.tar pgvector/pgvector:pg16
python3 scripts/package_mesh.py --postgres-image pgvector-pg16.tar --output PGA-Mesh-x64.zip
```

在使用安装器自带 PostgreSQL 的部署中，脚本会复用目标机已安装的镜像，或校验随包镜像的 SHA-256 和平台后导入。数据库镜像以外的 WSL、Python、Agent CLI 和 Tailscale 等依赖仍需各自的安装来源。iPhone 日常使用可直接通过 Tailscale 和 Safari 打开已配对节点的 `/mobile/`。
