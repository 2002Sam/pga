# PGA 的 iroh 组网

Mac、Windows 的 WSL2 和 Linux 各自保留 PostgreSQL、工作区和 CLI。每台机器持有一把自己的 iroh 私钥。入网凭证由已配对的 PGA 签发，无需厂商账号。两台机器优先直连，默认使用 iroh 的公共发现与中继基础设施协助连接。中继转发端到端加密的流量。数据同步默认每秒轮询一次，首次传输、离线积压和大文件需要更多时间。文件同步覆盖 PGA 托管目录中单个不超过 32 MiB 的普通文件。隐藏文件、符号链接、依赖目录、含冒号或反斜杠的路径和外部项目目录遵循[同步范围](mesh.md)中的规则。

随包的组网向导优先安装已校验 SHA-256 的官方 iroh 组件。通用部署包覆盖 Apple 芯片 Mac、Linux ARM64 与 x86-64，Windows x64 包覆盖其 WSL2。首次安装 PGA、WSL 或模型 CLI 时仍可能访问各自的软件源。Intel Mac 可使用 Linux x86-64 的 Docker 部署。

一端能够主动连接另一端时，两台 PGA 都可以使用已认证的同一条 QUIC 连接发送请求。这适用于家里的 Windows 或 WSL2 只有内网地址的情况。初次复制和断线补传按日志顺序进行，重连会从已提交的位置继续。首次换设备写入前，等对端游标追平，并在对端看到上一端的修改。

## 从已有数据的电脑开始

1. 在存有 PGA 对话的 Mac 的**现有安装目录**双击 `PGA组网.command`，选择建立网络。PGA 会识别实际监听端口，由项目虚拟环境安装 iroh。当前有本地 Agent 在执行时，向导先在回环地址启动同步，再等待任务结束，把同步交回常驻服务。保留向导窗口直到交接完成。窗口会显示一个有效期 15 分钟的配对码。
2. 把同一版本的部署包解压到 Windows，双击 `PGA组网.cmd`，选择 **2 加入**，将配对码直接粘贴到隐藏输入框。首次安装仍可能需要 Windows 完成 WSL2 的启用和 Ubuntu 用户创建。已有同版基础的 Linux 安装会接收 iroh 程序更新，本机数据和 CLI 登录继续使用原目录。
3. 打开各自的 PGA 网页。在本机的 `/v1/mesh/status` 检查 `transport` 为 `iroh`，`iroh_endpoint_id` 已出现，邻居 `cursor` 追上 `head`，`errors` 为空。在 A 建一条笔记，在 B 修改它，再回 A 核对。运行中的 CLI 仍在执行机上运行。

新加入其他网络的**同步节点**需要空的用户数据库与托管文件目录。已有独立对话的两台机器不会自动合并。已有同一 PGA 网络的节点可以另行配对。同步成员会向已配对的其他同步成员介绍设备公钥，手机网页网关不会收到复制密钥，也不参与介绍。为了让首台电脑下线后其他电脑仍能直连，请先等它们互相出现在状态页并追平。

Linux Docker Compose 部署可在源码根目录用 `bash deploy/linux/iroh-docker.sh` 打开同一向导。旧镜像需先用 `docker compose -f deploy/linux/docker-compose.yml up -d --build` 更新到含 iroh 的版本。容器的设备密钥保存在已有的 `pga_home` 卷中，宿主机默认只在回环地址发布 PGA 的 HTTP 端口。

## 命令行和中继

在已有 PGA checkout 中运行以下命令，Windows 可在 WSL 的 `~/PGA/pga` 执行。

```sh
.venv/bin/python scripts/network.py --role create
.venv/bin/python scripts/network.py --role join
.venv/bin/python scripts/network.py --status
.venv/bin/python scripts/network.py --list-peers
.venv/bin/python scripts/network.py --revoke 对端公钥
```

撤销作用于当前机器。要从整个网络移除设备，在每台持有配对关系的机器上撤销相应公钥。如通过临时同步进程启用组网，旧服务升级前可用 `--status` 查看同样的同步游标。每台机器分别保管 `mesh.yaml` 和 `mesh.iroh.yaml`，备份时连同本机数据库和托管文件一起保存；不要把它们随安装包分发。恢复同一节点要使用原来的密钥。

首次配置可在创建端和加入端分别追加 `--relay https://你自己的中继域名`，使用自托管的 **iroh relay**；追加 `--no-relay` 可使用仅直连模式。已有设备的中继列表在本机私有 `mesh.iroh.yaml` 的 `relay_urls` 中设置，默认值为 `null`，空列表为仅直连。更改后重启本机 PGA。固定网络端口可通过服务环境变量 `PGA_IROH_BIND_ADDR` 指定，默认 `0.0.0.0:28471` 用于加密 UDP。PGA 的 HTTP 服务保持监听回环。只在两台电脑之间交换网络层地址可能受 NAT 或防火墙影响，跨网部署通常应允许中继。要继续使用原有 Tailscale 向导，可选 `--transport tailscale`。已启用 iroh 的节点如需切回原网络，先恢复原来的 mesh 配置或将 `iroh_enabled` 改为 `false` 并重启，再运行旧向导。

在独立的公网 Linux 服务器上，可运行 `bash deploy/iroh-relay/install.sh` 自建中继。向导需要已指向服务器的域名、证书邮箱及允许使用中继的设备公钥，使用 80/443 TCP 端口。可先用默认网络完成配对，从 `--status` 和 `--list-peers` 获取公钥，再在各节点选择同一自托管中继。已运行 Safari 网关时，为这里的独立部署另选服务器或用现有反向代理管理端口。调整允许的设备后，修改本机 `relay.toml` 并运行 `docker compose restart relay`。更多配置见[上游 iroh-relay 部署和访问控制说明](https://github.com/n0-computer/iroh/tree/main/iroh-relay)。

如果 Windows 端持续显示 `ReadTimeout` 且游标停住，请在运行 PGA 的 WSL 发行版内检查到所选中继域名的 HTTPS 连接。Windows 浏览器与 WSL 可能使用不同的网络路径。若直连也无法建立，可为两台节点配置双方都能访问的自建中继。

## iPhone 直接配对

iOS 17.5 及以上可安装随包的 [PGA Companion](../deploy/iphone/native/README.md)。在 Mac 或 Windows 上签发手机专用配对码，在 App 内粘贴。手机通过自己的 iroh 身份连接电脑，打开移动工作区，使用这条路径无需设置公网域名。首次安装到真机需用完整 Xcode 打开 `deploy/iphone/native/PGACompanion.xcodeproj`，选择自己的签名团队和 iPhone，再运行。手机断开后，电脑上的 Agent 可继续运行。

## iPhone 使用 Safari

Safari 通过一个由你控制的 HTTPS 网关访问 PGA。网关是获准操作网页和 Agent 的设备，选用你信任的服务器。Safari 到网关由 HTTPS 保护，网关到 PGA 由 iroh 保护；**网关能读取网页内容**。Mac 与 Windows 的数据同步可独立于这个网关运行。

1. 在希望手机访问的 PGA 节点运行 `.venv/bin/python scripts/network.py --role create --invite-role mobile`。Windows 也可以运行 `.\PGA组网.cmd -Role create -InviteRole mobile`。
2. 在有域名指向、安装 Docker Compose 且 80/443 端口可用的服务器上解压同一个包。运行 `bash deploy/iroh-safari/install.sh`。输入域名、为 Safari 选择密码，再粘贴**手机网关专用配对码**。脚本会建立独立网关身份，配置 Caddy 自动签发 HTTPS 证书。已有网站使用这些端口时，把随包 Caddyfile 的认证与转发规则并入现有 HTTPS 部署。
3. iPhone 用 Safari 打开 `https://你的域名/mobile/`，用户名为 `owner`，输入刚设置的密码。可添加到主屏幕，阅读对话、离线编辑常驻笔记，并进入完整工作区。手机端只需浏览器；网关对应的原 PGA 节点须在线。

网关使用的镜像只包含 Python 运行时、iroh 与网关代码；不需要 PostgreSQL 或模型 CLI。网关密钥和 TLS 证书保存在 Docker 的持久卷中。配置中继时可以使用 `docker compose run --rm --no-deps gateway pair --relay https://你的中继域名`。需要在 iPhone 上运行独立数据库和 Agent 时，参见 [iPhone Linux 客户机部署](../deploy/iphone/README.md)。

## 用一台电脑的 Codex 操作另一台设备

更新并重启两台电脑的 PGA，保留原有的 iroh 配对。在发起端打开「页面 → 设备工作区 · 设备名」。对话使用发起端的 Codex 账号。终端命令和文件读写通过 iroh 交给目标设备上的 Codex 执行器。Windows 部署在 WSL2 中，默认 Shell 和路径来自目标机的 Linux 环境。原生 iPhone Companion 可以进入已配对电脑的完整工作区并发起任务；当前 iOS App 只提供操作界面。

在**接收命令的电脑**打开本机 PGA 的「设置 → 多设备协同」，在发起设备名称旁点击「授权在本机执行命令」。确认设备名称后立即生效，同一位置可撤销。Mac、Windows（WSL2）和原生 Linux 共用此入口；通过向日葵操作时打开接收机自己的 PGA 页面。在容器内运行且浏览器无法访问容器回环地址时，可在容器内使用下面的命令。

通过命令行管理时，在**接收命令的电脑**进入 PGA 安装目录，查看已配对设备，并对选定的发起端授权一次。Windows 在部署 PGA 的 WSL 发行版内执行以下命令，把示例名称换成第一条命令显示的设备名或完整公钥。

```sh
.venv/bin/python -m pga.mesh.workspace list
.venv/bin/python -m pga.mesh.workspace allow "发起设备名称"
```

要收回授权，运行 `.venv/bin/python -m pga.mesh.workspace revoke "发起设备名称"`。授权与撤销即时生效。授权对象可用 PGA 服务用户的身份运行工具，只应授予自己的受信任设备。每个发起端的默认工作目录位于接收端 PGA 安装目录旁的 `device-workspaces/<发起端公钥>/`。进程可以通过 `printenv PGA_EXECUTION_DEVICE` 核对实际执行节点的公钥。

远程执行需要两端都安装支持对应协议的 Codex CLI。目标机只需能运行 `codex exec-server --help`，无需登录模型账号。需要对齐两端版本时，可用 `npm install --prefix ~/.local/share/pga-tools/workspace-codex @openai/codex@0.172.0` 单独安装远程工作区用的 CLI。PGA 优先使用这个目录中的版本，也可在 PGA 服务环境设置 `PGA_WORKSPACE_CODEX` 指向指定的可执行文件。排查连接问题时先检查对端在线和授权，再核对两端的 `codex --version`。已分别验证两端均为 0.146.0、两端均为 0.172.0 时的端到端读写。不同版本的实验协议可能不兼容。

如果目标只能主动出站，PGA 会在同步时向已配对的电脑建立可双向使用的 iroh 连接。目标端授权后，命令也可沿这条返回路径抵达。两端仍需有至少一个方向可通。

「打开对端完整 PGA」仍然使用目标机自己的 Agent 配置。设备工作区与这条入口独立，远程执行不可达时会在对话中报告错误。
