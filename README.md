# Actions-OpenWrt

这个仓库从 Lean `master` 构建两套共享同一源码锁的精简路由固件：

- NanoPi R4S：RK3399、原生 Lean 启动链与网口 IRQ 策略、ARMv8 CRC/crypto、R8168、PWM fan、512 MiB LZ4 zram。
- N5105 PVE：`x86-64-v2 + mtune=tremont`、squashfs combined EFI、VirtIO NET/SCSI、I225/igc 直通、4 队列与 irqbalance。

两者共用 firewall3/iptables、用户固定的 GCC 15、精简应用与 BBR（有可信移植时使用 BBRv3）。手动、定时和本地构建默认按目标分别选择 Lean 原生支持的最高内核系列；精确 point release、源码哈希及实际 stable/testing 通道在本轮 source lock 记录。当前配置实际使用的通用 package 统一来自每轮锁定的 `openwrt/packages@master`；GMP、PCRE2、F2FS tools、MTD 以及 Lean 缺失的官方 CycloneDX image generator 从同一轮锁定的 OpenWrt 官方 core 窄同步。旧 `wol` CLI、current `small/tcping`、R4S ZRAM backend guard 和共享 image manifest 只保留经真实构建证明必要的窄语义兼容；系列相关规则只消费本轮 source-lock 的 selected kernel，不固定 point release，不降低全局编译器，也不覆盖整份 Lean 核心文件。完整设计、取舍依据和验收规范见 [构建架构](docs/CON-001-architecture.md)。

## 构建模型

一次 `all` 构建遵循同一条事务链：

```text
解析 Lean/feeds/最新稳定产物 -> source-lock.json
                              -> R4S 完整构建与验证
                              -> N5105 完整构建与验证
                               -> 聚合为 draft Release
                               -> 重新下载全部资产并验 SHA/契约
                               -> 删除本次 Actions 中转 artifact
                               -> 公开同一个 Release
                               -> 成功后保留最近 6 个生产 Release
```

`prepare` 只解析一次所有浮动输入。两个 build job 随后只使用完整 Git commit、精确 release URL 和 64 位 SHA256，不读取 branch HEAD、GitHub `latest/download`，也不接受 `PKG_HASH:=skip`。正式路径固定为 source lock、最终 config、固件交付、Release 回下载四层门禁；失败诊断保留 7 天，未完成的 draft 不公开，也不清理已有生产版本。成功事务在 Release 回下载复验后删除当次 Actions 中转 artifact，Release 才是长期下载与回滚入口。

## 使用方法

1. 在 GitHub Actions 中选择 `OpenWrt Firmware Build & Release`。
2. 点击 `Run workflow`。
3. `kernel_channel` 默认 `latest`：分别比较每个目标的 stable、testing；也可显式指定其中一个。所选内核确认不存在可信 BBRv3 移植才使用原生 BBR；来源访问、校验或应用异常必须失败。
4. 任意分支选择 `profile=all` 都会构建两个平台并发布正式 Release；`all-verify` 双平台构建与成品验收但不发布；`r4s` 或 `x86-n5105-pve` 只构建对应 Actions artifact。
5. 通常把四个版本输入留空，resolver 会选择：
   - 仍受支持的最高 HAProxy LTS 分支最新 patch release；
   - 最新 AdGuardHome stable；
   - 独立 Xray、SmartDNS、MosDNS v5 与 ddns-go v7 的官方正式源码；
   - `Loyalsoldier/geoip` 的最新 `geoip.dat` 和 `Loyalsoldier/v2ray-rules-dat` 的最新 `geosite.dat`。
6. 需要故障回滚时才填写精确 `haproxy_version`、`adguardhome_version`、`geoip_tag` 或 `geosite_tag`；resolver 仍会获取并验证真实 hash。

默认分支发布使用 GitHub 内置 token。当非默认分支相对默认分支修改了 workflow，GitHub API 要求一个同时具有仓库与 workflow 写权限的凭据；workflow 只在 Release jobs 中使用仓库已配置的 `ACTIONS_TRIGGER_PAT`。

`OpenWrt Upstream Update Monitor` 每天 03:27（`Asia/Shanghai`）做一次约半分钟的轻量解析，每周一固定把最新完整 source lock 交给双平台构建。其他日期只在最近正式 Release 到当前发生重大兼容变化时提前构建：selected kernel target/channel/series、Git 来源身份、受控组件的 `major.minor` 兼容线、BBRv3 算法 commit 或 port 拓扑。选定官方安全配方源码树内容变化同样提前验证；普通 Lean/feed commit、kernel point release、组件 patch release 和 Geo 日期 tag 由周构建吸收。派发不是成功，始终用最新公开 Release 为基线，同一未交付重大变动最多两次自动尝试。监控从已正式交付的轻量 metadata 核查实际安装源码，无需下载固件。需要立即构建时直接手动运行 `OpenWrt Firmware Build & Release`，没有第二套强制更新入口。

## Profile 如何维护

仓库只有三层配置名，不保留旧 `x86` 别名：

```text
profiles/common/             两个平台共享的包、工具链、契约和 rootfs overlay
profiles/r4s/                R4S target、CPU flags、硬件包和运行时设置
profiles/x86-n5105-pve/      N5105 PVE target、CPU flags、硬件包和运行时设置
```

- 共享/设备必选包与值为 `y` 的公开 Kconfig 只写入对应 `required-packages.txt`，renderer 自动生成正选择；不在 `config.seed` 再抄一份。
- target、镜像布局、CPU flags、数值/字符串和不能由 package 清单表达的功能选项写入 common 或设备 `config.seed`；renderer 会拒绝与派生 symbol 重复所有权。
- 不允许进入 manifest 的包只写入 `forbidden-packages.txt`；其中 `exact:` 规则自动成为 Kconfig 负选择。首次 `make defconfig` 后还会统一清理已禁父包遗留的 `CONFIG_PACKAGE_<parent>_*` 正选择，再次 defconfig 并复验；普通精简不删除源码。
- rootfs 文件放在对应 `files/`。common 与设备层同路径会直接失败，不允许静默覆盖。
- 同一 Kconfig symbol 或 required/forbidden 规则不能同时归 common 与设备层所有。
- 会随 Lean 漂移的上游源码语义与对应 profile 放在同一目录的 `semantics.json`：common 只影响共享上游能力，设备文件只影响对应 profile。规则使用动态 `{kernel_series}`/`{kernel_version}` 与语义 glob，不保存某轮 kernel 版本、commit、hash 或 patch 文件名；`target/linux/prepare` 后验证本轮锁定 Lean tree、feeds 和已经应用 patch 的 kernel source。仓库内 rootfs 脚本自身是唯一事实源，不在 semantics 或测试中逐行复述；backport 消失但同等能力已经进入 upstream source 时，可以由同一条 alternatives 合同证明。
- `scripts/profile_model.py` 是 profile 发现、common/device 合并、env、正负 Kconfig 派生和最终 package 集合判定的唯一实现；`render-profile.sh` 与 `check-profile-contract.sh` 只是薄 CLI。workflow、update checker 与测试都从 profile 目录自动发现集合，没有 R4S/N5105、包名、CPU flags 或网络值分支。

`profiles/common/providers.tsv` 是当前产品重复 package provider 的唯一合同。HAProxy 来自官方 packages；PassWall app 来自 canonical `passwall` feed；MosDNS app/core 来自 `sbwml`；SmartDNS 服务端来自官方 `packages`，其 LuCI 应用与 AdGuardHome 来自 `kenzo`；PassWall 依赖按合同在 `xiaorouji` 与 `small` 中唯一选择。真实冲突目录会被精确移除，随后从 source-lock 枚举并重建全部 feed 索引。Geo 数据角色与来源映射只定义在 `profiles/common/geodata-sources.json`：`v2ray-geodata` 同时产出 `v2ray-geoip` 与 `v2ray-geosite`，resolver、validator 和 applicator 共用该合同，把两个 download block 改写成 Loyalsoldier 载荷的当轮精确 tag、URL 与 SHA256。

feed 索引覆盖全部锁定源，但安装阶段只提交当前 profile 的 required package，并由 OpenWrt feeds installer 递归展开 source/build/runtime dependency。未使用应用不会进入 Kconfig，也不会因为它们自身陈旧而扩大维护范围。

自定义 Feed 统一从 `feeds.custom.conf` 解析并在每轮冻结 commit。同名 `packages` 条目明确覆盖 Lean 默认 packages 为 OpenWrt 官方 master；`small`、`kenzo`、`sbwml` 使用用户指定上游，PassWall 使用 canonical `Openwrt-Passwall` 组织。配置中的 `main`/`master`/默认分支是浮动跟踪策略，不是永久版本锁；incoming source-lock 必须逐项匹配这些静态身份。

官方 source-upstreams 策略及受限安全配方 overlay 见[现有架构 §6.1.1](docs/CON-001-architecture.md#611-来源分层与原始源码持续追踪)。保留 Lean/fw3/内核 ABI 合同，只对可验证真正上游直接锁版本与 hash；其余来源差异通过实装 provenance 观察，不盲升。

## 固件内容与边界

共同应用包括 LuCI、PassWall（Xray（含 Hysteria2）/HAProxy/geodata）、MosDNS、SmartDNS、AdGuardHome、ddns-go、nlbwmon、ARP 绑定、ttyd、iptables UPnP、WOL、CoreMark、htop、lsof 和 SFTP server。

MosDNS 出厂 GeoIP 默认采用完整版（geoip），与编译阶段 GeoIP 数据一致；保留用户已有 UCI 配置。IPv6 保留原生双栈、DHCPv6/RA 与 NAT6，取消 ipv6helper 集合包及无需求的 6in4 隧道。网络唤醒保留 LuCI 与 etherwake，取消重复 wol CLI。

明确排除 default-settings、Docker、Samba、旧 DDNS scripts、VLMCS、VSFTP、OpenList、qBittorrent、ZeroTier、HomeProxy、Nikki、Mihomo、SSR Plus、firewall4/nftables、TurboACC、natflow、SFE 和第二套 BBR package provider 等不在需求内的组件。

固件只拥有安全、可解释的出厂默认：

- LAN `192.168.2.1/24`，DHCP 从 `.32` 开始、`limit=232`、租期 12 小时；WAN DHCP、WAN6 DHCPv6-PD；LAN 用 RA/DHCPv6 server 发布独立委派前缀，不把 WAN 链路前缀 relay 到客户端；不写死物理 `ethX`。
- R4S 与 N5105 的 squashfs block-root 镜像同时保留 `mkfs.ext4`（`e2fsprogs`）与 `mkfs.f2fs`（`mkf2fs`）；两个 formatter recipe 从同一轮锁定的官方 OpenWrt core 窄同步以保持 GCC15/C23 兼容。首次启动由本轮 Lean fstools 按 rootfs_data 大小选择格式并创建持久 overlay，不因此引入分区或自动挂载工具。
- `Asia/Shanghai` 和启用 NTP client，保留上游 NTP server 列表。
- `fq`、16 MiB socket buffer 上限。
- 在 LuCI「网络 → 防火墙」管理软件流卸载、全锥形 NAT 和 TCP 拥塞控制。新装默认软件流卸载开启、硬件卸载关闭、使用 `FULLCONENAT` 和 `bbr`。页面和 `/etc/config/firewall` 始终使用同一个 `bbr` 选项，FW3 直接应用该值。升级保留已有防火墙设置，只有缺少 `firewall.tcpcca` 时才迁移原 TurboACC 的 CCA 值。
- 不内置固定 root 密码、不关闭签名校验、不添加私有软件源、不开放 WAN 管理入口。

AdGuardHome、MosDNS、SmartDNS、dnsmasq-full 和 PassWall 都会被编译，但 DNS 端口、上游、缓存、规则、节点、订阅和凭据是用户常用的设备运行时配置，不烘焙进两台设备共用的镜像。它们应按设备实际 UCI/YAML、socket、iptables redirect 和完整查询链验收。

PassWall 在关闭 DNS 劫持并复用系统 dnsmasq 时会通过 UCI `addnmount` 声明生成规则目录。common patch 让 Lean 的 dnsmasq init 把存在的目录纳入只读 procd jail mount，并忽略已经消失的临时路径；PassWall feed 补丁在启停和 DNS 模式切换时先清理旧声明、只登记真实存在的目录。ipt2socks 的双栈监听和线程参数沿用 PassWall 与 ipt2socks 上游默认值。Kenzo feed 补丁让 AdGuardHome redirect 按 LAN 入接口覆盖 IPv4/IPv6 TCP/UDP 53，在 mangle 阶段阻止 PassWall TPROXY 抢先接管 DNS，并在同一生命周期内把路由器默认 resolver 发往 IPv4/IPv6 loopback 53 的查询汇聚到同一 AdGuard 端口，不维护第二个隐藏开关；规则变更使用进程锁串行化，清理时会删净历史重复项。官方 packages feed 上的 SmartDNS package patch 还会在启动脚本追加隐式 loopback 监听前先去重，避免显式 `bind_device_name='lo'` 生成两组相同 UDP/TCP bind。这些补丁不写入设备运行时 UCI/YAML 中的 DNS 上游、监听端口、过滤规则或代理节点；无环配置前提与迁移顺序见架构文档 10.2.1。

PassWall 自行生成并管理 HAProxy 实例；common factory defaults 禁用官方 HAProxy 软件包自带的示例服务，避免无用途地在所有接口开放 `60000/tcp`。PassWall HAProxy 的运行时健康检查 URL 必须覆盖实际要保障的目标能力，不能用一个更宽松、与故障站点无关的探针替代。实际 AdGuardHome 由其 LuCI 集成服务管理。

BBRv3 同时适用于本机 IPv4 TCP 与 IPv6 TCP。Linux 的 IPv6 TCP socket 同样进入通用 `tcp_init_sock()` 和 `tcp_congestion_ops`，所以源码位于 `net/ipv4/tcp_bbr.c` 不代表“只支持 IPv4”。它不接管 UDP/QUIC，也不会改变普通 NAT 转发连接在 LAN 客户端/远端服务器上的端到端拥塞控制；PassWall/Xray 在路由器本机建立的 TCP outbound 才会直接使用它。

Lean 会通过 `CONFIG_MODULE_STRIPPED` 剥离普通 `MODULE_VERSION`。构建保留这项全局体积优化，只在本轮 BBRv3 provider 仍使用该宏时自动安装一个单行 companion，以 direct `MODULE_INFO` 保留 BBRv3 的 `version=3`；若上游已经处理则自动跳过。随后对构建树中每一份 `tcp_bbr.ko` 直接读取 `.modinfo`，不会仅凭源码文本判定成功。

PPP TX scatter-gather 随 Lean 内核继承，不为旧系列强加私有回移。PPP/PPPoE 基础功能和既有的 GRO/GSO 合同不变。

## N5105 PVE 前置条件

推荐 VM 合同：

```text
machine: q35
bios: ovmf
cpu: host
sockets: 1
cores: 4
balloon: 0
disk: VirtIO SCSI single + iothread + discard
LAN: 一个 VirtIO NIC，multiqueue=4
WAN: 一个 I225/igc PCIe passthrough
serial0: socket
```

首次启动脚本按 `ethtool -i` 识别唯一 `virtio_net=LAN`、唯一 `igc=WAN`，把两侧设为 4 combined queues 后关闭 packet steering。缺接口、重复接口或任何一侧无法达到 4 队列时脚本保留并在下次启动重试，不用 RPS fallback 掩盖错误的 PVE 配置。

该固件要求 x86-64-v2；正式 guest 应确认 SSE3、SSSE3、SSE4.1、SSE4.2、POPCNT 和 CMPXCHG16B。`cpu: host` 还应暴露 AES/PCLMUL/SHA，供 OpenSSL runtime dispatch 使用。

## 本地验证

仓库静态与 fixture 测试：

```sh
bash -n diy-part1.sh diy-part2.sh scripts/*.sh tests/test-*.sh
find profiles -type f \( -path '*/etc/uci-defaults/*' -o -path '*/etc/hotplug.d/*' \) \
  -print0 | xargs -0 bash -n
python3 -m py_compile scripts/*.py tests/*.py
for test in tests/test-*.sh; do bash "$test"; done
for test in tests/test-*.py; do python3 "$test"; done
while IFS= read -r profile; do
  bash scripts/check-profile-contract.sh "$profile"
done < <(bash scripts/render-profile.sh list)
```

真实 resolver（会访问上游并下载受控 release 做 hash 验证）：默认使用 `latest`，按设备选择最新兼容内核。仅在有意诊断或限制通道时显式传 `stable` / `testing`；复现历史版本应使用该 Release 附带的原始 `source-lock.json`，而非重新解析浮动输入。

```sh
profiles="$(bash scripts/render-profile.sh list | paste -sd, -)"
bash scripts/resolve-source-lock.sh resolve \
  "$profiles" /tmp/source-input/source-lock.json latest
bash scripts/resolve-source-lock.sh materialize \
  /tmp/source-input/source-lock.json /tmp/source-input
bash scripts/resolve-source-lock.sh digest /tmp/source-input/source-lock.json
```

GitHub build 还会执行两次 `make defconfig` 及 forbidden 子选项收敛、一次最终 required/forbidden/provider/seed/source contract、完整 `make download`、一次并行编译、直接读取全部 `tcp_bbr.ko` ELF `.modinfo` 并验证 version 3/vermagic、一致的 `sch_fq.ko`、GCC 15、镜像 gzip payload 与可选 OpenWrt fwtool metadata/signature trailer、manifest、buildinfo、SBOM 和所有 SHA256 验证。

## 产物与迁移说明

每个平台的事务 artifact 包含固件、原始 manifest/buildinfo/SBOM、规范化的 `openwrt-sha256sums`、source lock、最终 `.config`、单一 `build-provenance.json` 和覆盖整个目录的 `SHA256SUMS`。它只用于同一 run 内聚合，兜底保留 1 天，并在正式 Release 回下载复验后立即删除；不再保留只有大小写区别、会使 Windows 解压冲突的文件名。

正式 Release 只展示两个可直接刷写的专业命名镜像、每平台一个 `-metadata.tar.gz` 构建资料包，以及 `release-index.json`、`source-lock.json` 和顶层 `SHA256SUMS`。资料包保留编译配置、manifest、SBOM、source lock、provenance 与校验文件，不重复包含主镜像或无关的独立 rootfs/kernel。发布前回下载，将直接镜像还原至原名并与资料包组合成两套交付目录，复用同一 verifier。旧版本按对应历史源码复验。

Breaking changes：

- `profiles/x86` 和 workflow 输入 `x86` 已改名为 `x86-n5105-pve`，没有兼容别名。
- workflow 的 `profile` 输入由静态下拉框改为字符串：填 `all` 或任一 `profiles/<device>` 目录名；matrix、update checker、静态检查和 Release 聚合均自动发现目录，不再维护第二份 profile 名单。
- source lock 当前为 schema 5，profile 内完整记录 selected kernel channel/target/series/version/source hash；Action 执行身份不属于 source lock，feeds/source overlays/kernel/BBRv3 等消费者统一通过 `source_lock.py` 解释。其他 schema 的 incoming lock 需重新运行 resolver，设备配置与 sysupgrade 行为不受影响。
- 所有入口在同一 resolver 选内核。`latest` 只比较锁定 Lean target 原生提供的系列，数值最高优先、同版本优先 stable。先选内核，再核对可信 BBRv3 port；全部可信来源均确认不存在对应移植时，在 lock 中记录缺失证据并用原生 BBR。来源访问/校验异常、严格应用失败或任一成品验证失败均不发布。
- GitHub 官方复用 Actions 直接使用 `actions/*@main`，按用户选择追踪最新默认分支；任何上游 runtime/行为不兼容会使门禁直接失败。
- 自动构建改为每日轻量检查、每周一完整构建、重大兼容变化提前构建；旧 `0 */18 * * *` 实际是每天 00:00/18:00 UTC 两次，不是滑动 18 小时。跨 run 的 `dl`/ccache 不再上传，成功中转 artifact 为 1 天兜底并在发布前删除，失败 diagnostics 保留 7 天，最近 6 个正式 Release 保持不变。
- `diy-part2.sh` 不做可变 release 查询、服务策略修改或 `PKG_HASH:=skip`；它只应用 source lock 中已经验证的 metadata。PassWall、Kenzo 与官方 packages 的窄修复均位于独立 feed patchset，由 patch applicator 在各自锁定 Git 工作树中 clean-apply、记录 hash，并在上游语义漂移时失败。
- 正式 Release 必须由同一 source lock 下两台设备同时通过；任意分支的 `all` 都发布，单 profile 仅提供 Actions artifact。

## Credits

- [P3TERX/Actions-OpenWrt](https://github.com/P3TERX/Actions-OpenWrt)
- [coolsnowwolf/lede](https://github.com/coolsnowwolf/lede)
- [sbwml/builder](https://github.com/sbwml/builder)
- [sbwml/r4s_build_script](https://github.com/sbwml/r4s_build_script)
- [CachyOS/kernel-patches](https://github.com/CachyOS/kernel-patches)
- [XanMod 官方内核移植](https://gitlab.com/xanmod/linux-patches)
- [google/bbr](https://github.com/google/bbr)

## License

[MIT](LICENSE)
